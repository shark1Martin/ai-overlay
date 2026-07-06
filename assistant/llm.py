"""LLM layer: vision + function calling behind a small mockable interface.

The agent only depends on two methods (`start`, `continue_with_tool_results`)
returning an `LLMReply` — normally served by a `FallbackChain` of providers.

Providers are STATELESS: each implements `complete(history) -> LLMReply` and
converts the chain's canonical history to its own wire format per request.
That is what makes mid-task failover correct — when one provider hits its
quota, the next replays the full transcript and continues seamlessly.

  GeminiProvider       google-genai SDK (vision + tools)
  OpenAICompatProvider any /chat/completions endpoint: Groq, OpenRouter,
                       Cerebras, GitHub Models, local Ollama
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import config

log = logging.getLogger("assistant.llm")


# --- Interface ----------------------------------------------------------------
@dataclass
class ToolCall:
    name: str
    args: dict
    id: str = ""  # provider call id (synthesized when the provider has none)


@dataclass
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


# --- Canonical conversation history --------------------------------------------
@dataclass
class UserTurn:
    text: str


@dataclass
class AssistantTurn:
    text: str
    tool_calls: list[ToolCall]


@dataclass
class ToolResultsTurn:
    # (tool_call_id, tool_name, result_dict) aligned with the previous
    # AssistantTurn's tool_calls.
    results: list[tuple[str, str, dict]]
    images: list[Path] = field(default_factory=list)


History = list  # list[UserTurn | AssistantTurn | ToolResultsTurn]


# --- Provider failure taxonomy --------------------------------------------------
class ProviderFailure(Exception):
    """Base: the chain fails over to the next provider on any of these."""


class QuotaExhausted(ProviderFailure):
    """HTTP 429 / RESOURCE_EXHAUSTED — rate or daily quota hit."""


class ProviderUnavailable(ProviderFailure):
    """Persistent 5xx, network failure, or a bad key/config."""


SYSTEM_PROMPT = """\
You are a careful Windows desktop assistant that completes tasks on the user's
behalf. You work in an observe -> plan -> act -> verify loop.

Rules, in priority order:
1. If the task's target, scope, or intent is ambiguous, call ask_user BEFORE
   acting. Never guess about anything destructive.
