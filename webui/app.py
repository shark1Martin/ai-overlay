"""FastAPI server: the assistant's own front end.

The UI surfaces the safety rails; it does not implement them. Approvals and
answers are delivered to the agent thread through the blocking primitives in
assistant.safety, which the agent enforces regardless of who is connected.

create_app() accepts an llm_factory so tests can inject a scripted fake LLM
and exercise the full task -> question -> approval -> undo flow over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from assistant import config, journal, safety
from assistant.agent import Agent
from assistant.routines import RoutineManager
from assistant.task_memory import TaskMemory

STATIC_DIR = Path(__file__).parent / "static"


class TaskRequest(BaseModel):
    text: str


class AnswerRequest(BaseModel):
    text: str


class ApproveRequest(BaseModel):
    approve: bool


class Run:
    """One agent run: the thread, its gate/answer box, and its event history."""

    def __init__(
        self,
        task: str,
        llm_factory,
        logs_dir: Path | None,
        routines: RoutineManager,
        task_memory: TaskMemory,
    ) -> None:
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.task = task
        self.status = "running"
        self.events: list[dict] = []
        self._events_lock = threading.Lock()
        self.gate = safety.ApprovalGate()
        self.answer_box = safety.AnswerBox()
        self.agent = Agent(
            llm=llm_factory(),
            run_id=self.id,
            logs_dir=logs_dir,
            on_event=self._on_event,
            gate=self.gate,
            answer_box=self.answer_box,
            routines=routines,
            task_memory=task_memory,
        )
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def _work(self) -> None:
        try:
            self.agent.run(self.task)
            if self.status == "running":
                self.status = "done"
        except Exception as e:
            self.status = "error"
            self._on_event({"type": "error", "run_id": self.id, "message": str(e)})

    def _on_event(self, event: dict) -> None:
        with self._events_lock:
            self.events.append(event)
        if event["type"] == "question":
            self.status = "waiting_answer"
        elif event["type"] == "approval_required":
            self.status = "waiting_approval"
        elif event["type"] in ("answer", "approval_decision"):
            self.status = "running"
        elif event["type"] == "done":
            self.status = "done"
        elif event["type"] == "error":
            self.status = "error"

    def snapshot(self) -> dict:
        with self._events_lock:
            events = list(self.events)
        pending = self.gate.pending
        return {
            "run_id": self.id,
            "task": self.task,
            "status": self.status,
            "events": events,
            "pending_question": self.answer_box.pending_question,
            "pending_approval": (
                {"title": pending.title, "plan": pending.plan} if pending else None
            ),
        }


def create_app(
    llm_factory=None, logs_dir: Path | None = None, task_memory_path: Path | None = None
) -> FastAPI:
    app = FastAPI(title="Desktop Assistant")
    runs: dict[str, Run] = {}
    app.state.runs = runs
    app.state.logs_dir = logs_dir or config.LOGS_DIR
    # App-level: routines outlive the run that started them, so the UI can
    # always list and stop them.
    app.state.routines = RoutineManager()
    # App-level too: playbooks persist across runs (and process restarts, via
    # config.TASK_MEMORY_PATH) rather than being scoped to one run.
    app.state.task_memory = TaskMemory(
        task_memory_path if task_memory_path is not None else config.TASK_MEMORY_PATH
    )

    if llm_factory is None:

        def llm_factory():  # real provider chain, created per run
            from assistant.llm import build_default_chain

            return build_default_chain()

    app.state.llm_factory = llm_factory

    def get_run(run_id: str) -> Run:
        run = runs.get(run_id)
        if run is None:
            raise HTTPException(404, f"Unknown run {run_id}")
        return run

    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.post("/api/task")
    async def start_task(req: TaskRequest):
        if not req.text.strip():
            raise HTTPException(400, "Task text is empty")
        run = Run(
            req.text.strip(),
            app.state.llm_factory,
            app.state.logs_dir,
            app.state.routines,
            app.state.task_memory,
        )
        runs[run.id] = run
        return {"run_id": run.id}

    @app.get("/api/state/{run_id}")
    async def state(run_id: str):
        return get_run(run_id).snapshot()

    @app.get("/api/events/{run_id}")
    async def events(run_id: str):
        run = get_run(run_id)

        async def stream():
            sent = 0
            while True:
                with run._events_lock:
                    new = run.events[sent:]
                for event in new:
                    sent += 1
                    yield {"event": event["type"], "data": json.dumps(event, default=str)}
                if run.status in ("done", "error") and sent >= len(run.events):
                    yield {"event": "end", "data": json.dumps({"status": run.status})}
                    return
                await asyncio.sleep(0.2)

        return EventSourceResponse(stream())

    @app.post("/api/answer/{run_id}")
    async def answer(run_id: str, req: AnswerRequest):
        run = get_run(run_id)
        if not run.answer_box.answer(req.text):
            raise HTTPException(409, "No question is pending for this run")
        return {"ok": True}

    @app.post("/api/approve/{run_id}")
    async def approve(run_id: str, req: ApproveRequest):
        run = get_run(run_id)
        if not run.gate.resolve(req.approve):
            raise HTTPException(409, "No approval is pending for this run")
        return {"ok": True, "approved": req.approve}

    @app.post("/api/undo")
    async def undo():
        run_id, results = journal.undo_last_run(app.state.logs_dir)
        return {"run_id": run_id, "results": results}

    @app.get("/api/routines")
    async def list_routines():
        return {"routines": app.state.routines.snapshot_all()}

    @app.post("/api/routines/{routine_id}/stop")
    async def stop_routine(routine_id: str):
        result = app.state.routines.stop(routine_id)
        if result.get("error"):
            raise HTTPException(404, result["error"])
        return result

    @app.get("/api/memory")
    async def list_memory():
        return {"playbooks": app.state.task_memory.snapshot()}

    @app.post("/api/memory/clear")
    async def clear_memory():
        return {"removed": app.state.task_memory.clear()}

    @app.get("/api/runs")
    async def list_runs():
        return {
            "runs": [
                {"run_id": r.id, "task": r.task, "status": r.status}
                for r in sorted(runs.values(), key=lambda r: r.id, reverse=True)
            ]
        }

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
