# OrchestronAI — Agentic IDE

<p align="center">
  <strong>An intelligent, multi-agent integrated development environment built for the future of software engineering.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Status-In%20Development-blueviolet?style=for-the-badge" alt="Status: In Development" />
  <img src="https://img.shields.io/badge/Team-OrchestronAI-orange?style=for-the-badge" alt="Team: OrchestronAI" />
  <img src="https://img.shields.io/badge/Architecture-Multi--Agent-brightgreen?style=for-the-badge" alt="Architecture" />
</p>

---

## Overview

**OrchestronAI Agentic IDE** is a set of AI agents that plan, write and test code in your repository. We do not write our own agent loop: we build on [OpenCode](https://opencode.ai), an open-source coding agent, and give it two tools of our own:

* a **context engine** that finds the code relevant to a task, within a token budget, and says why it chose each piece;
* a **sandbox** that runs commands and tests in a container, so the agents never use your shell.

It is a student project, in development. What works today is in [Status](#status).

---

## The Team — OrchestronAI

Developed with passion by **OrchestronAI**:

* **Alexandru Achille Flueraru**
* **David Gaina**
* **Otniel Balan**
* **Radu Chelu**

---

## Vision & Core Pillars

* **Multi-Agent Workflow**: a Planner that writes the plan and a Coder that implements it. A QA agent, started by the developer, is planned.
* **Deep Context Engine**: Structural indexing (Tree-sitter) and an import graph that select only the relevant code under a token budget.
* **Sandboxed Execution**: commands and tests run in a container without network access; the agents' own shell is denied.
* **Developer in Control**: a thin web UI with the agents' timeline and the diffs of their changes. In progress.

---

## Architecture

Our modules are MCP tools that OpenCode calls. The reasoning is in [ADR-0003](docs/adr/0003-existing-harness-and-mcp-tools.md).

```
Developer
   |
   v
OpenCode (terminal, or our UI through its server)
   |  agents: Planner, Coder (QA planned)
   |
   |  MCP
   +---------------------------+
   v                           v
context-engine (MCP)        sandbox (MCP)
get_context, find_symbol,   run_tests, run_command
importers_of                in Docker or Podman
```

| Package | Owner | Role |
| --- | --- | --- |
| [`context-engine`](packages/context-engine/) | Alexandru | Relevant code under a token budget |
| [`orchestrator`](packages/orchestrator/) | David | Integration: agents, OpenCode config, evaluation |
| [`sandbox`](packages/sandbox/) | Radu | Tests and commands in a container |
| [`ui`](packages/ui/) | Otniel | Thin web UI over the OpenCode server |

All decisions and their status are listed in [docs/decisions.md](docs/decisions.md).

---

## Getting Started

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), OpenCode 1.19.6 (`npm i -g opencode-ai@1.19.6`) and Docker or Podman. Run everything from the repo root.

**See what the context engine chooses.** This needs only uv, no model and no container:

```bash
uv run --project packages/context-engine context-engine explain \
    packages/context-engine/src/context_engine/indexer.py::PythonIndexer.find_everywhere \
    --budget 3000
```

It lists the method itself, then the code that uses it, each with a score and a reason.

**Run the agents.** Build the sandbox image once, check that both MCP servers are connected, then start OpenCode:

```bash
docker build -t agentic-ide-sandbox:latest packages/sandbox/docker
opencode mcp list
opencode
```

The Planner is the default agent. OpenCode's free models may keep prompts, so use them only on public code.

---

## Status

Target: a working MVP by 2026-12-31.

- [x] Context engine contract (Pydantic models, `ContextRetriever` protocol, mock)
- [x] Walking skeleton: one MCP tool connected to OpenCode end to end
- [x] Context engine: Python indexer, import graph, budgeted selection, MCP server
- [x] Sandbox MCP server with container isolation
- [x] Planner and Coder agents
- [ ] QA agent
- [ ] Web UI connected to OpenCode
- [ ] Full evaluation: agents with and without our tools

A [first rough evaluation](docs/evaluation/2026-12-19-rough-eval.md) of the context engine used five small tasks, with one run per setting. The agent solved all five both with and without the engine, so it does not show a clear advantage yet.

Known limits: the context engine indexes only Python, and requests without a target file use plain word matching.

---

## License

No license has been chosen yet.
