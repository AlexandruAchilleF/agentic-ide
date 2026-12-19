"""Tests for the lexical search that feeds query-only requests."""

import shutil
from pathlib import Path

import pytest

from context_engine import textsearch
from context_engine.textsearch import query_terms, search


def test_query_terms_keeps_identifiers_and_drops_common_words() -> None:
    assert query_terms("Why does parse_args crash on empty input?") == [
        "parse_args",
        "crash",
        "empty",
        "input",
    ]


def test_query_terms_are_lowercased_and_distinct() -> None:
    assert query_terms("Cart cart CART total") == ["cart", "total"]


def test_query_terms_are_capped() -> None:
    query = " ".join(f"word{i}" for i in range(20))

    assert len(query_terms(query)) == textsearch.MAX_TERMS


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "cart.py").write_text(
        "def total(cart):\n    return sum(cart)\n\n\ndef runner():\n    pass\n"
    )
    (tmp_path / "notes.md").write_text("The cart total is wrong.\n")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "x.py").write_text("cart = 1\n")
    return tmp_path


# The same tests run once with ripgrep and once with the Python fallback, so
# both produce the same answer. "rg" is skipped where ripgrep is missing.
@pytest.fixture(params=["rg", "python"])
def rg(request: pytest.FixtureRequest) -> str | None:
    if request.param == "python":
        return None
    found = shutil.which("rg")
    if found is None:
        pytest.skip("ripgrep is not installed")
    return found


def _search(root: Path, terms: list[str], rg: str | None) -> textsearch.SearchHits:
    # rg=None forces the fallback even where ripgrep is installed.
    return search(root, terms, rg=rg)


def test_finds_lines_and_terms_per_file(repo: Path, rg: str | None) -> None:
    hits = _search(repo, ["cart", "total"], rg)

    assert set(hits) == {"cart.py", "notes.md"}
    assert hits["cart.py"].lines == [1, 2]
    assert hits["cart.py"].terms == {"cart", "total"}


def test_matches_whole_words_only(repo: Path, rg: str | None) -> None:
    assert _search(repo, ["run"], rg) == {}


def test_underscore_separates_words(tmp_path: Path, rg: str | None) -> None:
    (tmp_path / "s.py").write_text("def select_within_budget():\n    pass\n")

    assert _search(tmp_path, ["budget"], rg)["s.py"].lines == [1]


def test_skips_hidden_directories(repo: Path, rg: str | None) -> None:
    assert ".hidden/x.py" not in _search(repo, ["cart"], rg)


def test_no_terms_means_no_search(repo: Path) -> None:
    assert search(repo, []) == {}
