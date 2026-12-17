# UI

IDE interface: a thin web UI over the OpenCode server API, as proposed in
[ADR-0003](../../docs/adr/0003-existing-harness-and-mcp-tools.md). It
contains no agent logic.

Screens: a prompt box, the timeline of agent events, the diff of the
changes, the QA button from
[ADR-0002](../../docs/adr/0002-agent-workflow-and-qa.md), and a panel that
shows what the context engine returned.

Owner: Otniel Balan

Status: live mode connected to OpenCode (prompt, agent steps, MCP tool calls,
code changes, context engine results). Still on sample data only: the QA
summary and accepting or rejecting changes one by one.

## Running

Live mode, against the real agents (needs Node, OpenCode 1.19.6 and Docker,
like the walking skeleton in `packages/orchestrator`):

```bash
# terminal 1, from the repo root
opencode serve --port 4096

# terminal 2
cd packages/ui
node server.js        # then open http://localhost:3000
```

`server.js` serves the page and forwards every `/oc/...` request to the
OpenCode server, so the browser talks to a single origin. It has no
dependencies.

Sample data only: open `index.html` directly in a browser. The "OpenCode live"
switch is then disabled.

## Files

- `index.html`, `style.css`: the page.
- `app.js`: the page logic and the sample-data mode (`mockData.js`).
- `live.js`: the live mode (session, prompt, server-sent events from `/event`).
- `server.js`: static files plus the `/oc` proxy to `opencode serve`.
