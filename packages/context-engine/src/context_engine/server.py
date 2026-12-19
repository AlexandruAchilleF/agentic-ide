"""MCP server that exposes the context engine to OpenCode (ADR-0003).

OpenCode starts this module as a separate process (``opencode.jsonc``,
server name ``context-engine``) and talks to it over stdin/stdout. Each
function decorated with ``@server.tool()`` becomes a tool the model can call;
its docstring and type hints become the description and argument schema the
model sees, so they are written for the model, not only for us.

There are three tools, each answering what grep answers badly:

- ``find_symbol``, built on ``PythonIndexer``: the exact lines of a symbol;
- ``importers_of``, built on ``ImportGraph``: which project files import a
  given file, i.e. what may break if it changes;
- ``get_context``, built on ``RepoRetriever``: the code relevant to a target
  or a task, ranked and cut to a token budget, with a reason per item.

The server replaces the orchestrator's walking-skeleton stub under the same
server name.
"""

import os
from functools import cache
from pathlib import Path

from mcp.server import MCPServer
from pydantic import ValidationError

from context_engine.imports import ImportGraph
from context_engine.indexer import PythonIndexer, Symbol
from context_engine.models import (
    DEFAULT_TOKEN_BUDGET,
    ContextRequest,
    ContextResponse,
    Target,
)
from context_engine.repo_retriever import RepoRetriever

# Environment variable that overrides the indexed directory. Without it we
# index the working directory, which is the repository root when OpenCode
# starts us with `uv run --project packages/context-engine` from the root.
ROOT_ENV_VAR = "CONTEXT_ENGINE_ROOT"

# A common name such as `__init__` can match hundreds of methods. Past this
# limit the list costs more tokens than it saves, so we cut it and tell the
# model to ask with a qualified name instead.
MAX_MATCHES = 50

server = MCPServer("context-engine")


# @cache turns this into a function that builds the indexer once and then
# returns the same object, so its per-file cache survives between tool calls.
@cache
def default_indexer() -> PythonIndexer:
    return PythonIndexer(Path(os.environ.get(ROOT_ENV_VAR) or os.getcwd()))


def _describe(symbol: Symbol) -> str:
    where = f"{symbol.path}:{symbol.start_line}-{symbol.end_line}"
    return f"- {where} {symbol.kind} {symbol.name}"


def find_symbol_in(indexer: PythonIndexer, name: str) -> str:
    """Answer a find_symbol call with the given indexer, as text for the model.

    Kept separate from the tool so tests can pass an indexer over a
    temporary directory instead of the real repository.
    """
    name = name.strip()
    if not name:
        return "Give the name of a Python class, function or method."

    matches = indexer.find_everywhere(name)
    if not matches:
        return (
            f"No Python class, function or method named '{name}' was found. "
            "Only definitions are indexed (not variables, imports or "
            "non-Python files); use grep for other text."
        )

    count = len(matches)
    header = f"{count} definition{'s' if count != 1 else ''} of '{name}':"
    lines = [header, *(_describe(s) for s in matches[:MAX_MATCHES])]
    if count > MAX_MATCHES:
        lines.append(
            f"(showing the first {MAX_MATCHES}; ask with a qualified name "
            "such as 'Class.method' to narrow it down)"
        )
    return "\n".join(lines)


@server.tool()
def find_symbol(name: str) -> str:
    """Find where a Python class, function or method is defined.

    Use this instead of grep when you know a symbol's name but not its file.
    `name` is a plain name (`parse`, which also matches methods such as
    `Parser.parse`) or a qualified one (`Parser.parse`). Returns every
    definition as `path:start-end kind name`, with 1-based inclusive lines
    that include decorators; read exactly that line range to see the code.
    """
    return find_symbol_in(default_indexer(), name)


def _resolve_path(indexer: PythonIndexer, path: str) -> str | list[str]:
    """Map the path the model gave to project files.

    Returns the one matching relative path, or the list of candidates when
    there are none or several. The model may give the full relative path, an
    absolute path, ``./a/b.py`` or only the last parts (``b.py``), so a
    suffix is accepted if it is made of whole path parts.
    """
    cleaned = path.strip().replace("\\", "/")
    root = indexer.root.as_posix().rstrip("/") + "/"
    if cleaned.startswith(root):
        cleaned = cleaned[len(root) :]
    # removeprefix (not lstrip) so only one leading "./" goes, not dots that
    # belong to the name, e.g. ".hidden.py".
    cleaned = cleaned.removeprefix("./")

    files = list(indexer.python_files())
    if cleaned in files:
        return cleaned
    # The "/" in front makes "odels.py" fail to match "shop/models.py".
    matches = [f for f in files if f.endswith("/" + cleaned)]
    return matches[0] if len(matches) == 1 else matches


