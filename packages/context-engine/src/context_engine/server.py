"""MCP server that exposes the context engine to OpenCode (ADR-0003).

OpenCode starts this module as a separate process (``opencode.jsonc``,
server name ``context-engine``) and talks to it over stdin/stdout. Each
function decorated with ``@server.tool()`` becomes a tool the model can call;
its docstring and type hints become the description and argument schema the
model sees, so they are written for the model, not only for us.

For now there is one tool, ``find_symbol``, built on ``PythonIndexer``. It
replaces the orchestrator's walking-skeleton stub under the same server name.
"""

import os
from functools import cache
from pathlib import Path

from mcp.server import MCPServer

from context_engine.indexer import PythonIndexer, Symbol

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


def main() -> None:
    server.run()  # stdio transport, which OpenCode's "local" MCP type uses


if __name__ == "__main__":
    main()
