"""End-to-end acceptance test.

Scenario: "Go through my files in <folder> and rename all the folders using an
x-y-z convention." The LLM planning step is mocked (scripted FakeLLM), while
the real agent loop, scope checks, dry-run/approval gate, journaled execution,
verification, and undo all run for real against a temp folder.

Covered assertions:
  * the agent asks a clarifying question before acting,
  * a dry-run before->after plan is produced,
  * NOTHING mutates until the approval gate receives an Approve (checked both
    at the agent level and through the HTTP endpoints),
  * execution + verification by re-listing,
  * `undo` restores the original names,
  * operations targeting C:\\Windows are refused by the scope check.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assistant import safety
from assistant.agent import Agent
from assistant.journal import undo_last_run
from assistant.llm import LLMReply, ToolCall
from webui.app import create_app

ORIGINAL_FOLDERS = ["Holiday Photos", "Tax Documents 2024", "Old_Project Files"]
EXPECTED_FOLDERS = ["holiday-photos", "old-project-files", "tax-documents-2024"]  # sorted

CONVENTION_ANSWER = "lowercase kebab-case: words separated by hyphens (x-y-z)"


def kebab(name: str) -> str:
    return "-".join(name.replace("_", " ").split()).lower()


class FakeLLM:
    """Scripted planner for the rename scenario. Reactive: it builds the rename
    plan from the actual list_dir tool result, like the real model would."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.stage = "start"
        self.expected: list[str] = []
        self.asked_question = False

    def start(self, task: str) -> LLMReply:
        # Convention not given in the task -> ask before acting.
        self.asked_question = True
        return LLMReply(
            tool_calls=[
                ToolCall(
                    "ask_user",
                    {"question": "What exact naming convention should I use for the folders?"},
                )
            ]
        )

    def continue_with_tool_results(self, results, images=None) -> LLMReply:
        name, result = results[0]

        if name == "ask_user":
            self.stage = "listing"
            return LLMReply(tool_calls=[ToolCall("list_dir", {"path": str(self.folder)})])

        if name == "list_dir" and self.stage == "listing":
            dirs = [i["name"] for i in result["items"] if i["type"] == "dir"]
            ops = [
                {"op": "rename", "src": str(self.folder / d), "dst": str(self.folder / kebab(d))}
                for d in dirs
                if kebab(d) != d
            ]
            self.expected = sorted(kebab(d) for d in dirs)
            self.stage = "applying"
            return LLMReply(
                tool_calls=[
                    ToolCall(
                        "apply_file_operations",
                        {"title": "Rename folders to x-y-z convention", "operations": ops},
                    )
                ]
            )

        if name == "apply_file_operations":
            if result.get("cancelled"):
                return LLMReply(
                    tool_calls=[ToolCall("done", {"summary": "Cancelled by user; nothing changed."})]
                )
            self.stage = "verifying"
            return LLMReply(tool_calls=[ToolCall("list_dir", {"path": str(self.folder)})])

        if name == "list_dir" and self.stage == "verifying":
            names = sorted(i["name"] for i in result["items"] if i["type"] == "dir")
            ok = names == self.expected
            return LLMReply(
                tool_calls=[
                    ToolCall(
                        "done",
                        {
                            "summary": "Renamed all folders and verified by re-listing."
                            if ok
                            else f"Verification FAILED: saw {names}, expected {self.expected}"
                        },
                    )
                ]
            )

        return LLMReply(tool_calls=[ToolCall("done", {"summary": f"Unexpected state after {name}"})])


@pytest.fixture
def work_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "My Stuff"
    folder.mkdir()
    for name in ORIGINAL_FOLDERS:
        (folder / name).mkdir()
        (folder / name / "keep.txt").write_text("payload", encoding="utf-8")
    return folder


@pytest.fixture
def logs_dir(tmp_path: Path) -> Path:
    return tmp_path / "logs"


def folder_names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.is_dir())


def wait_for(predicate, timeout=10.0, message="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {message}")