def importers_of_in(indexer: PythonIndexer, path: str) -> str:
    """Answer an importers_of call with the given indexer, as text for the model.

    Kept separate from the tool for the same reason as ``find_symbol_in``.
    """
    if not path.strip():
        return "Give the path of a Python file of the project, e.g. 'pkg/models.py'."

    resolved = _resolve_path(indexer, path)
    if isinstance(resolved, list):
        if not resolved:
            return (
                f"No Python file matches '{path.strip()}'. Give a path relative "
                "to the repository root; only .py files are in the import graph."
            )
        candidates = "\n".join(f"- {f}" for f in resolved)
        return (
            f"'{path.strip()}' matches {len(resolved)} files; ask again with "
            f"one of these paths:\n{candidates}"
        )

    # A new graph on every call: the files may have changed since the last
    # one, and building it is cheap at our size (see imports.py).
    importers = ImportGraph.build(indexer).importers_of(resolved)
    if not importers:
        return f"No project file imports '{resolved}'."
    count = len(importers)
    header = f"{count} file{'s' if count != 1 else ''} import '{resolved}':"
    return "\n".join([header, *(f"- {f}" for f in importers)])


@server.tool()
def importers_of(path: str) -> str:
    """List the project's Python files that import the given Python file.

    Use this before changing a file's public names, to see what may break,
    instead of grepping for import statements: it also resolves relative
    imports (`from . import x`) and `from pkg import module`. `path` is
    relative to the repository root (`pkg/models.py`); a unique ending such
    as `models.py` is enough. Only imports between project files count, not
    the standard library or third-party packages.
    """
    return importers_of_in(default_indexer(), path)


@cache
def default_retriever() -> RepoRetriever:
    # Shares the indexer, so get_context and find_symbol use one parse cache.
    return RepoRetriever(default_indexer().root, indexer=default_indexer())


def _fence(content: str) -> str:
    """A Markdown code fence longer than any run of backticks in ``content``."""
    longest, run = 0, 0
    for char in content:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


def format_response(response: ContextResponse, budget: int) -> str:
    """Render a ContextResponse as text the model can read and cite."""
    count = len(response.items)
    header = (
        f"{count} item{'s' if count != 1 else ''}, "
        f"{response.tokens_used} of {budget} tokens"
    )
    if response.truncated:
        header += " (truncated: some relevant code did not fit the budget)"
    blocks = [header + "."]
    for item in response.items:
        fence = _fence(item.content)
        language = "python" if item.path.endswith(".py") else ""
        blocks.append(
            f"## {item.path}:{item.start_line}-{item.end_line} {item.kind} "
            f"(score {item.score:.2f})\n"
            f"Why: {item.reason}\n"
            f"{fence}{language}\n{item.content.rstrip()}\n{fence}"
        )
    return "\n\n".join(blocks)


def get_context_in(
    retriever: RepoRetriever,
    path: str | None = None,
    symbol: str | None = None,
    line: int | None = None,
    query: str | None = None,
    token_budget: int | None = None,
) -> str:
    """Answer a get_context call with the given retriever, as text for the model.

    Kept separate from the tool for the same reason as ``find_symbol_in``.
    """
    # The model often sends "" for an argument it does not want to set.
    # `x or None` turns those empty strings (and line=0) into "not given".
    path, symbol, query = path or None, symbol or None, query or None
    line = line or None
    budget = token_budget or DEFAULT_TOKEN_BUDGET
    if path is None and (symbol is not None or line is not None):
        return "`symbol` and `line` narrow down `path`; give `path` too."
    try:
        target = Target(path=path, symbol=symbol, line=line) if path else None
        request = ContextRequest(target=target, query=query, token_budget=budget)
        response = retriever.retrieve_sync(request)
    # ValidationError covers a request with neither path nor query and a bad
    # budget; ValueError covers a path outside the project or not found.
    except ValidationError as error:
        problems = "; ".join(e["msg"] for e in error.errors())
        return f"Invalid get_context call: {problems}."
    except ValueError as error:
        return f"Cannot get context: {error}. Paths are relative to the repo root."
    return format_response(response, budget)


@server.tool()
def get_context(
    path: str | None = None,
    symbol: str | None = None,
    line: int | None = None,
    query: str | None = None,
    token_budget: int | None = None,
) -> str:
    """Get the code relevant to a file, symbol or task, within a token budget.

    Use this at the start of a task instead of reading whole files: it returns
    the target's exact lines, then the project files it imports and that
    import it, then code that mentions the words of `query`, most relevant
    first, each with the reason it was chosen. Give `path` (relative to the
    repo root), optionally narrowed by `symbol` (`run` or `Worker.run`) or
    `line`; or give only `query` (the task in your words) when you do not
    know the files yet; or both. `token_budget` caps the answer (default
    8000). Lines are 1-based and inclusive.
    """
    return get_context_in(default_retriever(), path, symbol, line, query, token_budget)


def main() -> None:
    server.run()  # stdio transport, which OpenCode's "local" MCP type uses


if __name__ == "__main__":
    main()
