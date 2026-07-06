"""Tests for the routine engine: scheduled tool loops with approval gating.

Covers spec validation, deadline-based tick execution (count/duration/
until_stopped bounds), stop + failsafe + error-abort behavior, the agent
integration (a routine must NOT start before the approval gate receives an
Approve), and the HTTP stop endpoint.
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from assistant import config, safety
from assistant.agent import Agent
from assistant.llm import LLMReply, ToolCall
from assistant.routines import ALLOWED_ROUTINE_TOOLS, RoutineManager, RoutineSpec
from tests.test_acceptance import wait_for, logs_dir  # fixture  # noqa: F401
from webui.app import create_app


def make_spec(**overrides) -> RoutineSpec:
    args = {
        "description": "poll folder",
        "steps": [{"tool": "delay", "args": {"seconds": 0}}],
        "every_seconds": 0.1,
        "count": 3,
    }
    args.update(overrides)
    return RoutineSpec.from_args(args)


class TestSpecValidation:
    def test_valid_spec(self):
        spec = make_spec()
        assert spec.schedule_human() == "every 0.1s, 3 times (~0.2s)"

    def test_unknown_tool_rejected(self):
        with pytest.raises(ValueError, match="not allowed in routines"):
            make_spec(steps=[{"tool": "hack_the_planet", "args": {}}])

    def test_file_mutations_and_control_flow_rejected(self):
        for tool in ["apply_file_operations", "ask_user", "done", "start_routine", "web_goto"]:
            assert tool not in ALLOWED_ROUTINE_TOOLS
            with pytest.raises(ValueError, match="not allowed"):
                make_spec(steps=[{"tool": tool, "args": {}}])

    def test_interval_floor(self):
        with pytest.raises(ValueError, match="every_seconds"):
            make_spec(every_seconds=config.ROUTINE_MIN_INTERVAL / 2)

    def test_exactly_one_bound_required(self):
        with pytest.raises(ValueError, match="exactly one bound"):
            make_spec(count=None)  # no bound at all
        with pytest.raises(ValueError, match="exactly one bound"):
            make_spec(count=3, duration_seconds=1.0)  # two bounds

    def test_empty_steps_rejected(self):
        with pytest.raises(ValueError, match="at least one step"):
            make_spec(steps=[])


class RecordingExecutor:
    def __init__(self, fail=None):
        self.calls: list[tuple[str, dict, float]] = []
        self.fail = fail  # optional exception instance to raise every call

    def __call__(self, tool: str, args: dict) -> dict:
        self.calls.append((tool, dict(args), time.monotonic()))
        if self.fail is not None:
            raise self.fail
        return {"ok": True}


def collect_events():
    events: list[dict] = []

    def sink(type_: str, **data):
        events.append({"type": type_, **data})

    return events, sink


class TestRoutineExecution:
    def test_count_bound_runs_exact_ticks_on_schedule(self):
        manager = RoutineManager()
        executor = RecordingExecutor()
        events, sink = collect_events()
        started = time.monotonic()
        routine = manager.start(make_spec(count=4), executor, sink)
        result = manager.wait(routine.id)

        assert result["state"] == "finished"
        assert result["ticks_done"] == 4
        assert len(executor.calls) == 4
        # Deadline-anchored: 4 ticks at 0.1s spacing take >= 0.3s total.
        assert time.monotonic() - started >= 0.29
        assert [e["type"] for e in events].count("routine_tick") == 4
        assert events[-1]["type"] == "routine_end"

    def test_duration_bound_is_deterministic(self):
        # Deadlines at 0, .1, .2, .3, .4 all fall before 0.44s -> exactly 5.
        manager = RoutineManager()
        executor = RecordingExecutor()
        _, sink = collect_events()
        routine = manager.start(
            make_spec(count=None, duration_seconds=0.44), executor, sink
        )
        result = manager.wait(routine.id)
        assert result["state"] == "finished"
        assert result["ticks_done"] == 5

    def test_until_stopped_runs_until_stop(self):
        manager = RoutineManager()
        executor = RecordingExecutor()
        _, sink = collect_events()
        routine = manager.start(make_spec(count=None, until_stopped=True), executor, sink)

        assert manager.wait(routine.id)["error"], "wait on until_stopped must refuse"
        wait_for(lambda: routine.ticks_done >= 2, message="a few ticks")
        result = manager.stop(routine.id)
        assert result["state"] == "stopped"
        assert result["stop_reason"] == "user requested stop"
        ticks_at_stop = result["ticks_done"]
        time.sleep(0.15)
        assert routine.ticks_done == ticks_at_stop, "kept ticking after stop"

    def test_consecutive_errors_abort(self):
        manager = RoutineManager()
        executor = RecordingExecutor(fail=RuntimeError("boom"))
        events, sink = collect_events()
        routine = manager.start(make_spec(count=50), executor, sink)
        result = manager.wait(routine.id)
        assert result["state"] == "failed"
        assert result["ticks_done"] == config.ROUTINE_MAX_CONSECUTIVE_ERRORS
        assert "boom" in result["stop_reason"]

    def test_failsafe_stops_routine(self):
        class FailSafeException(Exception):  # matched by type name, like pyautogui's
            pass

        manager = RoutineManager()
        executor = RecordingExecutor(fail=FailSafeException("corner"))
        _, sink = collect_events()
        routine = manager.start(make_spec(count=50), executor, sink)
        routine.join(timeout=5)
        assert routine.state == "stopped"
        assert "failsafe" in routine.stop_reason

    def test_single_active_routine_enforced(self):
        manager = RoutineManager()
        executor = RecordingExecutor()
        _, sink = collect_events()
        routine = manager.start(make_spec(count=None, until_stopped=True), executor, sink)
        with pytest.raises(ValueError, match="active routine"):
            manager.start(make_spec(), executor, sink)
        manager.stop(routine.id)
        second = manager.start(make_spec(), executor, sink)  # now allowed
        manager.wait(second.id)


# --- Agent integration -----------------------------------------------------------
class RoutineLLM:
    """Scripted: start a routine, then wait on it (bounded) or finish (open)."""

    def __init__(self, spec_args: dict):
        self.spec_args = spec_args

    def start(self, task: str) -> LLMReply:
        return LLMReply(tool_calls=[ToolCall("start_routine", self.spec_args)])

    def continue_with_tool_results(self, results, images=None) -> LLMReply:
        name, result = results[0]
        if name == "start_routine":
            if result.get("cancelled"):
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "cancelled by user"})])
            if result.get("error"):
                return LLMReply(tool_calls=[ToolCall("done", {"summary": f"error: {result['error']}"})])
            if self.spec_args.get("until_stopped"):
                return LLMReply(
                    tool_calls=[
                        ToolCall("done", {"summary": f"running until stopped: {result['routine_id']}"})
                    ]
                )
            return LLMReply(
                tool_calls=[ToolCall("wait_routine", {"routine_id": result["routine_id"]})]
            )
        if name == "wait_routine":
            return LLMReply(
                tool_calls=[
                    ToolCall(
                        "done",
                        {"summary": f"routine {result['state']} after {result['ticks_done']} ticks"},
                    )
                ]
            )
        return LLMReply(text=f"unexpected: {name}")


BOUNDED_SPEC = {
    "description": "poll tick",
    "steps": [{"tool": "delay", "args": {"seconds": 0}}],
    "every_seconds": 0.1,
    "count": 3,
}


class TestAgentRoutine:
    def run_agent(self, spec_args, logs_dir):  # noqa: F811
        manager = RoutineManager()
        gate = safety.ApprovalGate()
        events: list[dict] = []
        agent = Agent(
            llm=RoutineLLM(spec_args),
            logs_dir=logs_dir,
            on_event=events.append,
            gate=gate,
            routines=manager,
        )
        result: dict = {}
        thread = threading.Thread(
            target=lambda: result.update(summary=agent.run("click the thing periodically")),
            daemon=True,
        )
        thread.start()
        return manager, gate, events, thread, result

    def test_routine_blocks_until_approved_then_ticks(self, logs_dir):  # noqa: F811
        manager, gate, events, thread, result = self.run_agent(dict(BOUNDED_SPEC), logs_dir)

        wait_for(lambda: gate.pending is not None, message="approval request")
        # THE core safety assertion: nothing runs before Approve.
        time.sleep(0.2)
        assert manager.snapshot_all() == [], "routine started before approval!"

        plan = gate.pending.plan
        assert plan[0]["op"] == "routine" and "every 0.1s, 3 times" in plan[0]["dst"]
        assert plan[1]["op"] == "step" and "delay" in plan[1]["src"]

        gate.resolve(True)
        thread.join(timeout=15)
        assert not thread.is_alive()
        assert result["summary"] == "routine finished after 3 ticks"
        assert [e["type"] for e in events].count("routine_tick") == 3
        assert any(e["type"] == "routine_end" and e["state"] == "finished" for e in events)

    def test_cancelled_routine_never_starts(self, logs_dir):  # noqa: F811
        manager, gate, events, thread, result = self.run_agent(dict(BOUNDED_SPEC), logs_dir)
        wait_for(lambda: gate.pending is not None, message="approval request")
        gate.resolve(False)
        thread.join(timeout=15)
        assert result["summary"] == "cancelled by user"
        assert manager.snapshot_all() == []

    def test_invalid_spec_is_error_without_approval_prompt(self, logs_dir):  # noqa: F811
        bad = dict(BOUNDED_SPEC, steps=[{"tool": "apply_file_operations", "args": {}}])
        manager, gate, events, thread, result = self.run_agent(bad, logs_dir)
        thread.join(timeout=15)
        assert "not allowed" in result["summary"]
        assert manager.snapshot_all() == []
        assert not any(e["type"] == "approval_required" for e in events)


# --- HTTP: routines list/stop endpoints ---------------------------------------------
class TestRoutineAPI:
    @pytest.fixture
    def client(self, logs_dir, tmp_path):  # noqa: F811
        spec = dict(BOUNDED_SPEC, count=None, until_stopped=True)
        app = create_app(
            llm_factory=lambda: RoutineLLM(spec),
            logs_dir=logs_dir,
            task_memory_path=tmp_path / "task_memory.json",
        )
        with TestClient(app) as client:
            yield client

    def test_start_approve_stop_over_http(self, client):
        run_id = client.post("/api/task", json={"text": "keep clicking until I say stop"}).json()[
            "run_id"
        ]

        def status():
            return client.get(f"/api/state/{run_id}").json()["status"]

        wait_for(lambda: status() == "waiting_approval", message="approval state")
        assert client.get("/api/routines").json()["routines"] == []
        client.post(f"/api/approve/{run_id}", json={"approve": True})
        wait_for(lambda: status() == "done", message="agent done")

        def routine():
            routines = client.get("/api/routines").json()["routines"]
            return routines[0] if routines else None

        wait_for(lambda: (routine() or {}).get("ticks_done", 0) >= 2, message="ticks over http")
        rid = routine()["routine_id"]
        stopped = client.post(f"/api/routines/{rid}/stop").json()
        assert stopped["state"] == "stopped"
        assert routine()["state"] == "stopped"

    def test_stop_unknown_routine_404(self, client):
        assert client.post("/api/routines/nope/stop").status_code == 404
