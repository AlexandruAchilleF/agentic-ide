"""Command-line demo: ``context-engine explain``.

Runs ``RepoRetriever`` on a repository and shows, for one request, what the
engine chose, why, what it left out to fit the budget, and how many tokens
that is compared with sending the whole repository. It is the demo of step 5
in the plan: the evidence that the engine gives a model less, better-chosen
code than reading files blindly.

Usage (from the repo root)::

    uv run --project packages/context-engine context-engine explain \\
        packages/context-engine/src/context_engine/indexer.py::find_everywhere \\
        --budget 2000
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from context_engine.models import (
    DEFAULT_TOKEN_BUDGET,
    ContextItem,
    ContextRequest,
    Target,
)
from context_engine.repo_retriever import RepoRetriever
from context_engine.selection import select_within_budget
from context_engine.textsearch import project_files
from context_engine.tokens import estimate_tokens


def parse_target(text: str) -> Target:
    """``a.py`` -> whole file, ``a.py::Cls.run`` -> symbol, ``a.py:42`` -> line."""
    path, sep, symbol = text.partition("::")
    if sep:
        return Target(path=path, symbol=symbol)
    # rpartition: only the last ":" can start a line number.
    head, sep, line = text.rpartition(":")
    if sep and line.isdigit():
        return Target(path=head, line=int(line))
    return Target(path=text)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="context-engine",
        description="Deep context engine for the OrchestronAI agentic IDE.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    explain = commands.add_parser(
        "explain",
        help="show what context the engine picks for a target or query, and why",
    )
    explain.add_argument(
        "target",
        nargs="?",
        help="path[::symbol] or path:line, relative to --root; optional with --query",
    )
    explain.add_argument("-q", "--query", help="the task, in free text")
    explain.add_argument(
        "-b",
        "--budget",
        type=int,
        default=DEFAULT_TOKEN_BUDGET,
        help=f"token budget (default {DEFAULT_TOKEN_BUDGET})",
    )
    explain.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="repository root (default: the current directory)",
    )
    explain.add_argument(
        "--show-code", action="store_true", help="also print the chosen code"
    )
    return parser


def _row(number: str, item: ContextItem) -> str:
    where = f"{item.path}:{item.start_line}-{item.end_line}"
    tokens = estimate_tokens(item.content)
    return (
        f"{number:>3}  {item.score:4.2f}  {tokens:>6}  {where:<52} "
        f"{item.kind:<8}  {item.reason}"
    )


def explain(args: argparse.Namespace) -> int:
    """Run one request and print the report; return the exit code."""
    root: Path = args.root.resolve()
    target = parse_target(args.target) if args.target else None
    request = ContextRequest(target=target, query=args.query, token_budget=args.budget)

    retriever = RepoRetriever(root)
    candidates = retriever.candidates(request)
    response = select_within_budget(candidates, request.token_budget)
    chosen = set(response.items)
    skipped = [c for c in candidates if c not in chosen]

    print(f"Root:   {root}")
    if target is not None:
        print(f"Target: {args.target}")
    if args.query:
        print(f"Query:  {args.query}")
    print(f"Budget: {request.token_budget} tokens\n")

    header = f"{'#':>3}  score  tokens  {'location':<52} {'kind':<8}  why"
    print("Chosen, most relevant first:")
    print(header)
    for number, item in enumerate(response.items, start=1):
        print(_row(str(number), item))
    if skipped:
        print("\nLeft out, did not fit the budget:")
        print(header)
        for item in skipped:
            print(_row("-", item))

    print(
        f"\nUsed {response.tokens_used} of {request.token_budget} tokens "
        f"({len(response.items)} of {len(candidates)} candidates)."
    )
    _print_savings(root, response.tokens_used)

    if args.show_code:
        for item in response.items:
            print(f"\n--- {item.path}:{item.start_line}-{item.end_line} ---")
            print(item.content.rstrip())
    return 0


def _print_savings(root: Path, tokens_used: int) -> None:
    """Compare the context with the cost of sending every project file."""
    total, files = 0, 0
    for path in project_files(root):
        try:
            total += estimate_tokens((root / path).read_text(encoding="utf-8"))
        except (UnicodeDecodeError, OSError):
            continue  # binary files are not something a model would read
        files += 1
    if total == 0 or tokens_used == 0:
        return
    print(
        f"Whole repository: {total} tokens in {files} text files; this context "
        f"is {100 * tokens_used / total:.1f}% of it ({total // tokens_used}x smaller)."
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of the ``context-engine`` command."""
    args = _build_parser().parse_args(argv)
    try:
        return explain(args)
    except ValueError as error:
        # A bad path or an invalid request: a one-line message, not a traceback.
        print(f"context-engine: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
