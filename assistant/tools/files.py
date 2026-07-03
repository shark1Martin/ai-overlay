"""Safe, journaled file operations.

Every mutating function:
  1. scope-checks all involved paths (safety.check_path_allowed),
  2. refuses to overwrite an existing destination (that is a hard-stop the
     agent must surface to the user, not something a tool decides),
  3. records the reverse operation in the run's journal BEFORE mutating.

Reads are scope-checked but not journaled.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .. import safety
from ..journal import Journal


def list_dir(path: str | Path) -> list[dict]:
    """Non-recursive listing with type and size, sorted folders-first."""
    target = safety.check_path_allowed(path)
    if not target.is_dir():
        raise NotADirectoryError(f"{target} is not a directory")
    items = []
    for child in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        items.append(
            {
                "name": child.name,
                "type": "dir" if child.is_dir() else "file",
                "size": child.stat().st_size if child.is_file() else None,
            }
        )
    return items


def read_file(path: str | Path, max_bytes: int = 100_000) -> str:
    target = safety.check_path_allowed(path)
    data = target.read_bytes()[:max_bytes]
    return data.decode("utf-8", errors="replace")


def write_file(path: str | Path, content: str, journal: Journal) -> Path:
    """Create a NEW file. Refuses to overwrite (overwrite is a hard-stop)."""
    target = safety.check_path_allowed(path)
    if target.exists():
        raise safety.HardStop(
            f"Refused to overwrite existing file {target}. Overwrites require explicit user approval."
        )
    journal.record("create", target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def rename(src: str | Path, dst: str | Path, journal: Journal) -> Path:
    source = safety.check_path_allowed(src)
    target = safety.check_path_allowed(dst)
    if not source.exists():
        raise FileNotFoundError(f"{source} does not exist")
    if target.exists():
        raise safety.HardStop(f"Refused: destination {target} already exists (would overwrite).")
    journal.record("rename", source, target)
    source.rename(target)
    return target


def move(src: str | Path, dst: str | Path, journal: Journal) -> Path:
    source = safety.check_path_allowed(src)
    target = safety.check_path_allowed(dst)
    if not source.exists():
        raise FileNotFoundError(f"{source} does not exist")
    if target.exists():
        raise safety.HardStop(f"Refused: destination {target} already exists (would overwrite).")
    journal.record("move", source, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    return target


def copy(src: str | Path, dst: str | Path, journal: Journal) -> Path:
    source = safety.check_path_allowed(src)
    target = safety.check_path_allowed(dst)
    if not source.exists():
        raise FileNotFoundError(f"{source} does not exist")
    if target.exists():
        raise safety.HardStop(f"Refused: destination {target} already exists (would overwrite).")
    journal.record("copy", source, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(str(source), str(target))
    else:
        shutil.copy2(str(source), str(target))
    return target


def delete(path: str | Path, journal: Journal) -> Path:
    """Soft-delete: move into the run's trash folder so undo can restore it.

    Permanent deletion is never performed autonomously.
    """
    source = safety.check_path_allowed(path)
    if not source.exists():
        raise FileNotFoundError(f"{source} does not exist")
    target = journal.trash_destination(source)
    journal.record("delete", source, target)
    shutil.move(str(source), str(target))
    return target


# Dispatch table used by the agent when executing an approved batch plan.
MUTATING_OPS = {
    "rename": rename,
    "move": move,
    "copy": copy,
    "delete": lambda src, dst, journal: delete(src, journal),  # dst ignored
}
