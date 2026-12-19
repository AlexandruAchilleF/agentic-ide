"""Tests for the greedy budget selection shared by every retriever."""

from context_engine.models import ContextItem
from context_engine.selection import select_within_budget


def _item(content: str, score: float = 0.5) -> ContextItem:
    return ContextItem(
        path="a.py",
        start_line=1,
        end_line=1,
        kind="snippet",
        content=content,
        score=score,
        reason="test",
    )


def test_keeps_everything_that_fits() -> None:
    items = [_item("abcd"), _item("efgh")]  # 1 token each

    response = select_within_budget(items, token_budget=10)

    assert response.items == tuple(items)
    assert response.tokens_used == 2
    assert not response.truncated


def test_skips_an_item_that_does_not_fit_but_keeps_later_ones() -> None:
    big, small = _item("x" * 40), _item("abcd")  # 10 tokens, 1 token

    response = select_within_budget([big, small], token_budget=5)

    assert response.items == (small,)
    assert response.tokens_used == 1
    assert response.truncated


def test_keeps_the_given_order() -> None:
    # Ranking is the caller's job; selection must not reorder.
    low, high = _item("abcd", score=0.1), _item("efgh", score=0.9)

    response = select_within_budget([low, high], token_budget=10)

    assert response.items == (low, high)


def test_no_candidates_is_an_empty_untruncated_response() -> None:
    response = select_within_budget([], token_budget=10)

    assert response.items == ()
    assert response.tokens_used == 0
    assert not response.truncated
