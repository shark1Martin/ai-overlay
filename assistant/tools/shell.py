"""PowerShell execution tool. The agent's primary path for anything scriptable."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from .. import config, safety


@dataclass
class ShellResult:
    stdout: str
    stderr: str
    exit_code: int

    def to_dict(self) -> dict:
        return {"stdout": self.stdout, "stderr": self.stderr, "exit_code": self.exit_code}


def run_shell(command: str, timeout: int | None = None) -> ShellResult:
    """Run a command through PowerShell and capture its output.

    Commands touching protected system areas are refused before execution
    (ScopeError). Output is truncated to keep LLM context bounded.
    """
    safety.check_shell_command(command)
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=timeout or config.SHELL_TIMEOUT,
            encoding="utf-8",
            errors="replace",
        )
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired:
        return ShellResult("", f"Command timed out after {timeout or config.SHELL_TIMEOUT}s", -1)

    limit = 20_000
    if len(stdout) > limit:
        stdout = stdout[:limit] + f"\n... [truncated {len(stdout) - limit} chars]"
    if len(stderr) > limit:
        stderr = stderr[:limit] + f"\n... [truncated {len(stderr) - limit} chars]"
    return ShellResult(stdout, stderr, code)
