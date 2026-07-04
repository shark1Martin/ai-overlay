"""Tests for the provider layer and fallback chain.

No network anywhere: the OpenAI-compatible provider is exercised through
httpx.MockTransport, Gemini only through its pure history->contents converter,
and the chain/agent integration uses scripted stateless providers.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx
import pytest

from assistant import safety
from assistant.agent import Agent
from assistant.llm import (
    AssistantTurn,
    FallbackChain,
    LLMReply,
    OpenAICompatProvider,
    ProviderUnavailable,
    QuotaExhausted,
    ToolCall,
    ToolResultsTurn,
    UserTurn,
    _history_to_gemini_contents,
    _history_to_openai_messages,
)
from tests.test_acceptance import (
    CONVENTION_ANSWER,
    EXPECTED_FOLDERS,
    ORIGINAL_FOLDERS,
    folder_names,
    kebab,
    wait_for,
    work_folder,  # fixture  # noqa: F401
    logs_dir,  # fixture  # noqa: F401
)

SAMPLE_HISTORY = [
    UserTurn("Task from the user: tidy up"),
    AssistantTurn(text="", tool_calls=[ToolCall("list_dir", {"path": "C:\\t"}, id="call_1")]),
    ToolResultsTurn(results=[("call_1", "list_dir", {"items": []})]),
]


# --- message/content conversion --------------------------------------------------
class TestConversion:
    def test_openai_messages(self):
        messages = _history_to_openai_messages(SAMPLE_HISTORY, supports_vision=False)
        assert messages[0]["role"] == "system"
        assert messages[1] == {"role": "user", "content": "Task from the user: tidy up"}
        assistant = messages[2]
        assert assistant["role"] == "assistant"
        assert assistant["tool_calls"][0]["id"] == "call_1"
        assert assistant["tool_calls"][0]["function"]["name"] == "list_dir"
        assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"path": "C:\\t"}
        tool = messages[3]
        assert tool["role"] == "tool" and tool["tool_call_id"] == "call_1"
        assert json.loads(tool["content"]) == {"items": []}

    def test_openai_images_vision_and_placeholder(self, tmp_path):
        shot = tmp_path / "s.png"
        shot.write_bytes(b"fakepng")
        history = [
            UserTurn("t"),
            AssistantTurn(text="", tool_calls=[ToolCall("screenshot", {}, id="c1")]),
            ToolResultsTurn(results=[("c1", "screenshot", {"path": str(shot)})], images=[shot]),
        ]
        with_vision = _history_to_openai_messages(history, supports_vision=True)
        assert with_vision[-1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        without = _history_to_openai_messages(history, supports_vision=False)
        assert "cannot view images" in without[-1]["content"]

    def test_gemini_contents(self):
        from google.genai import types

        contents = _history_to_gemini_contents(SAMPLE_HISTORY, types)
        assert [c.role for c in contents] == ["user", "model", "user"]
        assert contents[1].parts[0].function_call.name == "list_dir"
        fr = contents[2].parts[0].function_response
        assert fr.name == "list_dir" and fr.response == {"result": {"items": []}}


# --- OpenAI-compatible provider over MockTransport --------------------------------
def make_provider(handler, **kwargs) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        "groq",
        "https://api.groq.com/openai/v1",
        "test-key",
        "test-model",
        supports_vision=False,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


class TestOpenAICompatProvider:
    def test_request_shape_and_tool_call_parsing(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["auth"] = request.headers.get("authorization")
            captured["body"] = json.loads(request.read())
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_9",
                                        "type": "function",
                                        "function": {
                                            "name": "list_dir",
                                            "arguments": '{"path": "C:\\\\t"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        reply = make_provider(handler).complete([UserTurn("hello")])
        assert captured["auth"] == "Bearer test-key"
        body = captured["body"]
        assert body["model"] == "test-model"
        assert body["messages"][0]["role"] == "system"
        assert {t["function"]["name"] for t in body["tools"]} >= {"run_shell", "done", "ask_user"}
        assert reply.tool_calls[0].name == "list_dir"
        assert reply.tool_calls[0].args == {"path": "C:\\t"}
        assert reply.tool_calls[0].id == "call_9"

    def test_429_raises_quota_exhausted(self):
        def handler(request):
            return httpx.Response(429, headers={"retry-after": "30"}, text="rate limited")

        with pytest.raises(QuotaExhausted, match="retry-after: 30"):
            make_provider(handler).complete([UserTurn("hi")])

    def test_persistent_5xx_raises_unavailable(self, monkeypatch):
        monkeypatch.setattr("assistant.llm.time.sleep", lambda s: None)
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(503, text="overloaded")

        with pytest.raises(ProviderUnavailable):
            make_provider(handler).complete([UserTurn("hi")])
        assert calls["n"] == OpenAICompatProvider.TRANSIENT_RETRIES

    def test_plain_text_reply(self):
        def handler(request):
            return httpx.Response(
                200, json={"choices": [{"message": {"role": "assistant", "content": "done!"}}]}
            )

        reply = make_provider(handler).complete([UserTurn("hi")])
        assert reply.text == "done!" and reply.tool_calls == []

    def test_tool_use_failed_is_retried(self):
        """Malformed tool-call generations (Groq 400 tool_use_failed) must be
        regenerated, not treated as a dead provider."""
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(
                    400,
                    json={"error": {"code": "tool_use_failed", "failed_generation": "<function=x>"}},
                )
            return httpx.Response(
                200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
            )

        reply = make_provider(handler).complete([UserTurn("hi")])
        assert reply.text == "ok"
        assert calls["n"] == 3

    def test_persistent_tool_use_failed_raises_unavailable(self):
        def handler(request):
            return httpx.Response(
                400, json={"error": {"code": "tool_use_failed", "failed_generation": "<junk>"}}
            )

        with pytest.raises(ProviderUnavailable, match="tool_use_failed"):
            make_provider(handler).complete([UserTurn("hi")])


# --- Fallback chain -----------------------------------------------------------------
class DeadProvider:
    def __init__(self, name="dead"):
        self.name = name
        self.calls = 0

    def complete(self, history):
        self.calls += 1
        raise QuotaExhausted(f"{self.name}: daily cap")


class EchoProvider:
    name = "echo"

    def __init__(self):
        self.seen_lengths = []

    def complete(self, history):
        self.seen_lengths.append(len(history))
        return LLMReply(text="hi from echo")


class TestFallbackChain:
    def test_fails_over_with_full_history_and_sticks(self):
        dead, echo = DeadProvider(), EchoProvider()
        chain = FallbackChain([dead, echo], backoff=0)

        reply = chain.start("tidy up")
        assert reply.text == "hi from echo"
        assert chain._active == 1
        assert echo.seen_lengths == [1]  # [UserTurn]

        chain.continue_with_tool_results([("x", {"ok": 1})])
        # Sticky: dead was not retried; echo replayed User+Assistant+ToolResults.
        assert dead.calls == 1
        assert echo.seen_lengths == [1, 3]

    def test_all_exhausted_raises_after_last_resort_backoff(self, monkeypatch):
        monkeypatch.setattr("assistant.llm.time.sleep", lambda s: None)
        a, b = DeadProvider("a"), DeadProvider("b")
        chain = FallbackChain([a, b], last_resort_attempts=3, backoff=0)
        with pytest.raises(RuntimeError, match="All LLM providers failed"):
            chain.start("t")
        assert a.calls == 1  # not the last resort: one shot
        assert b.calls == 3  # last resort: retried with backoff


# --- Integration: agent completes the rename flow across a mid-run failover ---------
class ScriptedRenameProvider:
    """Stateless rename planner: decides purely from the history tail, so a
    provider that takes over mid-run must see the replayed transcript."""

    def __init__(self, name: str, folder: Path):
        self.name = name
        self.folder = folder
        self.calls = 0

    def complete(self, history):
        self.calls += 1
        last = history[-1]
        if isinstance(last, UserTurn):
            return LLMReply(tool_calls=[ToolCall("ask_user", {"question": "Which convention?"})])
        assert isinstance(last, ToolResultsTurn)
        _id, name, result = last.results[0]
        if name == "ask_user":
            return LLMReply(tool_calls=[ToolCall("list_dir", {"path": str(self.folder)})])
        if name == "list_dir":
            applied = any(
                isinstance(t, ToolResultsTurn) and t.results[0][1] == "apply_file_operations"
                for t in history
            )
            if applied:  # verification pass
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "Renamed and verified."})])
            ops = [
                {
                    "op": "rename",
                    "src": str(self.folder / i["name"]),
                    "dst": str(self.folder / kebab(i["name"])),
                }
                for i in result["items"]
                if i["type"] == "dir" and kebab(i["name"]) != i["name"]
            ]
            return LLMReply(
                tool_calls=[
                    ToolCall("apply_file_operations", {"title": "Rename to x-y-z", "operations": ops})
                ]
            )
        if name == "apply_file_operations":
            return LLMReply(tool_calls=[ToolCall("list_dir", {"path": str(self.folder)})])
        return LLMReply(text=f"unexpected tool result: {name}")


class QuotaAfter:
    """Wrapper that serves N completions, then hits its 'daily cap' forever."""

    def __init__(self, inner, allow: int):
        self.inner = inner
        self.allow = allow
        self.name = f"flaky-{inner.name}"

    def complete(self, history):
        if self.allow <= 0:
            raise QuotaExhausted(f"{self.name}: simulated daily cap")
        self.allow -= 1
        return self.inner.complete(history)


class TestAgentWithChain:
    def test_rename_flow_survives_midrun_failover(self, work_folder, logs_dir):  # noqa: F811
        provider_a = ScriptedRenameProvider("a", work_folder)
        provider_b = ScriptedRenameProvider("b", work_folder)
        chain = FallbackChain([QuotaAfter(provider_a, allow=2), provider_b], backoff=0)

        gate = safety.ApprovalGate()
        answers = safety.AnswerBox()
        agent = Agent(llm=chain, logs_dir=logs_dir, gate=gate, answer_box=answers)
        result: dict = {}
        thread = threading.Thread(
            target=lambda: result.update(summary=agent.run(f"rename folders in {work_folder}")),
            daemon=True,
        )
        thread.start()

        wait_for(lambda: answers.pending_question is not None, message="question")
        answers.answer(CONVENTION_ANSWER)
        wait_for(lambda: gate.pending is not None, message="approval")
        assert folder_names(work_folder) == sorted(ORIGINAL_FOLDERS)
        gate.resolve(True)
        thread.join(timeout=15)
        assert not thread.is_alive()

        assert result["summary"] == "Renamed and verified."
        assert folder_names(work_folder) == EXPECTED_FOLDERS
        # A served 2 calls, then B took over mid-run and finished the task.
        assert provider_a.calls == 2
        assert provider_b.calls == 3
        assert chain._active == 1