2. Prefer scriptable paths: run_shell (PowerShell) or the file tools for file
   operations, data work, and system queries. When you need to LOCATE
   something by name (an app install, a document, a folder) call find_files
   first instead of guessing a path or recursively walking directories — it
   queries the Windows Search index directly and is both faster and less
   likely to trip a scope refusal than blind guessing. For media playback
   (skip/previous/play-pause/volume) use media_control directly — it is a
   global OS key that reaches whichever app is playing regardless of focus,
   so do NOT hunt for or focus the player's window first, and do NOT try to
   fake the keypress via run_shell/SendKeys. Verify with now_playing (before
   vs. after) instead of asking the user whether it worked. Use GUI tools
   only when no scriptable path exists; use the web_* tools (a real browser)
   for web tasks, never blind screen clicks.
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
7. For anything repeated or scheduled ("every N seconds", "for M minutes",
   "N times", "until I say stop"), do NOT loop tool calls yourself — call
   start_routine ONCE with the steps and schedule. It shows the user the plan
   for approval, then ticks locally without you in the loop. Prefer
   gui_click_control steps (re-locates the control by name every tick) over
   fixed gui_click_at coordinates. For bounded routines call wait_routine,
   verify the outcome, then done. For until_stopped routines finish with done
   and tell the user they can stop it from the Routines panel (or abort any
   takeover by slamming the mouse into the top-left screen corner).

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
        "name": "find_files",
        "description": "Search the Windows Search index by filename (fast; no recursive directory walk). Use this FIRST when you need to locate something by name — an app install, a document, a folder — instead of guessing a path or recursively listing directories.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Substring to match against the file/folder name."},
                "limit": {"type": "integer", "description": "Max results, default 20."},
                "kind": {"type": "string", "description": "'file', 'folder', or 'any' (default)."},
            },
            "required": ["query"],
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
        "name": "media_control",
        "description": "Press a global OS media key (play_pause, next, previous, volume_up, volume_down, mute). Routed by Windows' System Media Transport Controls to whichever app currently holds the active media session -- do NOT focus_window or click into the player first, that isn't how media keys work and just wastes steps.",
        "parameters": {
            "type": "object",
            "properties": {"action": {"type": "string"}},
            "required": ["action"],
        },
    },
    {
        "name": "now_playing",
        "description": "Read the OS's active media session: app, title, artist, status (playing/paused/stopped/none). Call this BEFORE and AFTER a media_control action to verify it actually happened (e.g. title changed) instead of asking the user to check.",
        "parameters": {"type": "object", "properties": {}},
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
        "name": "delay",
        "description": "Sleep for up to 300 seconds (e.g. wait for a UI to settle).",
        "parameters": {
            "type": "object",
            "properties": {"seconds": {"type": "number"}},
            "required": ["seconds"],
        },
    },
    {
        "name": "start_routine",
        "description": "Run a repeated/scheduled sequence of steps locally (autoclicker, keep-alive keypress, periodic screenshot or check). The user sees the schedule+steps and must approve; ticks then run WITHOUT you in the loop. Each step is one allowed tool call: gui_click_control, gui_click_at, gui_type_text, gui_press_keys, focus_window, list_windows, screenshot, run_shell, list_dir, read_file, find_files, media_control, now_playing, delay. Provide every_seconds plus EXACTLY ONE bound: count, duration_seconds, or until_stopped=true.",
        "parameters": {
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": "One line, e.g. 'click OK in Backup window'"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string"},
                            "args": {"type": "object", "description": "Arguments for that tool"},
                        },
                        "required": ["tool"],
                    },
                },
                "every_seconds": {"type": "number", "description": "Interval between tick starts"},
                "count": {"type": "integer", "description": "Total number of ticks"},
                "duration_seconds": {"type": "number", "description": "Run ticks until this much time has passed"},
                "until_stopped": {"type": "boolean", "description": "Run until the user stops it"},
            },
            "required": ["description", "steps", "every_seconds"],
        },
    },
    {
        "name": "wait_routine",
        "description": "Block until a bounded routine finishes; returns its final stats. Not valid for until_stopped routines.",
        "parameters": {
            "type": "object",
            "properties": {"routine_id": {"type": "string"}},
            "required": ["routine_id"],
        },
    },
    {
        "name": "stop_routine",
        "description": "Stop a running routine now.",
        "parameters": {
            "type": "object",
            "properties": {"routine_id": {"type": "string"}},
            "required": ["routine_id"],
        },
    },
    {
        "name": "list_routines",
        "description": "List all routines with state and tick counts.",
        "parameters": {"type": "object", "properties": {}},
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


# --- Gemini provider -------------------------------------------------------------
def _history_to_gemini_contents(history: History, types) -> list:
    contents = []
    for turn in history:
        if isinstance(turn, UserTurn):
            contents.append(types.Content(role="user", parts=[types.Part(text=turn.text)]))
        elif isinstance(turn, AssistantTurn):
            parts = []
            if turn.text:
                parts.append(types.Part(text=turn.text))
            for tc in turn.tool_calls:
                parts.append(
                    types.Part(function_call=types.FunctionCall(name=tc.name, args=tc.args))
                )
            if parts:
                contents.append(types.Content(role="model", parts=parts))
        elif isinstance(turn, ToolResultsTurn):
            parts = [
                types.Part.from_function_response(name=name, response={"result": result})
                for (_id, name, result) in turn.results
            ]
            for image in turn.images:
                parts.append(
                    types.Part.from_bytes(data=Path(image).read_bytes(), mime_type="image/png")
                )
            contents.append(types.Content(role="user", parts=parts))
    return contents


class GeminiProvider:
    """Stateless Gemini completion via the supported `google-genai` SDK
    (the older `google-generativeai` package is end-of-life)."""

    TRANSIENT_RETRIES = 3

    def __init__(self, model_name: str | None = None) -> None:
        from google import genai
        from google.genai import errors, types

        self._types = types
        self._errors = errors
        self._client = genai.Client(api_key=config.get_api_key())
        self.model = model_name or config.MODEL_NAME
        self.name = f"gemini:{self.model}"

    def complete(self, history: History) -> LLMReply:
        types = self._types
        contents = _history_to_gemini_contents(history, types)
        gen_config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
        )
        last_error: Exception | None = None
        for attempt in range(self.TRANSIENT_RETRIES):
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=contents, config=gen_config
                )
                return self._parse(response)
            except self._errors.APIError as e:
                code = getattr(e, "code", None)
                msg = str(e)
                if code == 429 or "RESOURCE_EXHAUSTED" in msg:
                    raise QuotaExhausted(f"{self.name}: {msg[:300]}") from e
                if code in (500, 502, 503) or "UNAVAILABLE" in msg:
                    last_error = e
                    time.sleep(1 + attempt)
                    continue
                # 400/401/403 etc.: bad key or request — this provider is out.
                raise ProviderUnavailable(f"{self.name}: {msg[:300]}") from e
            except (QuotaExhausted, ProviderUnavailable):
                raise
            except Exception as e:  # DNS/TLS/socket-level failures
                last_error = e
                time.sleep(1 + attempt)
        raise ProviderUnavailable(f"{self.name}: gave up after retries: {last_error}")

    @staticmethod
    def _parse(response) -> LLMReply:
        reply = LLMReply()
        candidate = response.candidates[0]
        for part in candidate.content.parts or []:
            if getattr(part, "function_call", None) and part.function_call.name:
                fc = part.function_call
                reply.tool_calls.append(
                    ToolCall(name=fc.name, args=dict(fc.args), id=f"g_{uuid.uuid4().hex[:8]}")
                )
            elif getattr(part, "text", None):
                reply.text += part.text
        return reply


