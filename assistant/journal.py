"""Undo journal: every mutating action is recorded with enough detail to reverse it.

One JSONL journal file per run, under logs/<run_id>/journal.jsonl. `undo_last_run`
finds the most recent journal that has not already been undone and replays its
entries in reverse order.

Deletes are implemented as moves into the run's trash folder, so "undo" can
always restore them — the assistant never permanently deletes on its own.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass
class JournalEntry:
    action: str  # rename | move | copy | create | delete
    src: str  # original path (recorded BEFORE the action runs)
    dst: str  # resulting path ("" for create/delete where not applicable)
    timestamp: float

    def to_json(self) -> str:
        return json.dumps(self.__dict__)


class Journal:
    """Per-run journal. Instantiate one per agent run."""

    def __init__(self, run_id: str, logs_dir: Path | None = None) -> None:
        self.run_id = run_id
        self.run_dir = (logs_dir or config.LOGS_DIR) / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.run_dir / "journal.jsonl"
        self.trash_dir = self.run_dir / "trash"

    def record(self, action: str, src: str | Path, dst: str | Path = "") -> None:
        entry = JournalEntry(action=action, src=str(src), dst=str(dst), timestamp=time.time())
        with self.path.open("a", encoding="utf-8") as f:
            f.write(entry.to_json() + "\n")

    def entries(self) -> list[JournalEntry]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(JournalEntry(**json.loads(line)))
        return out

    def trash_destination(self, src: Path) -> Path:
        """Unique path inside this run's trash for a soft-delete."""
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        candidate = self.trash_dir / src.name
        i = 1
        while candidate.exists():
            candidate = self.trash_dir / f"{src.name}.{i}"
            i += 1
        return candidate


def _undo_entry(entry: JournalEntry) -> str:
    """Reverse a single journal entry. Returns a human-readable description."""
    src, dst = Path(entry.src), Path(entry.dst)
    if entry.action in ("rename", "move", "delete"):
        # The item went src -> dst; put it back.
        if dst.exists() and not src.exists():
            dst.rename(src) if entry.action == "rename" else shutil.move(str(dst), str(src))
            return f"restored {src} (was at {dst})"
        return f"skipped {entry.action} of {src}: current state does not match journal"
    if entry.action in ("copy", "create"):
        # We created dst (copy) or src (create); remove what we created.
        created = dst if entry.action == "copy" else src
        if created.exists():
            if created.is_dir():
                shutil.rmtree(created)
            else:
                created.unlink()
            return f"removed created item {created}"
        return f"skipped {entry.action}: {created} no longer exists"
    return f"skipped unknown action {entry.action!r}"


def undo_run(run_id: str, logs_dir: Path | None = None) -> list[str]:
    """Reverse every journaled action of one run, newest first."""
    journal = Journal(run_id, logs_dir=logs_dir)
    results = []
    for entry in reversed(journal.entries()):
        results.append(_undo_entry(entry))
    # Mark as undone so undo_last_run skips it next time.
    (journal.run_dir / "UNDONE").write_text(str(time.time()), encoding="utf-8")
    return results


def last_undoable_run(logs_dir: Path | None = None) -> str | None:
    """Most recent run that journaled mutations and has not been undone."""
    base = logs_dir or config.LOGS_DIR
    if not base.exists():
        return None
    candidates = []
    for run_dir in base.iterdir():
        journal_file = run_dir / "journal.jsonl"
        if journal_file.exists() and not (run_dir / "UNDONE").exists():
            candidates.append((journal_file.stat().st_mtime, run_dir.name))
    if not candidates:
        return None
    return max(candidates)[1]


def undo_last_run(logs_dir: Path | None = None) -> tuple[str | None, list[str]]:
    """Undo the most recent run. Returns (run_id, list of result lines)."""
    run_id = last_undoable_run(logs_dir)
    if run_id is None:
        return None, ["Nothing to undo."]
    return run_id, undo_run(run_id, logs_dir=logs_dir)