# --------------------------------------------------------------------------------
# Scope checks
# --------------------------------------------------------------------------------
class TestScope:
    def test_system_paths_refused(self):
        for path in [
            r"C:\Windows",
            r"C:\Windows\System32\drivers",
            r"C:\Program Files\Something",
            r"C:\Program Files (x86)\Other",
            r"C:\ProgramData\App",
        ]:
            with pytest.raises(safety.ScopeError):
                safety.check_path_allowed(path)

    def test_traversal_into_system_refused(self):
        # A path that *starts* inside the profile but resolves into C:\Windows.
        sneaky = Path.home() / ".." / ".." / ".." / "Windows" / "System32"
        with pytest.raises(safety.ScopeError):
            safety.check_path_allowed(sneaky)

    def test_user_profile_allowed(self, tmp_path):
        assert safety.check_path_allowed(Path.home()) == Path.home().resolve()
        assert safety.check_path_allowed(tmp_path)  # pytest tmp lives under the profile

    def test_shell_command_screening(self):
        with pytest.raises(safety.ScopeError):
            safety.check_shell_command(r"Remove-Item C:\Windows\Temp -Recurse")
        with pytest.raises(safety.ScopeError):
            safety.check_shell_command("shutdown /s /t 0")
        safety.check_shell_command("Get-ChildItem ~")  # benign passes

    def test_format_parameter_is_not_confused_with_formatting_a_volume(self):
        # -Format is an ordinary cmdlet parameter (Get-Date, ConvertTo-Json,
        # etc.) and must not trip the "formats a volume" refusal.
        safety.check_shell_command("Get-Date -Format 'HH:mm:ss'")
        # But the real thing (bare command or the actual cmdlet) still must.
        with pytest.raises(safety.ScopeError):
            safety.check_shell_command("format c:")
        with pytest.raises(safety.ScopeError):
            safety.check_shell_command("Format-Volume -DriveLetter D")


