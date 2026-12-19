# Context Engine

Deep context engine and code intelligence. Given a file or a function, it
returns only the code that is relevant to it, within a token budget, so agents
do not work blind.

Owner: Alexandru Achille Flueraru

## Components

MVP scope (see D6 in [docs/decisions.md](../../docs/decisions.md)):

- `indexer.py`: Tree-sitter indexer for Python (functions, classes and
  methods), kept in memory and re-parsed when a file's mtime changes
- `imports.py`: import graph between the project's own files
- `textsearch.py`: lexical search with ripgrep (or a pure-Python fallback),
  used internally as a source of candidates
- `repo_retriever.py`: `RepoRetriever`, the real `ContextRetriever`; fixed
  scores and greedy selection under a token budget (`selection.py`), with a
  reason for every item
- `server.py`: a thin MCP server (`find_symbol`, `importers_of`,
  `get_context`), so the harness can call the engine as a tool
  ([ADR-0003](../../docs/adr/0003-existing-harness-and-mcp-tools.md),
  Proposed)
- `cli.py`: the `context-engine explain` demo

After the MVP: SQLite storage, LSP integration, a call graph, better ranking
for query-only requests.

## How RepoRetriever ranks

| Source | Score | What is returned |
| --- | --- | --- |
| The target | 1.0 | The symbol's exact lines; for `line`, the enclosing symbol or 15 lines on each side; otherwise the whole file |
| Files the target imports | 0.6 | For a symbol target, the top-level definitions its code mentions; otherwise the whole file |
| Files that import the target | 0.5 | For a symbol target, the functions that use its name (files that never use it are left out); otherwise the whole file |
| Lines that mention the query's words | 0.1 to 0.4 | The enclosing symbol (if under 80 lines) or a few lines around the match; more of the query's words give a higher score |

Candidates are kept in that order while they fit the budget; a candidate that
does not fit is skipped, not a reason to stop. A range already covered by an
earlier item is not repeated.

Known limit: query-only requests use plain word matching, without stemming or
weighting by how common a word is, so their ranking is noisy. Requests with a
target are the strong case.

## MCP server

`context_engine.server` is a stdio MCP server named `context-engine`.
`opencode.jsonc` at the repo root starts it, so OpenCode agents see its tools
as `context-engine_<tool>`.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `find_symbol` | `name`: plain (`run`) or qualified (`Worker.run`) | Every Python class, function or method with that name, as `path:start-end kind name` (at most 50) |
| `importers_of` | `path`: relative to the repo root (`pkg/models.py`), or a unique ending (`models.py`) | The project's Python files that import that file, sorted; if the ending matches several files, the candidates instead |
| `get_context` | `path`, `symbol`, `line`, `query`, `token_budget`, all optional; a `path` or a `query` is needed | The `RepoRetriever` answer: per item its location, kind, score, reason and code, most relevant first |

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

## Demo: `context-engine explain`

Shows what the engine picks for a target or a query, why, what the budget
left out, and how that compares with the whole repository. From the repo
root:

```bash
uv run --project packages/context-engine context-engine explain \
    packages/context-engine/src/context_engine/indexer.py::PythonIndexer.find_everywhere \
    --budget 3000
```

The target is `path`, `path::symbol` or `path:line`, relative to `--root`
(default: the current directory). `--query "..."` adds or replaces it with a
task description; `--show-code` also prints the chosen code.

## Using the contract

Callers depend only on the `ContextRetriever` protocol. `RepoRetriever`
implements it over a repository on disk; `MockRetriever` implements it with
canned data, for tests.

```python
from pathlib import Path

from context_engine import ContextRequest, ContextRetriever, RepoRetriever, Target

retriever: ContextRetriever = RepoRetriever(Path("."))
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
