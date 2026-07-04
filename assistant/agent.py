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
from .tools import files, shell

EventCallback = Callable[[dict], None]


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
    ) -> None:
        self.llm = llm
        self.run_id = run_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.logs_dir = logs_dir or config.LOGS_DIR
        self.on_event = on_event or (lambda e: None)
        self.gate = gate or safety.ApprovalGate()
        self.answer_box = answer_box or safety.AnswerBox()
        self.routines = routines or RoutineManager()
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
                        return summary
                    result = self._execute(call, images)
                    self._emit("tool_result", tool=call.name, result=result)
                    results.append((call.name, result))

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
        except (safety.ScopeError, safety.HardStop) as e:
            self._emit("refused", tool=call.name, reason=str(e))
            return {"error": str(e), "refused": True}
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}

    def _dispatch(self, call: ToolCall, images: list[Path]) -> dict:
        name, args = call.name, call.args

        if name == "run_shell":
            return shell.run_shell(str(args["command"])).to_dict()
        if name == "list_dir":
            return {"path": str(args["path"]), "items": files.list_dir(args["path"])}
        if name == "read_file":
            return {"content": files.read_file(args["path"])}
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
    def _apply_file_operations(self, title: str, operations: list) -> dict:
        """Dry-run plan -> blocking approval -> journaled execution.

        Scope is validated while BUILDING the plan, so the user sees refusals in
        the dry run and nothing out-of-scope can ever reach execution.
        """
        plan: list[dict] = []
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
            except Exception as e:
                entry["status"] = f"refused: {e}"
            plan.append(entry)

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
