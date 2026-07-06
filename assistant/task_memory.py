"""Learned playbooks: cache the tool-call sequence of a task that finished
cleanly (reached `done` with no error/refusal/cancellation anywhere along the
way) so a close-enough repeat of the same request can be replayed directly
-- skipping the LLM planning turns that produced it the first time -- instead
of re-derived from scratch.

This does NOT skip safety. A replayed mutation still dry-runs, still shows
the user a plan, and still blocks on Approve/Cancel exactly like a freshly
planned one; the time saved is LLM inference between here, not the gates.
Matching is deliberately simple (word-overlap, no embeddings/network calls):
a normalized task is compared against stored ones by the fraction of its
words that appear in the other (Szymkiewicz-Simpson overlap coefficient),
which handles a shorter follow-up ("skip the song") matching a longer
original ("Can you skip the current song playing on Spotify?") far better
than whole-string similarity does, while still telling "skip" and "pause"
apart. It won't catch synonyms or big rewordings -- that's an accepted
limit; a miss just falls back to normal planning, same as before this
feature existed.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

_OVERLAP_THRESHOLD = 0.7
_STOPWORDS = {
    "a", "an", "and", "can", "for", "in", "is", "it", "me", "my", "of",
    "on", "please", "that", "the", "to", "you", "your",
}


def _normalize(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text)


def _tokens(text: str) -> set[str]:
    return {w for w in _normalize(text).split() if w not in _STOPWORDS}


def _overlap(a: str, b: str) -> float:
    """Fraction of the smaller token set that also appears in the other."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


@dataclass
class Playbook:
    task: str
    tool_calls: list[dict]
    summary: str
    uses: int = 1
    last_used: float = field(default_factory=time.time)


class TaskMemory:
    """Store of {task -> tool_calls} for clean runs.

    With no path (the default), it's in-memory only -- scoped to this one
    Agent/process, nothing persisted, nothing shared. Pass a real path (see
    config.TASK_MEMORY_PATH) to persist across runs and processes; the web
    app does this once at startup and shares the instance across every run.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._playbooks: list[Playbook] = self._load()

    def _load(self) -> list[Playbook]:
        if self.path is None or not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        return [Playbook(**entry) for entry in raw]

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps([asdict(p) for p in self._playbooks], indent=2, default=str), encoding="utf-8"
        )

    def find(self, task: str) -> Playbook | None:
        """The best matching playbook for *task*, or None if nothing clears
        the overlap threshold."""
        best, best_score = None, 0.0
        for p in self._playbooks:
            score = _overlap(task, p.task)
            if score > best_score:
                best, best_score = p, score
        return best if best_score >= _OVERLAP_THRESHOLD else None

    def record(self, task: str, tool_calls: list[dict], summary: str) -> None:
        """Save a clean run's tool-call sequence. Updates (rather than
        duplicates) the closest existing playbook if one is a near match."""
        existing = self.find(task)
        if existing is not None:
            existing.tool_calls = tool_calls
            existing.summary = summary
            existing.uses += 1
            existing.last_used = time.time()
        else:
            self._playbooks.append(Playbook(task=task, tool_calls=tool_calls, summary=summary))
        self._save()

    def forget(self, task: str) -> bool:
        """Remove the closest matching playbook, if any. Returns whether one was removed."""
        hit = self.find(task)
        if hit is None:
            return False
        self._playbooks.remove(hit)
        self._save()
        return True

    def clear(self) -> int:
        """Wipe every stored playbook. Returns how many were removed."""
        count = len(self._playbooks)
        self._playbooks = []
        self._save()
        return count

    def snapshot(self) -> list[dict]:
        """Read-only view for the UI: task, summary, step count, uses, last_used."""
        return [
            {
                "task": p.task,
                "summary": p.summary,
                "steps": len(p.tool_calls),
                "uses": p.uses,
                "last_used": p.last_used,
            }
            for p in sorted(self._playbooks, key=lambda p: p.last_used, reverse=True)
        ]