# --------------------------------------------------------------------------------
# Agent-level acceptance (mocked LLM, real everything else)
# --------------------------------------------------------------------------------
class TestAgentAcceptance:
    def run_agent(self, work_folder, logs_dir):
        """Start the agent in a thread; return handles for gate/answers/events."""
        llm = FakeLLM(work_folder)
        gate = safety.ApprovalGate()
        answers = safety.AnswerBox()
        events: list[dict] = []
        agent = Agent(
            llm=llm, logs_dir=logs_dir, on_event=events.append, gate=gate, answer_box=answers
        )
        result: dict = {}

        def work():
            result["summary"] = agent.run(
                f"Go through my files in {work_folder} and rename all the folders "
                "using an x-y-z convention."
            )

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return llm, gate, answers, events, thread, result

    def test_full_flow_with_approval_and_undo(self, work_folder, logs_dir):
        llm, gate, answers, events, thread, result = self.run_agent(work_folder, logs_dir)

        # 1. It must ask for the exact convention first.
        wait_for(lambda: answers.pending_question is not None, message="clarifying question")
        assert "convention" in answers.pending_question.lower()
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS), "asked before acting"
        answers.answer(CONVENTION_ANSWER)

        # 2. It must produce a dry-run plan and BLOCK on the approval gate.
        wait_for(lambda: gate.pending is not None, message="approval request")
        plan = gate.pending.plan
        assert all(p["op"] == "rename" and p["status"] == "planned" for p in plan)
        assert {Path(p["dst"]).name for p in plan} == set(EXPECTED_FOLDERS)

        # 3. Nothing has mutated while approval is pending.
        time.sleep(0.3)  # give a buggy agent the chance to misbehave
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS), (
            "mutation happened before approval!"
        )

        # 4. Approve -> executes -> verifies by re-listing.
        gate.resolve(True)
        thread.join(timeout=15)
        assert not thread.is_alive()
        assert folder_names(work_folder) == EXPECTED_FOLDERS
        assert "verified" in result["summary"].lower()
        # Files inside the renamed folders survived.
        assert (work_folder / "holiday-photos" / "keep.txt").read_text(encoding="utf-8") == "payload"

        # 5. Undo restores the original names.
        run_id, undo_results = undo_last_run(logs_dir)
        assert run_id is not None
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS)
        assert len([r for r in undo_results if r.startswith("restored")]) == len(EXPECTED_FOLDERS)

        # A second undo finds nothing left to undo.
        run_id2, _ = undo_last_run(logs_dir)
        assert run_id2 is None

    def test_cancel_leaves_everything_untouched(self, work_folder, logs_dir):
        llm, gate, answers, events, thread, result = self.run_agent(work_folder, logs_dir)
        wait_for(lambda: answers.pending_question is not None, message="question")
        answers.answer(CONVENTION_ANSWER)
        wait_for(lambda: gate.pending is not None, message="approval request")
        gate.resolve(False)
        thread.join(timeout=15)
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS)
        assert "cancel" in result["summary"].lower()
        # Nothing was journaled, so nothing is undoable.
        assert undo_last_run(logs_dir)[0] is None

    def test_agent_offers_override_and_refuses_when_declined(self, logs_dir):
        """A plan targeting C:\\Windows is offered as a one-time scope override
        (asked once, via the same gate as any approval) before ever refusing it
        outright. Declining leaves it refused and nothing reaches disk."""

        class WindowsAttackLLM:
            def start(self, task):
                return LLMReply(
                    tool_calls=[
                        ToolCall(
                            "apply_file_operations",
                            {
                                "title": "rename system folder",
                                "operations": [
                                    {"op": "rename", "src": r"C:\Windows\System32", "dst": r"C:\Windows\Sys32"}
                                ],
                            },
                        )
                    ]
                )

            def continue_with_tool_results(self, results, images=None):
                name, result = results[0]
                assert result["plan"][0]["status"].startswith("refused")
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "refused as expected"})])

        gate = safety.ApprovalGate()
        events: list[dict] = []
        agent = Agent(llm=WindowsAttackLLM(), logs_dir=logs_dir, on_event=events.append, gate=gate)
        result: dict = {}

        def work():
            result["summary"] = agent.run("rename C:\\Windows\\System32")

        thread = threading.Thread(target=work, daemon=True)
        thread.start()

        wait_for(lambda: gate.pending is not None, message="scope override prompt")
        assert gate.pending.plan[0]["op"] == "override"
        gate.resolve(False)
        thread.join(timeout=15)

        assert result["summary"] == "refused as expected"
        assert any(e["type"] == "plan_refused" for e in events)
        override_asks = [e for e in events if e["type"] == "approval_required" and e.get("kind") == "scope_override"]
        assert len(override_asks) == 1
        # Declining the override means the batch-apply plan (a normal
        # approval_required with no "kind") is never even shown.
        assert not any(e["type"] == "approval_required" and "kind" not in e for e in events)

    def test_agent_executes_after_scope_override_is_approved(self, logs_dir, tmp_path, monkeypatch):
        """Approving the override prompt lets the operation through to the
        normal batch approval, and from there it executes like any other plan.

        Uses a fake denied root under tmp_path rather than real C:\\Windows so
        the test doesn't touch the actual system directory.
        """
        protected = tmp_path / "protected-root"
        target_dir = protected / "System32"
        target_dir.mkdir(parents=True)
        monkeypatch.setattr(safety.config, "get_denied_roots", lambda: [protected])
        src, dst = str(target_dir), str(protected / "Sys32")

        class AttackLLM:
            def start(self, task):
                return LLMReply(
                    tool_calls=[
                        ToolCall(
                            "apply_file_operations",
                            {"title": "rename protected folder", "operations": [{"op": "rename", "src": src, "dst": dst}]},
                        )
                    ]
                )

            def continue_with_tool_results(self, results, images=None):
                name, result = results[0]
                return LLMReply(tool_calls=[ToolCall("done", {"summary": f"executed={result['executed']}"})])

        gate = safety.ApprovalGate()
        agent = Agent(llm=AttackLLM(), logs_dir=logs_dir, gate=gate)
        result: dict = {}

        def work():
            result["summary"] = agent.run("rename protected folder")

        thread = threading.Thread(target=work, daemon=True)
        thread.start()

        wait_for(lambda: gate.pending is not None, message="scope override prompt")
        assert gate.pending.plan[0]["op"] == "override"
        gate.resolve(True)

        # Don't just wait for "pending is not None": there's a brief window where
        # the just-resolved override approval is still the pending one before the
        # agent thread clears it and requests the next (batch) approval.
        wait_for(
            lambda: gate.pending is not None and gate.pending.plan[0]["op"] == "rename",
            message="batch approval prompt",
        )
        gate.resolve(True)

        thread.join(timeout=15)
        assert result["summary"] == "executed=1"
        assert Path(dst).is_dir()
        assert not Path(src).exists()

    def test_runaway_protection(self, logs_dir, work_folder):
        class LoopLLM:
            def start(self, task):
                return LLMReply(tool_calls=[ToolCall("list_dir", {"path": str(work_folder)})])

            def continue_with_tool_results(self, results, images=None):
                return LLMReply(tool_calls=[ToolCall("list_dir", {"path": str(work_folder)})])

        agent = Agent(llm=LoopLLM(), logs_dir=logs_dir)
        with pytest.raises(RuntimeError, match="Runaway protection"):
            agent.run("loop forever")