# --- OpenAI-compatible provider (Groq, OpenRouter, Cerebras, Ollama, ...) --------
def _history_to_openai_messages(history: History, supports_vision: bool) -> list[dict]:
    messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for turn in history:
        if isinstance(turn, UserTurn):
            messages.append({"role": "user", "content": turn.text})
        elif isinstance(turn, AssistantTurn):
            msg: dict = {"role": "assistant", "content": turn.text or None}
            if turn.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id or f"call_{i}",
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.args, default=str)},
                    }
                    for i, tc in enumerate(turn.tool_calls)
                ]
            messages.append(msg)
        elif isinstance(turn, ToolResultsTurn):
            for call_id, _name, result in turn.results:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(result, default=str),
                    }
                )
            if turn.images:
                if supports_vision:
                    content: list[dict] = [{"type": "text", "text": "Screenshot(s) attached."}]
                    for image in turn.images:
                        b64 = base64.b64encode(Path(image).read_bytes()).decode()
                        content.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{b64}"},
                            }
                        )
                    messages.append({"role": "user", "content": content})
                else:
                    messages.append(
                        {
                            "role": "user",
                            "content": "[A screenshot was captured but this model cannot view "
                            "images. Rely on the textual tool results instead.]",
                        }
                    )
    return messages


class OpenAICompatProvider:
    """Any /chat/completions endpoint with function calling.

    Our TOOL_DECLARATIONS are plain JSON-schema dicts, so they map 1:1 into the
    OpenAI `tools` format. Uses httpx directly — no per-provider SDK needed.
    """

    TRANSIENT_RETRIES = 3

    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        supports_vision: bool | None = None,
        transport=None,  # test seam: httpx.MockTransport
    ) -> None:
        import httpx

        self.name = f"{name}:{model}"
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        if supports_vision is None:
            supports_vision = any(m in model.lower() for m in config.VISION_MODEL_MARKERS)
        self.supports_vision = supports_vision
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._http = httpx.Client(headers=headers, timeout=120.0, transport=transport)

    def complete(self, history: History) -> LLMReply:
        body = {
            "model": self.model,
            "messages": _history_to_openai_messages(history, self.supports_vision),
            "tools": [{"type": "function", "function": d} for d in TOOL_DECLARATIONS],
            "tool_choice": "auto",
        }
        last_error: str | None = None
        for attempt in range(self.TRANSIENT_RETRIES):
            try:
                resp = self._http.post(self._url, json=body)
            except Exception as e:
                last_error = str(e)
                time.sleep(1 + attempt)
                continue
            if resp.status_code == 429:
                retry_after = resp.headers.get("retry-after", "?")
                raise QuotaExhausted(
                    f"{self.name}: 429 (retry-after: {retry_after}) {resp.text[:200]}"
                )
            if resp.status_code in (500, 502, 503, 504):
                last_error = f"{resp.status_code}: {resp.text[:200]}"
                time.sleep(1 + attempt)
                continue
            if resp.status_code == 400 and "tool_use_failed" in resp.text:
                # The model emitted malformed tool-call syntax; a regeneration
                # usually fixes it. Not a provider/config failure.
                last_error = f"tool_use_failed: {resp.text[:200]}"
                continue
            if resp.status_code != 200:
                raise ProviderUnavailable(f"{self.name}: {resp.status_code}: {resp.text[:300]}")
            return self._parse(resp.json())
        raise ProviderUnavailable(f"{self.name}: gave up after retries: {last_error}")

    @staticmethod
    def _parse(data: dict) -> LLMReply:
        message = data["choices"][0]["message"]
        reply = LLMReply(text=message.get("content") or "")
        for tc in message.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            reply.tool_calls.append(
                ToolCall(name=tc["function"]["name"], args=args, id=tc.get("id", ""))
            )
        return reply


