"""Gemini client: vision + function calling behind a small mockable interface.

The agent only depends on two methods (`start`, `continue_with_tool_results`)
returning an `LLMReply`, so tests substitute a scripted fake without network.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config

# --- Interface ----------------------------------------------------------------
@dataclass
class ToolCall:
    name: str
    args: dict


@dataclass
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


SYSTEM_PROMPT = """\
You are a careful Windows desktop assistant that completes tasks on the user's
behalf. You work in an observe -> plan -> act -> verify loop.

Rules, in priority order:
1. If the task's target, scope, or intent is ambiguous, call ask_user BEFORE
   acting. Never guess about anything destructive.
2. Prefer scriptable paths: run_shell (PowerShell) or the file tools for file
   operations, data work, and system queries. Use GUI tools only when no
   scriptable path exists; use the web_* tools (a real browser) for web tasks,
   never blind screen clicks.
3. ALL batch file mutations (rename/move/copy/delete) must go through
   apply_file_operations, which shows the user a dry-run plan and waits for
   approval. Do not mutate files via run_shell.
4. Hard stops you must never do autonomously: permanent deletion, overwriting
   existing files, sending messages or email, submitting forms, purchases or
   payments, entering credentials. NEVER type a password anywhere.
5. After acting, VERIFY: re-list the directory, re-run a query, or take a new
   screenshot, and confirm the result matches the intent. Self-correct on
   mismatch.
6. When the task is complete and verified, call done with a concise summary of
   what changed.

You may only operate inside the user's profile and data drives; system paths
are refused by the tools themselves.
"""

# Gemini function declarations for every tool the agent exposes.
TOOL_DECLARATIONS = [
    {
        "name": "run_shell",
        "description": "Run a PowerShell command and return stdout/stderr/exit_code. Read-only queries and computations. Do NOT use for batch file mutations (use apply_file_operations).",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
    {
        "name": "list_dir",
        "description": "List a directory (non-recursive): name, type (dir/file), size.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file (truncated to 100KB).",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "apply_file_operations",
        "description": "Propose a batch of file mutations. A dry-run before->after plan is shown to the user, and execution blocks until they Approve or Cancel. op is one of rename|move|copy|delete. dst is ignored for delete.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "One-line summary of the batch."},
                "operations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string"},
                            "src": {"type": "string"},
                            "dst": {"type": "string"},
                        },
                        "required": ["op", "src"],
                    },
                },
            },
            "required": ["title", "operations"],
        },
    },
    {
        "name": "screenshot",
        "description": "Capture the primary monitor. The image is attached to the next turn so you can see the screen.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "list_windows",
        "description": "List visible top-level windows (title, geometry, active/minimized).",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "focus_window",
        "description": "Bring the first window whose title contains the substring to the foreground.",
        "parameters": {
            "type": "object",
            "properties": {"title_substring": {"type": "string"}},
            "required": ["title_substring"],
        },
    },
    {
        "name": "gui_click_control",
        "description": "Click a control in another app located by UI Automation name/role (preferred over coordinates).",
        "parameters": {
            "type": "object",
            "properties": {
                "window_title": {"type": "string"},
                "control_name": {"type": "string"},
                "control_type": {"type": "string", "description": "Optional UIA type, e.g. Button"},
            },
            "required": ["window_title", "control_name"],
        },
    },
    {
        "name": "gui_type_text",
        "description": "Type text into the focused control. Refuses credential-like content.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "gui_press_keys",
        "description": "Press a key combination, e.g. ['ctrl','s'] or ['enter'].",
        "parameters": {
            "type": "object",
            "properties": {"keys": {"type": "array", "items": {"type": "string"}}},
            "required": ["keys"],
        },
    },
    {
        "name": "gui_click_at",
        "description": "Raw coordinate click. LAST resort when no accessible control exists.",
        "parameters": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "string"},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "web_goto",
        "description": "Open a URL in the controlled browser.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "web_read_text",
        "description": "Read the visible text of the current browser page.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "web_click",
        "description": "Click an element by CSS selector or visible text.",
        "parameters": {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
        },
    },
    {
        "name": "web_fill",
        "description": "Fill an input by CSS selector. Refuses credential fields. Never submits forms.",
        "parameters": {
            "type": "object",
            "properties": {"selector": {"type": "string"}, "value": {"type": "string"}},
            "required": ["selector", "value"],
        },
    },
    {
        "name": "ask_user",
        "description": "Ask the user a clarifying question and wait for their answer.",
        "parameters": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
    {
        "name": "done",
        "description": "Finish the task with a concise summary of what was done and verified.",
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
]


class GeminiClient:
    """Chat session against the configured Gemini model with our tool set.

    Uses the supported `google-genai` SDK (the older `google-generativeai`
    package is end-of-life).
    """

    MAX_RETRIES = 4

    def __init__(self, model_name: str | None = None) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(api_key=config.get_api_key())
        self._model_name = model_name or config.MODEL_NAME
        self._chat = None

    def start(self, task: str) -> LLMReply:
        types = self._types
        self._chat = self._client.chats.create(
            model=self._model_name,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
            ),
        )
        return self._send(f"Task from the user: {task}")

    def continue_with_tool_results(
        self, results: list[tuple[str, dict]], images: list[Path] | None = None
    ) -> LLMReply:
        types = self._types
        parts = [
            types.Part.from_function_response(name=name, response={"result": result})
            for name, result in results
        ]
        for image in images or []:
            parts.append(
                types.Part.from_bytes(data=Path(image).read_bytes(), mime_type="image/png")
            )
        return self._send(parts)

    def _send(self, content) -> LLMReply:
        # Transient 429/5xx retry with exponential backoff (mirrors the retry
        # policy the previous Rust client used).
        last_error: Exception | None = None
        for attempt in range(self.MAX_RETRIES):
            try:
                response = self._chat.send_message(content)
                return self._parse(response)
            except Exception as e:  # SDK raises several exception types for HTTP errors
                msg = str(e)
                if any(code in msg for code in ("429", "500", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE")):
                    last_error = e
                    time.sleep(2**attempt)
                    continue
                raise
        raise RuntimeError(f"Gemini request failed after {self.MAX_RETRIES} retries: {last_error}")

    @staticmethod
    def _parse(response) -> LLMReply:
        reply = LLMReply()
        candidate = response.candidates[0]
        for part in candidate.content.parts or []:
            if getattr(part, "function_call", None) and part.function_call.name:
                fc = part.function_call
                reply.tool_calls.append(ToolCall(name=fc.name, args=dict(fc.args)))
            elif getattr(part, "text", None):
                reply.text += part.text
        return reply
