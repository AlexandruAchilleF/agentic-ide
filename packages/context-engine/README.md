# Context Engine

Deep context engine and code intelligence. Given a file or a function, it
returns only the code that is relevant to it, within a token budget, so agents
do not work blind.

Owner: Alexandru Achille Flueraru

## Planned components

MVP scope (see D6 in [docs/decisions.md](../../docs/decisions.md)):

- Tree-sitter indexer for Python: functions, classes and methods, kept in
  memory
- Import graph between the project's own files
- Lexical search with ripgrep, used internally as a source of candidates
- `ContextRetriever`: greedy selection under a token budget, with a reason
  for every item
- A thin MCP server (`get_context`, `find_symbol`), so the harness can call
  the engine as a tool
  ([ADR-0003](../../docs/adr/0003-existing-harness-and-mcp-tools.md),
  Proposed)

After the MVP: SQLite storage, LSP integration, a call graph.

## MCP server

`context_engine.server` is a stdio MCP server named `context-engine`.
`opencode.jsonc` at the repo root starts it, so OpenCode agents see its tools
as `context-engine_<tool>`.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `find_symbol` | `name`: plain (`run`) or qualified (`Worker.run`) | Every Python class, function or method with that name, as `path:start-end kind name` (at most 50) |
| `importers_of` | `path`: relative to the repo root (`pkg/models.py`), or a unique ending (`models.py`) | The project's Python files that import that file, sorted; if the ending matches several files, the candidates instead |

A plain name also matches methods: `run` finds both `run` and `Worker.run`.
Lines are 1-based, inclusive and include decorators. `importers_of` follows
`import x`, `from x import y` and relative imports between project files only,
and rebuilds the import graph on every call, so it sees unsaved-to-git edits.
The server indexes its working directory, or `CONTEXT_ENGINE_ROOT` if set.

Check it from the repo root with OpenCode 1.19.6:

```bash
opencode mcp list   # context-engine should be "connected"
opencode run --agent coder "Where is the method find_everywhere defined?"
```

## Using the contract

Callers depend only on the `ContextRetriever` protocol. Until the
real retriever lands, `MockRetriever` implements it with canned data.

```python
from context_engine import ContextRequest, ContextRetriever, MockRetriever, Target

retriever: ContextRetriever = MockRetriever()
request = ContextRequest(
    target=Target(path="src/app/main.py", symbol="run"),
    query="why does run() crash on empty input?",
    token_budget=4000,
)
response = await retriever.retrieve(request)
for item in response.items:
    print(item.path, item.start_line, item.end_line, item.reason)
```

| Model | Fields |
| --- | --- |
| `Target` | `path` (relative to the repo root), `symbol`, `line` |
| `ContextRequest` | `target` (optional), `query` (optional), `token_budget` (default 8000); at least one of `target` and `query` is required |
| `ContextItem` | `path`, `start_line`, `end_line`, `kind`, `content`, `score` (0..1), `reason` |
| `ContextResponse` | `items` (most relevant first), `tokens_used`, `truncated` |

A caller that does not know the relevant files yet, such as the planner at
the start of a task, sends only a query:

```python
request = ContextRequest(query="add a login endpoint")
```

The mock answers a query-only request with a placeholder item whose path is
`<mock>`.

Rules every implementation follows:

- Line numbers are 1-based and inclusive.
- `tokens_used` never exceeds `token_budget`; `truncated` is true when
  relevant code was left out to fit.
- Models are immutable and reject unknown fields, so a misspelled field in a
  JSON payload raises `pydantic.ValidationError` instead of being ignored.
- Token counts are estimates (about four characters per token).
- Content is read from the working tree, so uncommitted edits are visible.

## Development

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
cd packages/context-engine
uv sync                    # create .venv and install pinned dependencies
uv run pre-commit install  # once per clone: run the checks on every commit
uv run pytest              # run the tests
uv run ruff check .        # lint
uv run ruff format .       # format
uv run mypy                # type check (strict)
```

CI runs the same checks on every pull request that touches this package.
