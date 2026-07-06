"""The observe -> plan -> act -> verify loop.

The Agent owns a run: it drives the LLM, executes tool calls through the safe
tool wrappers, enforces the approval gate for every batch mutation, journals
everything mutating, and emits structured events for whichever front end is
listening (web UI, tests, or a plain console).

Safety is enforced HERE and in the tool wrappers — the UI only displays it.
"""

from __future__ import annotations

import json
import time
import traceback
import uuid
from pathlib import Path
from typing import Callable

from . import config, safety
from .journal import Journal
from .llm import LLMReply, ToolCall
from .routines import RoutineManager, RoutineSpec
from .task_memory import Playbook, TaskMemory
from .tools import files, shell

EventCallback = Callable[[dict], None]


def _tool_result_is_clean(result: dict) -> bool:
    """Whether a tool result had no error/refusal/cancellation anywhere in it
    -- the bar for a run to be worth caching as a playbook."""
    if result.get("error") or result.get("refused") or result.get("cancelled"):
        return False
    if result.get("errors"):  # apply_file_operations per-op execution errors
        return False
    plan = result.get("plan")
    if isinstance(plan, list) and any(
        str(p.get("status", "")).startswith(("refused", "failed")) for p in plan
    ):
        return False
    return True


class Agent:
    def __init__(
        self,
        llm,
        run_id: str | None = None,
        logs_dir: Path | None = None,
        on_event: EventCallback | None = None,
        gate: safety.ApprovalGate | None = None,
        answer_box: safety.AnswerBox | None = None,
        routines: RoutineManager | None = None,
        task_memory: TaskMemory | None = None,
    ) -> None:
        self.llm = llm
        self.run_id = run_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.logs_dir = logs_dir or config.LOGS_DIR
        self.on_event = on_event or (lambda e: None)
        self.gate = gate or safety.ApprovalGate()
        self.answer_box = answer_box or safety.AnswerBox()
        self.routines = routines or RoutineManager()
        # In-memory-only by default (no path) so ad hoc/test Agents never
        # read or write a shared file; the web app builds one persistent
        # TaskMemory at startup and passes it to every run explicitly.
        self.task_memory = task_memory or TaskMemory()
        self.journal = Journal(self.run_id, logs_dir=self.logs_dir)
        self._browser = None
        self._log_file = self.journal.run_dir / "actions.log"
        self._recent_signatures: list[str] = []

    # --- event/log plumbing ---------------------------------------------------
    def _emit(self, type_: str, **data) -> None:
        event = {"type": type_, "run_id": self.run_id, "ts": time.time(), **data}
        with self._log_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")
        self.on_event(event)

    # --- main loop --------------------------------------------------------------
    def run(self, task: str) -> str:
        """Execute one task to completion. Returns the final summary."""
        self._emit("task_started", task=task)
        try:
            hit = self.task_memory.find(task)
            if hit is not None:
                self._emit("memory_hit", task=task, matched_task=hit.task, uses=hit.uses)
                replayed = self._replay_playbook(hit)
                if replayed is not None:
                    return replayed
                self._emit("memory_replay_stale", task=task)
                # Fall through to normal planning below.

            executed_calls: list[dict] = []
            clean = True
            reply = self.llm.start(task)
            for _step in range(config.MAX_STEPS):
                if not reply.tool_calls:
                    # No tool call: treat any text as the final answer.
                    summary = reply.text or "(the model returned no output)"
                    self._emit("done", summary=summary)
                    return summary

                results: list[tuple[str, dict]] = []
                images: list[Path] = []
                for call in reply.tool_calls:
                    self._check_runaway(call)
                    self._emit("step", tool=call.name, args=call.args)
                    if call.name == "done":
                        summary = str(call.args.get("summary", "Task complete."))
                        self._emit("done", summary=summary)
                        if clean and executed_calls:
                            self.task_memory.record(task, executed_calls, summary)
                        return summary
                    result = self._execute(call, images)
                    self._emit("tool_result", tool=call.name, result=result)
                    results.append((call.name, result))
                    executed_calls.append({"name": call.name, "args": call.args})
                    if not _tool_result_is_clean(result):
                        clean = False

                reply = self.llm.continue_with_tool_results(results, images=images or None)

            self._emit("error", message=f"Aborted: exceeded MAX_STEPS ({config.MAX_STEPS}).")
            return f"Aborted: exceeded the {config.MAX_STEPS}-step limit without finishing."
        except Exception as e:
            self._emit("error", message=str(e), trace=traceback.format_exc())
            raise
        finally:
            if self._browser is not None:
                try:
                    self._browser.close()
                except Exception:
                    pass

    def _replay_playbook(self, hit: Playbook) -> str | None:
        """Replay a cached tool-call sequence directly, with no LLM turns.

        Bails out (returns None) at the first sign the world doesn't match
        what was recorded -- an error, a refusal, a cancelled plan -- so a
        stale playbook falls back to normal planning instead of pushing
        through regardless. Mutations inside the replayed calls still hit
        their normal approval gate; nothing about safety changes here.
        """
        images: list[Path] = []
        for call in hit.tool_calls:
            tool_call = ToolCall(name=call["name"], args=call["args"])
            self._emit("step", tool=tool_call.name, args=tool_call.args, source="memory")
            result = self._execute(tool_call, images)
            self._emit("tool_result", tool=tool_call.name, result=result, source="memory")
            if not _tool_result_is_clean(result):
                return None
        summary = f"{hit.summary} (replayed from memory: {len(hit.tool_calls)} step(s), no planning needed)"
        self._emit("done", summary=summary, source="memory")
        return summary

    def _check_runaway(self, call: ToolCall) -> None:
        """Abort when the model repeats the exact same call with no progress."""
        signature = f"{call.name}:{json.dumps(call.args, sort_keys=True, default=str)}"
        self._recent_signatures.append(signature)
        tail = self._recent_signatures[-config.NO_PROGRESS_LIMIT :]
        if len(tail) == config.NO_PROGRESS_LIMIT and len(set(tail)) == 1:
            raise RuntimeError(
                f"Runaway protection: '{call.name}' repeated {config.NO_PROGRESS_LIMIT} "
                "times with identical arguments and no progress."
            )

    # --- tool dispatch ------------------------------------------------------------
    def _execute(self, call: ToolCall, images: list[Path]) -> dict:
        """Run one tool call. Errors become structured results so the model can adapt."""
        try:
            return self._dispatch(call, images)
        except safety.ScopeError as e:
            if self._ask_scope_override(f"Allow '{call.name}' outside the normal scope?", str(e)):
                with safety.scope_override():
                    try:
                        return self._dispatch(call, images)
                    except Exception as e2:
                        return {"error": f"{type(e2).__name__}: {e2}"}
            self._emit("refused", tool=call.name, reason=str(e))
            return {"error": str(e), "refused": True}
        except safety.HardStop as e:
            self._emit("refused", tool=call.name, reason=str(e))
            return {"error": str(e), "refused": True}
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}

    def _ask_scope_override(self, title: str, detail: str) -> bool:
        """Ask the user (via the same ApprovalGate as file-mutation plans) to allow
        one out-of-scope action. Returns their decision; never bypasses silently."""
        plan = [{"op": "override", "src": detail, "dst": "", "status": "planned"}]
        self._emit("approval_required", title=title, plan=plan, kind="scope_override")
        approved = self.gate.request(title, plan)
        self._emit("approval_decision", approved=approved, title=title)
        return approved

    def _dispatch(self, call: ToolCall, images: list[Path]) -> dict:
        name, args = call.name, call.args

        if name == "run_shell":
            return shell.run_shell(str(args["command"])).to_dict()
        if name == "list_dir":
            return {"path": str(args["path"]), "items": files.list_dir(args["path"])}
        if name == "read_file":
            return {"content": files.read_file(args["path"])}
        if name == "find_files":
            from .tools import search

            return {
                "results": search.find(
                    str(args["query"]), int(args.get("limit", 20)), str(args.get("kind", "any"))
                )
            }
        if name == "apply_file_operations":
            return self._apply_file_operations(
                str(args.get("title", "File operations")), list(args["operations"])
            )
        if name == "ask_user":
            question = str(args["question"])
            self._emit("question", question=question)
            answer = self.answer_box.ask(question)
            self._emit("answer", answer=answer)
            return {"answer": answer}
        if name == "delay":
            seconds = min(float(args["seconds"]), 300.0)
            time.sleep(seconds)
            return {"slept": seconds}

        if name == "start_routine":
            return self._start_routine(dict(args))
        if name == "wait_routine":
            return self.routines.wait(str(args["routine_id"]))
        if name == "stop_routine":
            return self.routines.stop(str(args["routine_id"]))
        if name == "list_routines":
            return {"routines": self.routines.snapshot_all()}

        if name == "screenshot":
            from .tools import screen

            path = self.journal.run_dir / f"screen-{int(time.time()*1000)}.png"
            info = screen.screenshot(path)
            images.append(path)
            return info
        if name == "list_windows":
            from .tools import windows

            return {"windows": windows.list_windows()}
        if name == "focus_window":
            from .tools import windows

            return windows.focus_window(str(args["title_substring"]))
        if name == "gui_click_control":
            from .tools import gui

            return gui.click_control(
                str(args["window_title"]),
                str(args["control_name"]),
                args.get("control_type"),
            )
        if name == "gui_type_text":
            from .tools import gui

            return gui.type_text(str(args["text"]))
        if name == "gui_press_keys":
            from .tools import gui

            return gui.press_keys(*[str(k) for k in args["keys"]])
        if name == "gui_click_at":
            from .tools import gui

            return gui.click_at(int(args["x"]), int(args["y"]), str(args.get("button", "left")))
        if name == "media_control":
            from .tools import media

            return media.press(str(args["action"]))
        if name == "now_playing":
            from .tools import media

            return media.now_playing()

        if name.startswith("web_"):
            return self._web(name, args)

        return {"error": f"Unknown tool: {name}"}

    def _web(self, name: str, args: dict) -> dict:
        if self._browser is None:
            from .tools.web import Browser

            self._browser = Browser()
        b = self._browser
        if name == "web_goto":
            return b.goto(str(args["url"]))
        if name == "web_read_text":
            return b.read_text()
        if name == "web_click":
            return b.click(str(args["target"]))
        if name == "web_fill":
            return b.fill(str(args["selector"]), str(args["value"]))
        return {"error": f"Unknown web tool: {name}"}

    # --- batch mutations: dry-run + approval gate ----------------------------------
    def _build_file_plan(self, operations: list) -> tuple[list[dict], list[str]]:
        """Validate each op (scope + existence + overwrite). Returns the plan and
        the ScopeError messages hit, separately, so the caller can offer an
        override for those specifically (not for e.g. a plain FileNotFoundError)."""
        plan: list[dict] = []
        scope_errors: list[str] = []
        for op in operations:
            op = dict(op)
            entry = {
                "op": str(op.get("op", "")),
                "src": str(op.get("src", "")),
                "dst": str(op.get("dst", "")),
                "status": "planned",
            }
            try:
                if entry["op"] not in files.MUTATING_OPS:
                    raise ValueError(f"Unsupported op {entry['op']!r}")
                src = safety.check_path_allowed(entry["src"])
                if not src.exists():
                    raise FileNotFoundError(f"{src} does not exist")
                if entry["op"] != "delete":
                    dst = safety.check_path_allowed(entry["dst"])
                    if dst.exists():
                        raise safety.HardStop(f"destination {dst} already exists (would overwrite)")
            except safety.ScopeError as e:
                entry["status"] = f"refused: {e}"
                scope_errors.append(str(e))
            except Exception as e:
                entry["status"] = f"refused: {e}"
            plan.append(entry)
        return plan, scope_errors

    def _apply_file_operations(self, title: str, operations: list) -> dict:
        """Dry-run plan -> blocking approval -> journaled execution.

        Scope is validated while BUILDING the plan. Anything out-of-scope is
        offered as a one-time override (asked once for the whole batch) before
        falling back to a refusal; everything else about the plan (existence,
        overwrite protection) still goes to the normal approve/cancel gate.
        """
        plan, scope_errors = self._build_file_plan(operations)
        if scope_errors and self._ask_scope_override(
            f"Allow '{title}' outside the normal scope?", "; ".join(scope_errors)
        ):
            with safety.scope_override():
                plan, scope_errors = self._build_file_plan(operations)

        executable = [p for p in plan if p["status"] == "planned"]
        if not executable:
            self._emit("plan_refused", title=title, plan=plan)
            return {"executed": 0, "plan": plan, "note": "Nothing executable: every operation was refused."}

        self._emit("approval_required", title=title, plan=plan)
        approved = self.gate.request(title, plan)
        self._emit("approval_decision", approved=approved, title=title)
        if not approved:
            return {"executed": 0, "cancelled": True, "plan": plan, "note": "User cancelled the plan."}

        executed, errors = 0, []
        for entry in executable:
            try:
                with safety.scope_override():
                    files.MUTATING_OPS[entry["op"]](entry["src"], entry["dst"], self.journal)
                entry["status"] = "done"
                executed += 1
            except Exception as e:
                entry["status"] = f"failed: {e}"
                errors.append(str(e))
        return {"executed": executed, "errors": errors, "plan": plan}

    # --- routines: scheduled tool loops, approval-gated, LLM-free ticks ------------
    def _start_routine(self, args: dict) -> dict:
        """Validate -> show the schedule+steps plan -> block on approval -> launch.

        Ticks then run in a RoutineManager thread using the agent's own tool
        dispatch (restricted to ALLOWED_ROUTINE_TOOLS) — no LLM calls per tick.
        """
        spec = RoutineSpec.from_args(args)  # raises ValueError -> error result to LLM

        plan = [
            {"op": "routine", "src": spec.description, "dst": spec.schedule_human(),
             "status": "planned"},
        ]
        for step in spec.steps:
            plan.append(
                {"op": "step", "src": f"{step.get('tool')} {json.dumps(step.get('args') or {}, default=str)}",
                 "dst": "", "status": "planned"}
            )
        title = f"Take over keyboard/mouse: {spec.description} ({spec.schedule_human()})"
        self._emit("approval_required", title=title, plan=plan, kind="routine")
        approved = self.gate.request(title, plan)
        self._emit("approval_decision", approved=approved, title=title)
        if not approved:
            return {"cancelled": True, "note": "User cancelled the routine."}

        routine = self.routines.start(spec, self._routine_executor, self._emit)
        self._emit("routine_started", routine_id=routine.id, schedule=spec.schedule_human())
        return {
            "routine_id": routine.id,
            "schedule": spec.schedule_human(),
            "note": "Routine running in the background. Use wait_routine for bounded "
            "routines; until_stopped routines are stopped by the user (or stop_routine).",
        }

    def _routine_executor(self, tool: str, args: dict) -> dict:
        """Execute one routine step through the normal dispatch (scope checks and
        credential guards included). Screenshots land in the run dir as usual."""
        return self._dispatch(ToolCall(name=tool, args=args), images=[])
