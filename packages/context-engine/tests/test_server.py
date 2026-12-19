"""Tests for the context engine's MCP server and its three tools."""

import asyncio
from pathlib import Path

import pytest

from context_engine import server
from context_engine.indexer import PythonIndexer
from context_engine.repo_retriever import RepoRetriever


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


@pytest.fixture
def project(tmp_path: Path) -> PythonIndexer:
    """A small package where two files import models.py and one imports nothing."""
    pkg = tmp_path / "shop"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "models.py").write_text("class Item:\n    pass\n")
    (pkg / "cart.py").write_text("from .models import Item\n")
    (pkg / "api.py").write_text("from shop import models\nimport json\n")
    (pkg / "lonely.py").write_text("x = 1\n")
    # A second models.py, so the bare name "models.py" is ambiguous.
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "models.py").write_text("")
    return PythonIndexer(tmp_path)


def test_importers_are_listed_sorted(project: PythonIndexer) -> None:
    assert server.importers_of_in(project, "shop/models.py") == (
        "2 files import 'shop/models.py':\n- shop/api.py\n- shop/cart.py"
    )


def test_a_unique_path_suffix_is_enough(project: PythonIndexer) -> None:
    answer = server.importers_of_in(project, "cart.py")

    assert answer == "No project file imports 'shop/cart.py'."


def test_an_ambiguous_suffix_lists_the_candidates(project: PythonIndexer) -> None:
    answer = server.importers_of_in(project, "models.py")

    assert answer.startswith("'models.py' matches 2 files")
    assert "- other/models.py" in answer
    assert "- shop/models.py" in answer


def test_a_suffix_must_be_whole_path_parts(project: PythonIndexer) -> None:
    # "odels.py" is a substring of "models.py" but not a whole path part.
    assert server.importers_of_in(project, "odels.py").startswith("No Python file")


def test_absolute_and_dot_slash_paths_are_accepted(project: PythonIndexer) -> None:
    expected = server.importers_of_in(project, "shop/models.py")
    absolute = str(project.root / "shop" / "models.py")

    assert server.importers_of_in(project, absolute) == expected
    assert server.importers_of_in(project, "./shop/models.py") == expected


def test_unknown_file_says_what_is_indexed(project: PythonIndexer) -> None:
    answer = server.importers_of_in(project, "README.md")

    assert answer.startswith("No Python file matches 'README.md'")


def test_blank_path_asks_for_a_path(project: PythonIndexer) -> None:
    assert "Give the path" in server.importers_of_in(project, " ")


def test_the_graph_sees_files_changed_after_the_first_call(
    project: PythonIndexer,
) -> None:
    server.importers_of_in(project, "shop/models.py")
    (project.root / "shop" / "lonely.py").write_text("from . import models\n")

    assert "- shop/lonely.py" in server.importers_of_in(project, "shop/models.py")


def test_the_model_sees_the_tools_with_their_arguments() -> None:
    tools = {t.name: t for t in asyncio.run(server.server.list_tools())}

    assert sorted(tools) == ["find_symbol", "get_context", "importers_of"]
    assert tools["find_symbol"].input_schema["required"] == ["name"]
    assert "instead of grep" in (tools["find_symbol"].description or "")
    assert tools["importers_of"].input_schema["required"] == ["path"]
    assert "import" in (tools["importers_of"].description or "")
    # Every get_context argument is optional; the tool itself checks that
    # at least a path or a query is given.
    assert (
        "required" not in tools["get_context"].input_schema
        or not (tools["get_context"].input_schema["required"])
    )


@pytest.fixture
def retriever(project: PythonIndexer) -> RepoRetriever:
    return RepoRetriever(project.root, indexer=project, rg=None)


def test_get_context_lists_items_with_reasons_and_code(
    retriever: RepoRetriever,
) -> None:
    answer = server.get_context_in(retriever, path="shop/models.py", symbol="Item")

    # api.py imports models.py but never uses Item, so only cart.py follows.
    assert answer.startswith("2 items, ")
    assert "## shop/models.py:1-2 class (score 1.00)\nWhy: target class Item\n" in (
        answer
    )
    assert "```python\nclass Item:\n    pass\n```" in answer
    assert "Why: imports the target and uses Item" in answer


def test_get_context_accepts_a_query_alone(retriever: RepoRetriever) -> None:
    answer = server.get_context_in(retriever, query="Item")

    assert "Why: mentions 'item'" in answer


def test_get_context_treats_empty_strings_as_missing(
    retriever: RepoRetriever,
) -> None:
    answer = server.get_context_in(retriever, path="", symbol="", line=0, query="")

    assert answer.startswith("Invalid get_context call")
    assert "target or query" in answer


def test_get_context_needs_a_path_for_a_symbol(retriever: RepoRetriever) -> None:
    assert "give `path` too" in server.get_context_in(retriever, symbol="Item")


def test_get_context_reports_a_bad_path(retriever: RepoRetriever) -> None:
    answer = server.get_context_in(retriever, path="../secret.py")

    assert answer.startswith("Cannot get context: '../secret.py' is outside")


def test_get_context_says_when_the_budget_cut_something(
    retriever: RepoRetriever,
) -> None:
    answer = server.get_context_in(retriever, path="shop/models.py", token_budget=5)

    assert "of 5 tokens (truncated" in answer


def test_fence_is_longer_than_backticks_in_the_code() -> None:
    assert server._fence("x = '```'") == "````"
    assert server._fence("plain") == "```"
