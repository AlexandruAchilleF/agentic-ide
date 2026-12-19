"""Rough evaluation: does an agent do better with the context engine's tools?

Step 3a of the plan. Runs a few code-navigation tasks on this repository
with ``opencode run``, once with the ``context-engine`` MCP tools disabled
and once with them enabled, and compares tokens, tool calls and whether the
answer contains the expected facts. One run per task and setting with a free
model is noisy: this is a first signal, not a benchmark. The full evaluation
script is part of the orchestrator (D10).

Run from the repository root (needs OpenCode 1.19.6 and network access)::

    uv run --project packages/context-engine python \\
        packages/context-engine/eval/rough_eval.py --out /tmp/eval
"""

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from context_engine.imports import ImportGraph
from context_engine.indexer import PythonIndexer

MODEL = "opencode/deepseek-v4.1-flash-free"
AGENT = "plan"  # OpenCode's built-in read-only agent
TIMEOUT_SECONDS = 300
PKG = "packages/context-engine/src/context_engine"

# OpenCode merges this JSON into the project's config. A glob in "tools"
# turns off every tool of the context-engine MCP server for that run.
WITHOUT_ENGINE = json.dumps({"tools": {"context-engine_*": False}})


@dataclass(frozen=True)
class Task:
    name: str
    prompt: str
    expected: tuple[str, ...]
    """Strings the answer must contain (case-insensitive) to count as solved."""


@dataclass(frozen=True)
class RunResult:
    tokens: int
    tool_calls: int
    engine_calls: int
    solved: bool
    answer: str


def build_tasks(root: Path) -> list[Task]:
    """The tasks, with expected answers computed from the code itself."""
    indexer = PythonIndexer(root)
    symbol_at = indexer.find(f"{PKG}/indexer.py", "PythonIndexer.symbol_at")
    if symbol_at is None:
        sys.exit("PythonIndexer.symbol_at not found; update the tasks.")
    importers = ImportGraph.build(indexer).importers_of(f"{PKG}/imports.py")
    return [
        Task(
            "callers",
            "Which functions in packages/context-engine call estimate_tokens? "
            "Name each function and its file.",
            ("select_within_budget", "_row", "_print_savings"),
        ),
        Task(
            "definition",
            "In which file and on which lines (start-end) is the method "
            "PythonIndexer.symbol_at defined?",
            ("indexer.py", str(symbol_at.start_line), str(symbol_at.end_line)),
        ),
        Task(
            "importers",
            f"Which project files import {PKG}/imports.py? List their paths.",
            tuple(Path(p).name for p in importers),
        ),
        Task(
            "test",
            "Which test checks that RepoRetriever refuses target paths outside "
            "the project? Give the test function's name.",
            ("test_paths_outside_the_project_or_missing_are_refused",),
        ),
        Task(
            "constant",
            "What score does RepoRetriever give to files that import the "
            "target, and what is the name of the constant that holds it?",
            ("IMPORTER_SCORE", "0.5"),
        ),
    ]


def run(task: Task, with_engine: bool, root: Path, out: Path) -> RunResult:
    env = dict(os.environ)
    if not with_engine:
        env["OPENCODE_CONFIG_CONTENT"] = WITHOUT_ENGINE
    command = [
        "opencode", "run", "--agent", AGENT, "--model", MODEL,
        "--format", "json", task.prompt,
    ]  # fmt: skip
    try:
        result = subprocess.run(
            command,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        stdout = result.stdout
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout.decode() if isinstance(error.stdout, bytes) else ""

    label = "with" if with_engine else "without"
    (out / f"{task.name}-{label}.jsonl").write_text(stdout)
    return summarise(stdout, task)


def summarise(stdout: str, task: Task) -> RunResult:
    """Add up the tokens and tool calls in one run's JSON event stream."""
    tokens = tool_calls = engine_calls = 0
    texts: list[str] = []
    for line in stdout.splitlines():
        try:
            part = json.loads(line).get("part", {})
        except json.JSONDecodeError:
            continue
        if part.get("type") == "step-finish":
            # "total" counts input, output and cached input: everything the
            # model had to read or write in that step.
            tokens += int(part.get("tokens", {}).get("total", 0))
        elif part.get("type") == "tool":
            tool_calls += 1
            engine_calls += str(part.get("tool", "")).startswith("context-engine_")
        elif part.get("type") == "text":
            texts.append(str(part.get("text", "")))
    answer = "\n".join(texts)
    solved = bool(answer) and all(e.lower() in answer.lower() for e in task.expected)
    return RunResult(tokens, tool_calls, engine_calls, solved, answer)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True, help="raw event logs")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    print("| Task | Engine | Tokens | Tool calls | Engine calls | Solved |")
    print("| --- | --- | ---: | ---: | ---: | --- |")
    for task in build_tasks(args.root):
        for with_engine in (False, True):
            r = run(task, with_engine, args.root, args.out)
            print(
                f"| {task.name} | {'with' if with_engine else 'without'} "
                f"| {r.tokens} | {r.tool_calls} | {r.engine_calls} "
                f"| {'yes' if r.solved else 'no'} |",
                flush=True,
            )


if __name__ == "__main__":
    main()
