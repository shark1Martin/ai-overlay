"""Tests for the Windows Search index lookup tool.

The real ADODB/COM call is isolated behind search._run_query so these tests
exercise the SQL shaping (escaping, kind filter, limit clamping) and result
shaping (type mapping, size coercion, shortest-path-first ordering) against
canned rows, without depending on a real, populated Windows Search service.
"""

from __future__ import annotations

import pytest

from assistant.agent import Agent
from assistant.llm import LLMReply, ToolCall
from assistant.tools import search
from tests.test_acceptance import logs_dir  # fixture  # noqa: F401


class TestFind:
    def test_empty_query_short_circuits(self, monkeypatch):
        calls = []
        monkeypatch.setattr(search, "_run_query", lambda sql: calls.append(sql) or [])
        assert search.find("   ") == []
        assert calls == []  # never touches the index for an empty query

    def test_escapes_single_quotes_and_builds_like_clause(self, monkeypatch):
        captured = {}

        def fake_run_query(sql):
            captured["sql"] = sql
            return []

        monkeypatch.setattr(search, "_run_query", fake_run_query)
        search.find("O'Brien's Notes")
        assert "O''Brien''s Notes" in captured["sql"]
        assert "LIKE '%O''Brien''s Notes%'" in captured["sql"]

    @pytest.mark.parametrize(
        "kind,expected_fragment",
        [
            ("file", "System.ItemType <> 'Directory'"),
            ("folder", "System.ItemType = 'Directory'"),
            ("any", None),
        ],
    )
    def test_kind_filter(self, monkeypatch, kind, expected_fragment):
        captured = {}

        def fake_run_query(sql):
            captured["sql"] = sql
            return []

        monkeypatch.setattr(search, "_run_query", fake_run_query)
        search.find("roblox", kind=kind)
        if expected_fragment is None:
            assert "AND System.ItemType" not in captured["sql"]
        else:
            assert expected_fragment in captured["sql"]

    def test_limit_is_clamped(self, monkeypatch):
        captured = {}

        def fake_run_query(sql):
            captured["sql"] = sql
            return []

        monkeypatch.setattr(search, "_run_query", fake_run_query)
        search.find("x", limit=9999)
        assert f"TOP {search._MAX_RESULTS * 3}" in captured["sql"]
        search.find("x", limit=0)
        assert "TOP 3 " in captured["sql"]  # clamped up to 1, overfetch x3

    def test_shapes_and_sorts_results_by_path_length(self, monkeypatch):
        rows = [
            {
                "path": r"C:\Users\me\deep\nested\copy\RobloxPlayerBeta.exe",
                "name": "RobloxPlayerBeta.exe",
                "size": 12345,
                "is_dir": False,
            },
            {
                "path": r"C:\Program Files (x86)\Roblox\Versions\v1\RobloxPlayerBeta.exe",
                "name": "RobloxPlayerBeta.exe",
                "size": "999",
                "is_dir": False,
            },
            {
                "path": r"C:\Program Files (x86)\Roblox",
                "name": "Roblox",
                "size": None,
                "is_dir": True,
            },
        ]
        monkeypatch.setattr(search, "_run_query", lambda sql: rows)
        results = search.find("roblox", limit=20)

        assert [r["path"] for r in results] == sorted((r["path"] for r in rows), key=len)
        by_path = {r["path"]: r for r in results}
        assert by_path[r"C:\Program Files (x86)\Roblox"]["type"] == "dir"
        assert by_path[r"C:\Program Files (x86)\Roblox"]["size"] is None
        assert by_path[r"C:\Program Files (x86)\Roblox\Versions\v1\RobloxPlayerBeta.exe"]["size"] == 999
        assert by_path[r"C:\Program Files (x86)\Roblox\Versions\v1\RobloxPlayerBeta.exe"]["type"] == "file"

    def test_index_unavailable_raises_actionable_error(self, monkeypatch):
        def boom(sql):
            raise OSError("Search service is not running")

        monkeypatch.setattr(search, "_run_query", boom)
        with pytest.raises(RuntimeError, match="Windows Search index is unavailable"):
            search.find("anything")


class TestAgentDispatch:
    def test_find_files_tool_call_delegates_to_search(self, logs_dir, monkeypatch):
        captured = {}

        def fake_find(query, limit, kind):
            captured.update(query=query, limit=limit, kind=kind)
            return [{"path": r"C:\Program Files\Roblox", "name": "Roblox", "type": "dir", "size": None}]

        monkeypatch.setattr(search, "find", fake_find)

        class OneShotLLM:
            def start(self, task):
                return LLMReply(tool_calls=[ToolCall("find_files", {"query": "roblox"})])

            def continue_with_tool_results(self, results, images=None):
                name, result = results[0]
                return LLMReply(tool_calls=[ToolCall("done", {"summary": f"found {len(result['results'])}"})])

        agent = Agent(llm=OneShotLLM(), logs_dir=logs_dir)
        summary = agent.run("find roblox")

        assert summary == "found 1"
        assert captured == {"query": "roblox", "limit": 20, "kind": "any"}
