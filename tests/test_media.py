"""Tests for OS-level media control and now-playing lookup.

The real pyautogui keypress and winsdk/WinRT calls are isolated behind
media.pyautogui.press and media._now_playing_async so these tests don't
depend on real hardware or an active media session.
"""

from __future__ import annotations

import pytest

from assistant.agent import Agent
from assistant.llm import LLMReply, ToolCall
from assistant.tools import media
from tests.test_acceptance import logs_dir  # fixture  # noqa: F401


class TestPress:
    @pytest.mark.parametrize(
        "action,key",
        [
            ("play_pause", "playpause"),
            ("next", "nexttrack"),
            ("previous", "prevtrack"),
            ("volume_up", "volumeup"),
            ("volume_down", "volumedown"),
            ("mute", "volumemute"),
        ],
    )
    def test_presses_the_mapped_os_key(self, monkeypatch, action, key):
        pressed = []
        monkeypatch.setattr(media.pyautogui, "press", pressed.append)
        result = media.press(action)
        assert pressed == [key]
        assert result == {"pressed": action}

    def test_unknown_action_raises(self):
        with pytest.raises(ValueError, match="Unknown media action"):
            media.press("shuffle")


class TestNowPlaying:
    def test_reports_the_active_session(self, monkeypatch):
        async def fake():
            return {"app": "SpotifyAB.SpotifyMusic", "title": "Song", "artist": "Artist", "status": "playing"}

        monkeypatch.setattr(media, "_now_playing_async", fake)
        assert media.now_playing() == {
            "app": "SpotifyAB.SpotifyMusic",
            "title": "Song",
            "artist": "Artist",
            "status": "playing",
        }

    def test_reports_no_session(self, monkeypatch):
        async def fake():
            return {"app": None, "title": None, "artist": None, "status": "none"}

        monkeypatch.setattr(media, "_now_playing_async", fake)
        assert media.now_playing()["status"] == "none"


class TestAgentSkipTrackFlow:
    def test_verifies_via_now_playing_instead_of_asking_the_user(self, logs_dir, monkeypatch):
        """The scenario from the bug report: 'skip the current song'. The agent
        should check now_playing, press next, and confirm the title actually
        changed -- never touching focus_window or run_shell."""
        pressed = []
        monkeypatch.setattr(media, "press", lambda action: pressed.append(action) or {"pressed": action})
        state = {"n": 1}

        def fake_now_playing():
            return {"app": "Spotify", "title": f"track-{state['n']}", "artist": "x", "status": "playing"}

        monkeypatch.setattr(media, "now_playing", fake_now_playing)

        class SkipTrackLLM:
            def start(self, task):
                return LLMReply(tool_calls=[ToolCall("now_playing", {})])

            def continue_with_tool_results(self, results, images=None):
                name, result = results[0]
                if name == "now_playing" and result["title"] == "track-1":
                    return LLMReply(tool_calls=[ToolCall("media_control", {"action": "next"})])
                if name == "media_control":
                    state["n"] = 2
                    return LLMReply(tool_calls=[ToolCall("now_playing", {})])
                if name == "now_playing" and result["title"] == "track-2":
                    return LLMReply(tool_calls=[ToolCall("done", {"summary": "skipped: track-1 -> track-2"})])
                return LLMReply(tool_calls=[ToolCall("done", {"summary": "unexpected"})])

        agent = Agent(llm=SkipTrackLLM(), logs_dir=logs_dir)
        summary = agent.run("skip the current song on Spotify")

        assert summary == "skipped: track-1 -> track-2"
        assert pressed == ["next"]
