"""Central configuration: API keys, model, scope roots, autonomy limits.

Everything path-related is computed at runtime (never hardcode a username).
"""

from __future__ import annotations

import os
import string
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - dotenv is in requirements but optional at runtime
    pass

# --- Runtime model -----------------------------------------------------------
# Single constant so the model can be swapped in one place. Must support vision
# + function calling. Override with the ASSISTANT_MODEL env var.
def _clean_model(value: str) -> str:
    """Guard against stray whitespace/slashes in env-provided model names."""
    return value.strip().strip("/")


# Default to flash: pro's free-tier quota is a handful of requests per day,
# which one agent task exhausts. Override with ASSISTANT_MODEL for paid keys.
MODEL_NAME: str = _clean_model(os.environ.get("ASSISTANT_MODEL", "gemini-2.5-flash"))


def get_api_key() -> str:
    """Return GEMINI_API_KEY or raise with a clear, actionable message."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Get a key from https://aistudio.google.com/apikey "
            "and either `set GEMINI_API_KEY=...` or put it in a .env file (see .env.example)."
        )
    return key


# --- Provider fallback chain ---------------------------------------------------
# Ordered list of providers to try; on quota exhaustion the agent falls through
# to the next one mid-task. Providers without a configured key are skipped.
#   gemini -> GEMINI_API_KEY (vision + tools; first because it sees screenshots)
#   groq   -> GROQ_API_KEY   (OpenAI-compatible, huge free tier)
#   custom -> OPENAI_COMPAT_BASE_URL/_API_KEY/_MODEL (OpenRouter, Cerebras,
#             GitHub Models, local Ollama - anything OpenAI-compatible)
def get_provider_order() -> list[str]:
    raw = os.environ.get("ASSISTANT_PROVIDERS", "gemini,groq,custom")
    return [name.strip().lower() for name in raw.split(",") if name.strip()]


GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
# gpt-oss-120b is markedly more reliable at tool calling than the Llama 3.x
# hosts (llama-3.3 tends to emit malformed pseudo-XML tool calls under a large
# tool set). Text-only; screenshots fall back to the placeholder note.
GROQ_MODEL: str = _clean_model(os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"))

OPENAI_COMPAT_BASE_URL: str = os.environ.get("OPENAI_COMPAT_BASE_URL", "").strip().rstrip("/")
OPENAI_COMPAT_MODEL: str = _clean_model(os.environ.get("OPENAI_COMPAT_MODEL", ""))

# Substrings that mark an OpenAI-compatible model as vision-capable; overridable
# per provider with GROQ_VISION / OPENAI_COMPAT_VISION = 1|0.
VISION_MODEL_MARKERS = ("llama-4", "scout", "maverick", "vision", "-vl", "pixtral", "gemma3")


# --- Scope -------------------------------------------------------------------
def _detect_data_drives() -> list[Path]:
    """Fixed drives other than the system drive count as user data drives."""
    system_drive = os.environ.get("SystemDrive", "C:").upper().rstrip("\\")
    drives: list[Path] = []
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if f"{letter}:" == system_drive:
            continue
        if os.path.exists(root):
            drives.append(Path(root))
    return drives


def get_allowed_roots() -> list[Path]:
    """The current user's profile plus any non-system data drives."""
    roots = [Path.home()]
    roots.extend(_detect_data_drives())
    return roots


def get_denied_roots() -> list[Path]:
    """System paths that are hard-refused even though the account could touch them."""
    system_drive = os.environ.get("SystemDrive", "C:")
    return [
        Path(os.environ.get("SystemRoot", f"{system_drive}\\Windows")),
        Path(os.environ.get("ProgramFiles", f"{system_drive}\\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", f"{system_drive}\\Program Files (x86)")),
        Path(os.environ.get("ProgramData", f"{system_drive}\\ProgramData")),
    ]


# --- Autonomy ----------------------------------------------------------------
# "supervised": every batch mutation dry-runs and blocks on the approval gate
# (the only level currently implemented; the constant exists so a future
# "readonly" or "full" level has a single switch point).
AUTONOMY_LEVEL: str = "supervised"

MAX_STEPS: int = int(os.environ.get("ASSISTANT_MAX_STEPS", "40"))
# Abort after this many consecutive identical tool calls (runaway protection).
NO_PROGRESS_LIMIT: int = 3
# Seconds a single shell command may run.
SHELL_TIMEOUT: int = 60

# --- Routines (scheduled keyboard/mouse/tool loops) ----------------------------
# Anti-spam floor for tick intervals; raise/lower deliberately if needed.
ROUTINE_MIN_INTERVAL: float = float(os.environ.get("ASSISTANT_ROUTINE_MIN_INTERVAL", "0.1"))
# The keyboard/mouse is exclusive hardware — one takeover at a time.
ROUTINE_MAX_CONCURRENT: int = 1
# A routine that keeps failing aborts instead of flailing forever.
ROUTINE_MAX_CONSECUTIVE_ERRORS: int = 3

# --- Paths -------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = REPO_ROOT / "logs"
# Learned playbooks (see assistant/task_memory.py): persists across runs and
# process restarts, shared by the whole web app.
TASK_MEMORY_PATH = REPO_ROOT / "task_memory.json"
