"""Tests for learned playbooks: caching a clean run's tool-call sequence and
replaying it (skipping LLM planning entirely) on a close-enough repeat.
"""

from __future__ import annotations

import pytest

from assistant.agent import Agent
from assistant.llm import LLMReply, ToolCall
from assistant.task_memory import TaskMemory
from tests.test_acceptance import logs_dir  # fixture  # noqa: F401


class TestMatching:
    def test_short_followup_matches_the_original_phrasing(self):
        mem = TaskMemory()
        mem.record(
            "Can you skip the current song that's playing on Spotify?",
            [{"name": "media_control", "args": {"action": "next"}}],
            "skipped",
        )
        hit = mem.find("skip the song")
        assert hit is not None
        assert hit.summary == "skipped"

    def test_different_action_on_same_app_does_not_match(self):
        mem = TaskMemory()
        mem.record(
            "Can you skip the current song that's playing on Spotify?",
            [{"name": "media_control", "args": {"action": "next"}}],
            "skipped",
        )
        assert mem.find("pause spotify") is None

    def test_unrelated_task_does_not_match(self):
        mem = TaskMemory()
        mem.record("skip the song on spotify", [], "skipped")
        assert mem.find("rename my desktop folders") is None

    def test_recording_a_near_match_updates_rather_than_duplicates(self):
        mem = TaskMemory()
        mem.record("skip the song on spotify", [{"name": "media_control", "args": {"action": "next"}}], "v1")
        mem.record("skip the current song on spotify", [{"name": "media_control", "args": {"action": "next"}}], "v2")
        assert len(mem.snapshot()) == 1
        assert mem.snapshot()[0]["summary"] == "v2"
        assert mem.snapshot()[0]["uses"] == 2


class TestPersistence:
    def test_roundtrips_through_a_file(self, tmp_path):
        path = tmp_path / "task_memory.json"
        mem = TaskMemory(path)
        mem.record("skip the song on spotify", [{"name": "media_control", "args": {"action": "next"}}], "skipped")

        reloaded = TaskMemory(path)
        hit = reloaded.find("skip the song")
        assert hit is not None
        assert hit.summary == "skipped"

    def test_in_memory_default_never_touches_disk(self, tmp_path, monkeypatch):
        # No path given -> nothing should be written anywhere.
        monkeypatch.chdir(tmp_path)
        mem = TaskMemory()
        mem.record("skip the song on spotify", [], "skipped")
        assert list(tmp_path.iterdir()) == []

    def test_clear_and_forget(self, tmp_path):
        path = tmp_path / "task_memory.json"
        mem = TaskMemory(path)
        mem.record("skip the song on spotify", [], "skipped")
        mem.record("rename my desktop folders", [], "renamed")
        assert len(mem.snapshot()) == 2

        assert mem.forget("skip the song") is True
        assert len(mem.snapshot()) == 1
        assert mem.forget("skip the song") is False  # already gone

        assert mem.clear() == 1
        assert mem.snapshot() == []


class TestAgentReplay:
    def test_clean_run_is_cached_and_then_replayed_without_touching_the_llm(self, logs_dir):
        mem = TaskMemory()

        class OneShotLLM:
            def start(self, task):
                return LLMReply(tool_calls=[ToolCall("screenshot", {})])

            def continue_with_tool_results(self, results, images=None):
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "took a screenshot"})])

        agent = Agent(llm=OneShotLLM(), logs_dir=logs_dir, task_memory=mem)
        first = agent.run("take a screenshot of my screen")
        assert first == "took a screenshot"
        assert len(mem.snapshot()) == 1

        class PoisonedLLM:
            """Any call is a test failure: replay must not reach the LLM at all."""

            def start(self, task):
                raise AssertionError("replay should not call llm.start")

            def continue_with_tool_results(self, results, images=None):
                raise AssertionError("replay should not call llm.continue_with_tool_results")

        events: list[dict] = []
        agent2 = Agent(llm=PoisonedLLM(), logs_dir=logs_dir, task_memory=mem, on_event=events.append)
        second = agent2.run("please take a screenshot")

        assert "took a screenshot" in second
        assert "replayed from memory" in second
        assert any(e["type"] == "memory_hit" for e in events)

    def test_run_with_an_error_is_never_cached(self, logs_dir, tmp_path):
        mem = TaskMemory()
        missing = tmp_path / "does-not-exist"

        class ErrorThenDoneLLM:
            def start(self, task):
                return LLMReply(tool_calls=[ToolCall("read_file", {"path": str(missing)})])

            def continue_with_tool_results(self, results, images=None):
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "gave up"})])

        agent = Agent(llm=ErrorThenDoneLLM(), logs_dir=logs_dir, task_memory=mem)
        agent.run(f"read {missing}")
        assert mem.snapshot() == []

    def test_stale_replay_falls_back_to_normal_planning(self, logs_dir, tmp_path):
        """If the world has changed since the playbook was recorded (here: the
        recorded path no longer exists), replay bails out cleanly and the
        agent re-plans through the LLM instead of surfacing a raw error."""
        mem = TaskMemory()
        missing = tmp_path / "gone"
        mem.record(
            f"list the folder at {missing}",
            [{"name": "list_dir", "args": {"path": str(missing)}}],
            "listed it",
        )

        class RePlanningLLM:
            def __init__(self):
                self.called = False

            def start(self, task):
                self.called = True
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "re-planned from scratch"})])

            def continue_with_tool_results(self, results, images=None):
                raise AssertionError("not expected in this test")

        llm = RePlanningLLM()
        agent = Agent(llm=llm, logs_dir=logs_dir, task_memory=mem)
        summary = agent.run(f"list the folder at {missing}")

        assert llm.called, "a stale replay must fall back to real planning"
        assert summary == "re-planned from scratch"
