"""Tests for the context engine's MCP server (the find_symbol tool)."""

import asyncio
from pathlib import Path

import pytest

from context_engine import server
from context_engine.indexer import PythonIndexer


@pytest.fixture
def indexer(tmp_path: Path) -> PythonIndexer:
    (tmp_path / "jobs.py").write_text(
        "def run():\n    pass\n\n\nclass Worker:\n    def run(self):\n        pass\n"
    )
    return PythonIndexer(tmp_path)


def test_lists_every_definition_with_its_line_range(indexer: PythonIndexer) -> None:
    assert server.find_symbol_in(indexer, "run") == (
        "2 definitions of 'run':\n"
        "- jobs.py:1-2 function run\n"
        "- jobs.py:6-7 method Worker.run"
    )


def test_unknown_name_says_what_is_indexed(indexer: PythonIndexer) -> None:
    answer = server.find_symbol_in(indexer, "missing")

    assert answer.startswith("No Python class, function or method named 'missing'")
    assert "grep" in answer


def test_blank_name_asks_for_a_name(indexer: PythonIndexer) -> None:
    assert "Give the name" in server.find_symbol_in(indexer, "  ")


def test_long_result_lists_are_cut(tmp_path: Path) -> None:
    source = "".join(
        f"class C{i}:\n    def run(self):\n        pass\n" for i in range(60)
    )
    (tmp_path / "many.py").write_text(source)

    answer = server.find_symbol_in(PythonIndexer(tmp_path), "run")

    assert answer.startswith("60 definitions of 'run':")
    assert answer.count("\n- ") == server.MAX_MATCHES
    assert "qualified name" in answer


def test_tool_uses_the_root_from_the_environment(
    indexer: PythonIndexer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(server.ROOT_ENV_VAR, str(indexer.root))
    # default_indexer is cached; clear it before and after so this test
    # neither reuses nor leaves behind an indexer for another directory.
    server.default_indexer.cache_clear()
    try:
        assert "method Worker.run" in server.find_symbol("Worker.run")
    finally:
        server.default_indexer.cache_clear()


def test_the_model_sees_one_tool_with_a_name_argument() -> None:
    tools = asyncio.run(server.server.list_tools())

    assert [t.name for t in tools] == ["find_symbol"]
    assert tools[0].input_schema["required"] == ["name"]
    assert "instead of grep" in (tools[0].description or "")
