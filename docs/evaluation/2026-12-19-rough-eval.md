# Rough evaluation of the context engine, 2026-12-19

Step 3a of the context engine plan (D6): does an agent do better on this
repository with the `context-engine` MCP tools than with OpenCode's own
`read`, `grep` and `glob` alone?

## Setup

- Script: [`packages/context-engine/eval/rough_eval.py`](../../packages/context-engine/eval/rough_eval.py)
- OpenCode 1.19.6, `opencode run --format json`, built-in read-only agent
  `plan`, model `opencode/deepseek-v4.1-flash-free`.
- Five code-navigation tasks on this repository at commit time. Expected
  answers are computed from the code (for example, the line range of
  `PythonIndexer.symbol_at` comes from the indexer itself).
- Each task runs twice: once with every `context-engine_*` tool turned off
  through `OPENCODE_CONFIG_CONTENT`, once with the tools on. The prompts never
  mention the tools.
- Tokens are the sum of `tokens.total` over the run's steps (input, output
  and cached input). "Solved" means the answer contains every expected
  string.
- One run per task and setting: the numbers show a direction, not a
  measured effect.

## Results

| Task | Engine | Tokens | Tool calls | Engine calls | Solved |
| --- | --- | ---: | ---: | ---: | --- |
| callers | without | 61038 | 4 | 0 | yes |
| callers | with | 46917 | 3 | 0 | yes |
| definition | without | 43088 | 3 | 0 | yes |
| definition | with | 29503 | 1 | 1 | yes |
| importers | without | 28596 | 2 | 0 | yes |
| importers | with | 29624 | 1 | 1 | yes |
| test | without | 90991 | 3 | 0 | yes |
| test | with | 47966 | 3 | 0 | yes |
| constant | without | 49456 | 2 | 0 | yes |
| constant | with | 49592 | 4 | 0 | yes |

## What it shows

1. Both settings solved all five tasks. On a repository this small, grep and
   read are enough to find the answer; the engine can only win on cost.
2. The model used the engine in 2 of the 5 runs where it was available, and
   never chose `get_context`. In the three runs without an engine call, the
   token differences (up to 2x) come from the model taking a different path,
   not from the engine: they are the noise level of a single run.
3. Where it was used, the engine saved calls: `find_symbol` answered the
   definition task in one call instead of three, with 32% fewer tokens;
   `importers_of` needed one call instead of two, at the same token cost.
4. About 28k tokens per run are fixed (system prompt and tool schemas), so
   savings only show above that floor.

## Next steps

- Tell the agents when to call the engine: `.opencode/agents/planner.md` and
  `coder.md` mention only `find_symbol`; they should call `get_context` at the
  start of a task. Without that, the tools are mostly ignored.
- Repeat with 3 runs per task and setting, and with tasks that need context
  from several files (a change that touches a function and its callers), on
  a larger repository than this one.
- Fold the task list into the team's evaluation script (D10).