# --- Fallback chain ---------------------------------------------------------------
class FallbackChain:
    """Implements the agent-facing interface over an ordered provider list.

    On QuotaExhausted/ProviderUnavailable the next provider takes over with the
    full canonical history. The switch is sticky for the rest of the run; each
    new run starts back at the first provider (per-minute quotas recover). If
    the LAST provider hits quota there is nothing to fall through to, so it
    backs off and retries before giving up.
    """

    def __init__(self, providers: list, last_resort_attempts: int = 4, backoff: float = 5.0):
        if not providers:
            raise ValueError("FallbackChain needs at least one provider")
        self.providers = providers
        self.last_resort_attempts = last_resort_attempts
        self.backoff = backoff
        self.history: History = []
        self._active = 0

    def start(self, task: str) -> LLMReply:
        self.history = [UserTurn(f"Task from the user: {task}")]
        self._active = 0
        return self._complete()

    def continue_with_tool_results(
        self, results: list[tuple[str, dict]], images: list[Path] | None = None
    ) -> LLMReply:
        last_calls = next(
            (t.tool_calls for t in reversed(self.history) if isinstance(t, AssistantTurn)), []
        )
        triples = []
        for i, (name, result) in enumerate(results):
            # The agent returns results in tool_calls order, so align by index.
            if i < len(last_calls) and last_calls[i].name == name:
                call_id = last_calls[i].id or f"call_{len(self.history)}_{i}"
            else:
                call_id = f"call_{len(self.history)}_{i}"
            triples.append((call_id, name, result))
        self.history.append(ToolResultsTurn(results=triples, images=list(images or [])))
        return self._complete()

    def _complete(self) -> LLMReply:
        errors: list[str] = []
        for idx in range(self._active, len(self.providers)):
            provider = self.providers[idx]
            is_last = idx == len(self.providers) - 1
            attempts = self.last_resort_attempts if is_last else 1
            for attempt in range(attempts):
                try:
                    reply = provider.complete(self.history)
                except ProviderFailure as e:
                    errors.append(str(e))
                    log.warning("provider failed: %s", e)
                    if is_last and attempt < attempts - 1 and isinstance(e, QuotaExhausted):
                        time.sleep(self.backoff * (attempt + 1))
                        continue
                    break  # fail over to the next provider
                if idx != self._active:
                    log.warning("failed over to provider %s", provider.name)
                self._active = idx
                self.history.append(AssistantTurn(text=reply.text, tool_calls=reply.tool_calls))
                return reply
        raise RuntimeError("All LLM providers failed: " + " | ".join(errors))


def build_default_chain() -> FallbackChain:
    """Assemble the chain from env config, skipping unconfigured providers."""
    providers: list = []
    for name in config.get_provider_order():
        if name == "gemini" and os.environ.get("GEMINI_API_KEY", "").strip():
            providers.append(GeminiProvider())
        elif name == "groq" and os.environ.get("GROQ_API_KEY", "").strip():
            vision_env = os.environ.get("GROQ_VISION", "").strip()
            providers.append(
                OpenAICompatProvider(
                    "groq",
                    config.GROQ_BASE_URL,
                    os.environ["GROQ_API_KEY"].strip(),
                    config.GROQ_MODEL,
                    supports_vision=vision_env in ("1", "true") if vision_env else None,
                )
            )
        elif name == "custom" and config.OPENAI_COMPAT_BASE_URL and config.OPENAI_COMPAT_MODEL:
            vision_env = os.environ.get("OPENAI_COMPAT_VISION", "").strip()
            providers.append(
                OpenAICompatProvider(
                    "custom",
                    config.OPENAI_COMPAT_BASE_URL,
                    os.environ.get("OPENAI_COMPAT_API_KEY", ""),
                    config.OPENAI_COMPAT_MODEL,
                    supports_vision=vision_env in ("1", "true") if vision_env else None,
                )
            )
    if not providers:
        raise RuntimeError(
            "No LLM provider is configured. Set GEMINI_API_KEY and/or GROQ_API_KEY "
            "(or OPENAI_COMPAT_BASE_URL + OPENAI_COMPAT_MODEL) — see .env.example."
        )
    log.info("LLM chain: %s", " -> ".join(p.name for p in providers))
    return FallbackChain(providers)
