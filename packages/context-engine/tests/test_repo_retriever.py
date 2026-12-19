"""Tests for RepoRetriever, the real ContextRetriever."""

import asyncio
from pathlib import Path

import pytest

from context_engine import ContextRequest, ContextRetriever, Target
from context_engine.repo_retriever import (
    IMPORTED_SCORE,
    IMPORTER_SCORE,
    TARGET_SCORE,
    RepoRetriever,
)

MODELS = """\
class Cart:
    def __init__(self):
        self.items = []

    def total(self):
        return sum(self.items)
"""

SERVICE = """\
from shop.models import Cart


def checkout(cart: Cart) -> int:
    return cart.total()
"""

API = """\
from shop import service


def handle():
    return service.checkout(None)
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    shop = tmp_path / "shop"
    shop.mkdir()
    (shop / "__init__.py").write_text("")
    (shop / "models.py").write_text(MODELS)
    (shop / "service.py").write_text(SERVICE)
    (tmp_path / "api.py").write_text(API)
    (tmp_path / "NOTES.md").write_text("Discount rules apply at checkout.\n")
    return tmp_path


# rg=None uses the pure-Python search, so these tests do not depend on
# ripgrep being installed; test_textsearch.py covers both.
@pytest.fixture
def retriever(repo: Path) -> RepoRetriever:
    return RepoRetriever(repo, rg=None)


def test_is_a_context_retriever(retriever: RepoRetriever) -> None:
    # mypy checks this assignment against the Protocol.
    checked: ContextRetriever = retriever
    assert checked is retriever


def test_target_symbol_returns_its_exact_lines(retriever: RepoRetriever) -> None:
    request = ContextRequest(target=Target(path="shop/models.py", symbol="Cart.total"))

    first = retriever.retrieve_sync(request).items[0]

    assert (first.path, first.start_line, first.end_line) == ("shop/models.py", 5, 6)
    assert first.kind == "method"
    assert first.content == "    def total(self):\n        return sum(self.items)\n"
    assert first.score == TARGET_SCORE
    assert first.reason == "target method Cart.total"


def test_plain_symbol_name_matches_a_method(retriever: RepoRetriever) -> None:
    request = ContextRequest(target=Target(path="shop/models.py", symbol="total"))

    assert retriever.retrieve_sync(request).items[0].start_line == 5


def test_unknown_symbol_falls_back_to_the_whole_file(retriever: RepoRetriever) -> None:
    request = ContextRequest(target=Target(path="shop/models.py", symbol="missing"))

    first = retriever.retrieve_sync(request).items[0]

    assert first.kind == "file"
    assert "'missing' was not found" in first.reason


def test_target_line_returns_the_enclosing_symbol(retriever: RepoRetriever) -> None:
    request = ContextRequest(target=Target(path="shop/service.py", line=5))

    first = retriever.retrieve_sync(request).items[0]

    assert (first.kind, first.start_line, first.end_line) == ("function", 4, 5)
    assert "line 5 is in function checkout" in first.reason


def test_whole_file_target_brings_whole_neighbour_files(
    retriever: RepoRetriever,
) -> None:
    request = ContextRequest(target=Target(path="shop/service.py"))

    items = retriever.retrieve_sync(request).items

    assert [(i.path, i.kind, i.score) for i in items] == [
        ("shop/service.py", "file", TARGET_SCORE),
        ("shop/models.py", "file", IMPORTED_SCORE),
        ("api.py", "file", IMPORTER_SCORE),
    ]
    assert items[1].reason == "imported by the target (shop/service.py)"
    assert items[2].reason == "imports the target (shop/service.py)"


def test_symbol_target_brings_only_the_parts_that_touch_it(
    retriever: RepoRetriever,
) -> None:
    request = ContextRequest(target=Target(path="shop/service.py", symbol="checkout"))

    items = retriever.retrieve_sync(request).items

    assert [(i.path, i.kind, i.start_line, i.end_line) for i in items] == [
        ("shop/service.py", "function", 4, 5),
        # checkout's signature mentions Cart, so the class comes along...
        ("shop/models.py", "class", 1, 6),
        # ...and api.py calls checkout inside handle().
        ("api.py", "function", 4, 5),
    ]
    assert items[1].reason == "defines Cart, which the target uses"
    assert items[2].reason == "imports the target and uses checkout"


def test_importer_that_does_not_use_the_symbol_is_left_out(
    repo: Path, retriever: RepoRetriever
) -> None:
    (repo / "other.py").write_text("from shop import service\n\nX = 1\n")
    request = ContextRequest(target=Target(path="shop/service.py", symbol="checkout"))

    paths = [i.path for i in retriever.retrieve_sync(request).items]

    assert "other.py" not in paths


def test_query_only_request_finds_text_matches(retriever: RepoRetriever) -> None:
    request = ContextRequest(query="where is the discount applied at checkout?")

    items = retriever.retrieve_sync(request).items

    # NOTES.md matches both words, the Python files only "checkout".
    assert items[0].path == "NOTES.md"
    assert "'checkout', 'discount'" in items[0].reason
    assert all(0.1 <= i.score <= 0.4 for i in items)
    # A match inside a function returns that function, not a bare window.
    checkout = next(i for i in items if i.path == "shop/service.py")
    assert (checkout.kind, checkout.start_line) == ("function", 4)


def test_nearby_matches_become_one_snippet(
    repo: Path, retriever: RepoRetriever
) -> None:
    (repo / "notes.txt").write_text("refund\nrefund\n\nrefund\n")

    items = retriever.retrieve_sync(ContextRequest(query="refund")).items

    assert [(i.start_line, i.end_line) for i in items] == [(1, 4)]


def test_text_match_inside_the_target_is_not_repeated(
    retriever: RepoRetriever,
) -> None:
    request = ContextRequest(
        target=Target(path="shop/service.py", symbol="checkout"), query="checkout"
    )

    items = retriever.retrieve_sync(request).items
    ranges = [(i.path, i.start_line, i.end_line) for i in items]

    assert len(ranges) == len(set(ranges))


def test_budget_is_respected(retriever: RepoRetriever) -> None:
    request = ContextRequest(
        target=Target(path="shop/service.py", symbol="checkout"), token_budget=20
    )

    response = retriever.retrieve_sync(request)

    assert response.tokens_used <= 20
    assert response.truncated
    assert response.items[0].path == "shop/service.py"


def test_uncommitted_edits_are_visible(repo: Path, retriever: RepoRetriever) -> None:
    request = ContextRequest(target=Target(path="shop/models.py", symbol="Cart.total"))
    retriever.retrieve_sync(request)

    (repo / "shop" / "models.py").write_text(
        MODELS.replace("sum(self.items)", "sum(self.items) * 2")
    )

    assert "* 2" in retriever.retrieve_sync(request).items[0].content


@pytest.mark.parametrize("path", ["../outside.py", "/etc/passwd", "missing.py"])
def test_paths_outside_the_project_or_missing_are_refused(
    retriever: RepoRetriever, path: str
) -> None:
    with pytest.raises(ValueError, match="outside the project|not a file"):
        retriever.retrieve_sync(ContextRequest(target=Target(path=path)))


def test_retrieve_is_async(retriever: RepoRetriever) -> None:
    request = ContextRequest(target=Target(path="api.py"))

    response = asyncio.run(retriever.retrieve(request))

    assert response.items[0].reason == "target file"
