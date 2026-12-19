"""Choosing which ranked items fit in a token budget.

Every retriever ends the same way: it has candidate items, already ordered
from most to least relevant, and must keep as many as the budget allows.
``MockRetriever`` and the real retriever both call ``select_within_budget``,
so the budget rule lives in one place and is tested once.
"""

from collections.abc import Iterable

from context_engine.models import ContextItem, ContextResponse
from context_engine.tokens import estimate_tokens


def select_within_budget(
    candidates: Iterable[ContextItem], token_budget: int
) -> ContextResponse:
    """Keep the candidates that fit in ``token_budget``, in the given order.

    The caller ranks the candidates; this function never reorders them.
    ``truncated`` is true when at least one candidate was left out.
    """
    # Greedy selection: walk the items in order and keep each one that
    # still fits. An item that does not fit is skipped, not a reason to
    # stop, because a smaller item further on may still fit. Greedy is not
    # optimal (that is the knapsack problem), but it is simple, fast and
    # respects the ranking, which matters more here than packing tightly.
    selected: list[ContextItem] = []
    tokens_used = 0
    skipped = False
    for item in candidates:
        cost = estimate_tokens(item.content)
        if tokens_used + cost > token_budget:
            skipped = True
            continue
        selected.append(item)
        tokens_used += cost

    return ContextResponse(
        items=tuple(selected), tokens_used=tokens_used, truncated=skipped
    )
