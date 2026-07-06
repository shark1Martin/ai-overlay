"""Recurring action routines: "click X every 30 seconds for 5 minutes".

Architecture, not one-off features: a routine STEP is just a tool call from the
agent's existing vocabulary, so anything the agent can do once it can do on a
schedule — autoclick a button, press a keep-alive key, take a periodic
screenshot, re-run a shell check. The LLM composes a RoutineSpec; the
RoutineManager executes ticks on a deadline-anchored schedule in a background
thread with ZERO LLM calls per tick (no API quota, no latency jitter).

Safety:
  * starting a routine goes through the same blocking approval gate as batch
    file mutations — the user sees schedule + steps and must Approve;
  * steps are whitelisted to interaction/read tools (no file mutations, which
    need per-batch approval; no ask_user/done; no nested routines);
  * the user can stop any routine from the UI/endpoint at any time, and
    slamming the mouse into the top-left screen corner trips pyautogui's
    failsafe, which aborts the takeover;
  * consecutive tick failures abort the routine instead of flailing forever.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from . import config

# Tools a routine step may invoke. Deliberately excludes: apply_file_operations
# (each batch needs its own approval), ask_user/done (interactive control flow),
# start/stop/wait_routine (no recursion), and web_* (Playwright's sync API is
# bound to the thread that created it — the agent's, not the routine's).
ALLOWED_ROUTINE_TOOLS = frozenset(
    {
        "gui_click_control",
        "gui_click_at",
        "gui_type_text",
        "gui_press_keys",
        "focus_window",
        "list_windows",
        "screenshot",
        "run_shell",
        "list_dir",
        "read_file",
        "find_files",
        "media_control",
        "now_playing",
        "delay",
    }
)

Executor = Callable[[str, dict], dict]
EventSink = Callable[..., None]  # (type_: str, **data)


@dataclass
class RoutineSpec:
    description: str
    steps: list[dict]  # [{"tool": name, "args": {...}}, ...]
    every_seconds: float
    count: int | None = None
    duration_seconds: float | None = None
    until_stopped: bool = False

    @classmethod
    def from_args(cls, args: dict) -> "RoutineSpec":
        spec = cls(
            description=str(args.get("description", "")).strip(),
            steps=[dict(s) for s in args.get("steps", [])],
            every_seconds=float(args.get("every_seconds", 0)),
            count=int(args["count"]) if args.get("count") is not None else None,
            duration_seconds=(
                float(args["duration_seconds"])
                if args.get("duration_seconds") is not None
                else None
            ),
            until_stopped=bool(args.get("until_stopped", False)),
        )
        spec.validate()
        return spec

    def validate(self) -> None:
        if not self.description:
            raise ValueError("Routine needs a description")
        if not self.steps:
            raise ValueError("Routine needs at least one step")
        for step in self.steps:
            tool = str(step.get("tool", ""))
            if tool not in ALLOWED_ROUTINE_TOOLS:
                raise ValueError(
                    f"Tool {tool!r} is not allowed in routines. "
                    f"Allowed: {', '.join(sorted(ALLOWED_ROUTINE_TOOLS))}"
                )
        if self.every_seconds < config.ROUTINE_MIN_INTERVAL:
            raise ValueError(
                f"every_seconds must be >= {config.ROUTINE_MIN_INTERVAL} "
                "(raise ROUTINE_MIN_INTERVAL in config.py if you really need faster)"
            )
        bounds = sum(
            [self.count is not None, self.duration_seconds is not None, self.until_stopped]
        )
        if bounds != 1:
            raise ValueError(
                "Give exactly one bound: count, duration_seconds, or until_stopped=true"
            )
        if self.count is not None and self.count < 1:
            raise ValueError("count must be >= 1")
        if self.duration_seconds is not None and self.duration_seconds <= 0:
            raise ValueError("duration_seconds must be > 0")

    def schedule_human(self) -> str:
        every = f"every {self.every_seconds:g}s"
        if self.count is not None:
            return f"{every}, {self.count} times (~{self.every_seconds * (self.count - 1):g}s)"
        if self.duration_seconds is not None:
            return f"{every} for {self.duration_seconds:g}s"
        return f"{every} until stopped"


class Routine:
    """One scheduled loop. Tick deadlines are anchored to the start time
    (start + n*interval), so step execution time does not drift the schedule."""

    def __init__(self, spec: RoutineSpec, executor: Executor, on_event: EventSink) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.spec = spec
        self.state = "pending"  # running | finished | stopped | failed
        self.ticks_done = 0
        self.errors = 0
        self.last_error: str | None = None
        self.stop_reason: str | None = None
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self._executor = executor
        self._on_event = on_event
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def request_stop(self, reason: str = "user requested stop") -> None:
        self.stop_reason = reason
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    @property
    def active(self) -> bool:
        return self.state in ("pending", "running")

    def _run(self) -> None:
        self.state = "running"
        self.started_at = time.time()
        anchor = time.monotonic()
        end_at = anchor + self.spec.duration_seconds if self.spec.duration_seconds else None
        consecutive_errors = 0
        try:
            while True:
                if self._stop.is_set():
                    self.state = "stopped"
                    break
                if self.spec.count is not None and self.ticks_done >= self.spec.count:
                    self.state = "finished"
                    break
                deadline = anchor + self.ticks_done * self.spec.every_seconds
                if end_at is not None and deadline >= end_at:
                    self.state = "finished"
                    break
                wait = deadline - time.monotonic()
                if wait > 0 and self._stop.wait(wait):
                    self.state = "stopped"
                    break

                tick_ok = True
                for step in self.spec.steps:
                    tool = str(step.get("tool", ""))
                    args = dict(step.get("args") or {})
                    try:
                        # Whitelist re-checked at execution time (defense in depth).
                        if tool not in ALLOWED_ROUTINE_TOOLS:
                            raise PermissionError(f"tool {tool!r} not allowed in routines")
                        result = self._executor(tool, args)
                        if isinstance(result, dict) and result.get("error"):
                            raise RuntimeError(str(result["error"])[:300])
                    except Exception as e:
                        if type(e).__name__ == "FailSafeException":
                            self.stop_reason = "pyautogui failsafe (mouse slammed to corner)"
                            self.state = "stopped"
                            self._emit_tick(tool, ok=False, detail=self.stop_reason)
                            return
                        tick_ok = False
                        self.errors += 1
                        self.last_error = f"{tool}: {e}"
                        self._emit_tick(tool, ok=False, detail=str(e)[:300])
                        break  # abandon the rest of this tick's steps

                self.ticks_done += 1
                if tick_ok:
                    consecutive_errors = 0
                    self._emit_tick("tick", ok=True, detail=f"tick {self.ticks_done} ok")
                else:
                    consecutive_errors += 1
                    if consecutive_errors >= config.ROUTINE_MAX_CONSECUTIVE_ERRORS:
                        self.state = "failed"
                        self.stop_reason = (
                            f"{consecutive_errors} consecutive failing ticks; last: {self.last_error}"
                        )
                        break
        finally:
            if self.state == "running":  # unexpected exit path
                self.state = "failed"
            self.ended_at = time.time()
            self._on_event(
                "routine_end",
                routine_id=self.id,
                state=self.state,
                ticks_done=self.ticks_done,
                errors=self.errors,
                reason=self.stop_reason,
            )

    def _emit_tick(self, tool: str, ok: bool, detail: str) -> None:
        self._on_event(
            "routine_tick",
            routine_id=self.id,
            tick=self.ticks_done + (0 if ok else 1),
            tool=tool,
            ok=ok,
            detail=detail,
        )

    def snapshot(self) -> dict:
        return {
            "routine_id": self.id,
            "description": self.spec.description,
            "schedule": self.spec.schedule_human(),
            "state": self.state,
            "ticks_done": self.ticks_done,
            "errors": self.errors,
            "last_error": self.last_error,
            "stop_reason": self.stop_reason,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }


class RoutineManager:
    """App-level registry: routines outlive the agent run that started them,
    so the UI can list and stop them at any time."""

    def __init__(self) -> None:
        self._routines: dict[str, Routine] = {}
        self._lock = threading.Lock()

    def start(self, spec: RoutineSpec, executor: Executor, on_event: EventSink) -> Routine:
        spec.validate()
        with self._lock:
            active = [r for r in self._routines.values() if r.active]
            if len(active) >= config.ROUTINE_MAX_CONCURRENT:
                raise ValueError(
                    f"Already {len(active)} active routine(s) (max "
                    f"{config.ROUTINE_MAX_CONCURRENT}): the keyboard/mouse is exclusive. "
                    f"Stop {active[0].id} first."
                )
            routine = Routine(spec, executor, on_event)
            self._routines[routine.id] = routine
        routine.start()
        return routine

    def get(self, routine_id: str) -> Routine | None:
        return self._routines.get(routine_id)

    def stop(self, routine_id: str, reason: str = "user requested stop") -> dict:
        routine = self.get(routine_id)
        if routine is None:
            return {"error": f"unknown routine {routine_id}"}
        routine.request_stop(reason)
        routine.join(timeout=15)
        return routine.snapshot()

    def wait(self, routine_id: str) -> dict:
        routine = self.get(routine_id)
        if routine is None:
            return {"error": f"unknown routine {routine_id}"}
        if routine.spec.until_stopped:
            return {
                "error": "cannot wait on an until_stopped routine; it runs until the user "
                "stops it. Finish the task and tell the user how to stop it.",
                **routine.snapshot(),
            }
        routine.join()
        return routine.snapshot()

    def snapshot_all(self) -> list[dict]:
        with self._lock:
            routines = list(self._routines.values())
        return [r.snapshot() for r in sorted(routines, key=lambda r: r.started_at or 0)]
