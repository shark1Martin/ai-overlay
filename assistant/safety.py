"""Scope checks, hard-stops, and the blocking approval gate.

These rails live server-side in the agent: the web UI only *surfaces* them.
Nothing that bypasses the UI can bypass these checks, because every mutating
tool wrapper calls into this module before touching the filesystem.
"""

from __future__ import annotations

import contextvars
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import config


class ScopeError(PermissionError):
    """Raised when an operation targets a path outside the allowed scope."""


class HardStop(Exception):
    """Raised when an action requires explicit human confirmation and none was given."""


# --- Scope override ------------------------------------------------------------
# Scope refusals are not the final word: the agent asks the user (via the
# ApprovalGate, same as a file-mutation plan) before actually refusing, and
# retries the same call with this flag set if they approve. It is a
# contextvar rather than a parameter so every check in the call graph (the
# free-form shell screen, every path check inside tools/files.py) honors one
# approval without threading a flag through each function signature.
_bypass = contextvars.ContextVar("scope_bypass", default=False)


@contextmanager
def scope_override():
    """Temporarily bypass path/shell scope checks on this thread.

    Only enter this after the user has explicitly approved an out-of-scope
    action (see Agent._ask_scope_override) — it is what turns that approval
    into an actual bypass for the retried call.
    """
    token = _bypass.set(True)
    try:
        yield
    finally:
        _bypass.reset(token)


# --- Path scope ---------------------------------------------------------------
def _is_under(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def check_path_allowed(path: str | Path) -> Path:
    """Resolve *path* and verify it is inside the allowed scope.

    Denied roots win over allowed roots (e.g. a junction from the profile into
    C:\\Windows is still refused). Returns the resolved path on success.
    """
    resolved = Path(path).expanduser().resolve()

    if _bypass.get():
        return resolved

    for denied in config.get_denied_roots():
        if _is_under(resolved, denied.resolve()):
            raise ScopeError(
                f"Refused: '{resolved}' is inside the protected system path '{denied}'."
            )

    for allowed in config.get_allowed_roots():
        if _is_under(resolved, allowed.resolve()):
            return resolved

    raise ScopeError(
        f"Refused: '{resolved}' is outside the allowed scope "
        f"(your user profile and data drives)."
    )


# --- Shell command screening ---------------------------------------------------
# Patterns that indicate a shell command is touching protected areas or doing
# something the agent must never do autonomously. This is a backstop for the
# free-form shell tool; file operations should go through tools/files.py which
# has exact path checks.
_DENIED_COMMAND_PATTERNS: list[tuple[str, str]] = [
    (r"(?i)[a-z]:\\windows\b", "references the Windows system directory"),
    (r"(?i)[a-z]:\\program files", "references Program Files"),
    (r"(?i)[a-z]:\\programdata", "references ProgramData"),
    # Negative lookbehind excludes "-Format" as a cmdlet PARAMETER (e.g.
    # Get-Date -Format 'HH:mm:ss') while still catching the bare command
    # ("format c:") and the actual disk-wipe cmdlet ("Format-Volume").
    (r"(?i)(?<!-)\bformat(-volume)?\b", "formats a volume"),
    (r"(?i)\breg(\.exe)?\s+(add|delete)\b", "edits the registry"),
    (r"(?i)\bbcdedit\b", "edits boot configuration"),
    (r"(?i)\bnet\s+user\b", "changes user accounts"),
    (r"(?i)set-executionpolicy", "changes PowerShell execution policy"),
    (r"(?i)\bshutdown\b|\brestart-computer\b|\bstop-computer\b", "shuts down or restarts the machine"),
    (r"(?i)remove-item .*-recurse.*[a-z]:\\\s*($|['\"])", "recursively deletes a drive root"),
]


def check_shell_command(command: str) -> None:
    """Refuse shell commands that touch protected areas. Raises ScopeError."""
    if _bypass.get():
        return
    for pattern, why in _DENIED_COMMAND_PATTERNS:
        if re.search(pattern, command):
            raise ScopeError(f"Refused shell command: it {why}. Command: {command!r}")


# --- Approval gate --------------------------------------------------------------
@dataclass
class PendingApproval:
    """A dry-run plan waiting for the user's Approve/Cancel decision."""

    title: str
    # Human-readable before -> after lines (rendered as a diff in the UI).
    plan: list[dict]
    decision: bool | None = None
    _event: threading.Event = field(default_factory=threading.Event, repr=False)

    def resolve(self, approved: bool) -> None:
        self.decision = approved
        self._event.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Block the agent thread until the user decides. Returns the decision."""
        if not self._event.wait(timeout):
            raise HardStop(f"Approval for '{self.title}' timed out with no decision.")
        return bool(self.decision)


class ApprovalGate:
    """Blocking bridge between the agent thread and whoever supervises it.

    The agent calls `request(...)` and blocks. The web UI (or a test) calls
    `resolve(...)`. Only one approval can be pending per gate at a time, which
    matches the sequential agent loop.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.pending: PendingApproval | None = None

    def request(self, title: str, plan: list[dict], timeout: float | None = None) -> bool:
        with self._lock:
            approval = PendingApproval(title=title, plan=plan)
            self.pending = approval
        try:
            return approval.wait(timeout)
        finally:
            with self._lock:
                self.pending = None

    def resolve(self, approved: bool) -> bool:
        """Resolve the pending approval. Returns False if nothing was pending."""
        with self._lock:
            if self.pending is None:
                return False
            self.pending.resolve(approved)
            return True


class AnswerBox:
    """Same blocking bridge, but for free-text clarifying answers."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._answer: str | None = None
        self.pending_question: str | None = None

    def ask(self, question: str, timeout: float | None = None) -> str:
        self._event.clear()
        self._answer = None
        self.pending_question = question
        try:
            if not self._event.wait(timeout):
                raise HardStop(f"No answer received for question: {question!r}")
            return self._answer or ""
        finally:
            self.pending_question = None

    def answer(self, text: str) -> bool:
        if self.pending_question is None:
            return False
        self._answer = text
        self._event.set()
        return True