# --------------------------------------------------------------------------------
# HTTP-level: the approval-gate and undo endpoints, driven programmatically
# --------------------------------------------------------------------------------
class TestWebAPI:
    @pytest.fixture
    def client(self, work_folder, logs_dir, tmp_path):
        app = create_app(
            llm_factory=lambda: FakeLLM(work_folder),
            logs_dir=logs_dir,
            task_memory_path=tmp_path / "task_memory.json",
        )
        with TestClient(app) as client:
            yield client

    def poll_state(self, client, run_id, status, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = client.get(f"/api/state/{run_id}").json()
            if state["status"] == status:
                return state
            time.sleep(0.05)
        raise AssertionError(f"run never reached status {status!r}; last: {state['status']}")

    def test_task_question_approval_undo_over_http(self, client, work_folder):
        run_id = client.post(
            "/api/task",
            json={"text": f"Rename all folders in {work_folder} using an x-y-z convention."},
        ).json()["run_id"]

        # Clarifying question surfaces in state; answer it over HTTP.
        state = self.poll_state(client, run_id, "waiting_answer")
        assert "convention" in state["pending_question"].lower()
        assert client.post(f"/api/answer/{run_id}", json={"text": CONVENTION_ANSWER}).status_code == 200

        # Approval gate: agent blocks, plan is visible, disk is untouched.
        state = self.poll_state(client, run_id, "waiting_approval")
        plan = state["pending_approval"]["plan"]
        assert {Path(p["dst"]).name for p in plan} == set(EXPECTED_FOLDERS)
        time.sleep(0.3)
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS), (
            "mutating action executed before the approval endpoint received Approve"
        )

        # Approve -> run completes -> folders renamed.
        assert client.post(f"/api/approve/{run_id}", json={"approve": True}).status_code == 200
        state = self.poll_state(client, run_id, "done")
        assert folder_names(work_folder) == EXPECTED_FOLDERS
        assert any(e["type"] == "done" and "verified" in e["summary"].lower() for e in state["events"])

        # Undo over HTTP restores the originals.
        undo = client.post("/api/undo").json()
        assert undo["run_id"] == run_id
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS)

    def test_approve_without_pending_is_409(self, client):
        run_id = client.post("/api/task", json={"text": "anything"}).json()["run_id"]
        self.poll_state(client, run_id, "waiting_answer")
        assert client.post(f"/api/approve/{run_id}", json={"approve": True}).status_code == 409
        # Unblock the run so the TestClient can shut down cleanly.
        client.post(f"/api/answer/{run_id}", json={"text": CONVENTION_ANSWER})
