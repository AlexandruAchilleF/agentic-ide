// Modul „OpenCode live”: aceeași pagină, dar datele vin de la OpenCode-ul real.
// Pagina vorbește doar cu server.js (adresele /oc/...), care trimite mai departe
// la `opencode serve`. Modul cu date de test (app.js + mockData.js) rămâne neschimbat.
//
// Pe scurt, ce se întâmplă la „Trimite”:
//   1. POST /session                  -> OpenCode face o conversație nouă (sesiune);
//   2. GET  /event                    -> ascultăm tot ce face agentul, pe măsură ce face;
//   3. POST /session/{id}/prompt_async -> trimitem cererea, la agentul Planner;
//   4. fiecare eveniment „message.part.updated” devine un rând în pagină;
//   5. „session.idle” pe sesiunea noastră înseamnă că agentul a terminat.

const LIVE = {
  agent: "planner", // agentul de pornire, din .opencode/agents/planner.md
  model: { providerID: "opencode", modelID: "deepseek-v4.1-flash-free" },
  prompt:
    "Testele din packages/sandbox/examples/buggy_cart pica. Ruleaza-le cu run_tests, gaseste cauza si repara codul.",
};

let live = null; // starea rulării curente

// ---------- Vorbitul cu OpenCode ----------

async function oc(pathname, options = {}) {
  const response = await fetch("/oc" + pathname, {
    method: options.method || "GET",
    headers: options.body ? { "content-type": "application/json" } : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const text = await response.text();
  if (!response.ok) {
    let message = text;
    try {
      message = JSON.parse(text).error || text;
    } catch (_) {
      /* răspunsul nu e JSON, îl afișăm așa cum e */
    }
    throw new Error(message || `Eroare ${response.status}`);
  }
  return text ? JSON.parse(text) : null;
}

// Deschide fluxul de evenimente și așteaptă primul mesaj (server.connected).
function openEvents() {
  return new Promise((resolve, reject) => {
    const source = new EventSource("/oc/event");
    const timer = setTimeout(() => {
      source.close();
      reject(new Error("OpenCode nu răspunde. Ai pornit „opencode serve --port 4096” în folderul agentic-ide?"));
    }, 8000);
    source.onmessage = (message) => {
      clearTimeout(timer);
      source.onmessage = (m) => {
        try {
          onLiveEvent(JSON.parse(m.data));
        } catch (err) {
          console.error("Eveniment pe care nu l-am înțeles:", err, m.data);
        }
      };
      resolve(source);
    };
  });
}

// ---------- Cum arată pașii ----------

function shortPath(p) {
  const text = String(p || "");
  const marker = "agentic-ide/";
  const i = text.indexOf(marker);
  return i >= 0 ? text.slice(i + marker.length) : text;
}

function clip(text, max = 240) {
  const t = String(text ?? "").trim();
  return t.length > max ? t.slice(0, max) + "…" : t;
}

function agentName(sessionID) {
  return sessionID === live.root ? "Planner" : "Coder";
}

// sandbox_run_tests -> { server: "sandbox", name: "run_tests" }
function splitTool(tool) {
  if (tool.startsWith("sandbox_")) return { server: "sandbox", name: tool.slice("sandbox_".length) };
  if (tool.startsWith("context-engine_")) return { server: "context-engine", name: tool.slice("context-engine_".length) };
  return { server: null, name: tool };
}

function describeInput(input = {}) {
  if (input.filePath) return shortPath(input.filePath);
  if (input.path) return shortPath(input.path);
  if (input.pattern) return input.pattern;
  if (input.name) return input.name;
  if (input.command) return input.command;
  if (input.description) return input.description;
  return "";
}

// Testele au picat? Căutăm „N failed” sau „N error(s)” cu N > 0 în rezultat.
function testsFailed(output) {
  return /\b[1-9]\d*\s+(failed|errors?)\b/i.test(String(output || ""));
}

function toolStep(part) {
  const { server, name } = splitTool(part.tool);
  const state = part.state || {};
  const target = describeInput(state.input);

  const step = {
    kind: server ? "tool" : "agent",
    server,
    tag: server ? null : `${agentName(part.sessionID)} · ${name}`,
    title: server ? `${name}(${target})` : target || name,
    detail: "",
  };

  if (part.tool === "task") {
    step.kind = "agent";
    step.tag = "Planner → Coder";
    step.title = state.input?.description || "Îi dă planul Coder-ului";
  }

  if (state.status === "pending" || state.status === "running") {
    step.status = "running";
    step.detail = "rulează…";
  } else if (state.status === "completed") {
    step.detail = clip(state.output);
    if (part.tool === "edit" || part.tool === "write") step.kind = "edit";
    if (server === "sandbox" && name.includes("test")) step.status = testsFailed(state.output) ? "fail" : "ok";
  } else if (state.status === "error") {
    step.status = "fail";
    step.detail = clip(state.error);
  }
  return step;
}

// Un rând în pagină pentru fiecare bucată (part) din răspunsul agentului.
// Același part vine de mai multe ori (pending -> running -> completed), așa că îl actualizăm pe loc.
function upsertStep(key, step) {
  const existing = live.steps.get(key);
  if (existing) fillStep(existing, step, false);
  else live.steps.set(key, addStep(step, false));
}

// ---------- Ce facem cu fiecare eveniment ----------

function handlePart(part) {
  if (part.type === "text") {
    if (part.synthetic || !part.text || part.text.trim() === live.prompt) return; // cererea noastră nu o mai afișăm o dată
    upsertStep(part.id, {
      kind: "agent",
      tag: agentName(part.sessionID),
      title: part.sessionID === live.root ? "Răspunsul Planner-ului" : "Răspunsul Coder-ului",
      detail: clip(part.text, 700),
    });
    return;
  }

  if (part.type !== "tool") return; // restul (step-start, reasoning, ...) nu le afișăm

  upsertStep(part.id, toolStep(part));

  const state = part.state || {};
  if (state.status !== "completed" || live.done.has(part.id)) return;
  live.done.add(part.id);

  if (part.tool === "edit" || part.tool === "write") showLiveChange(part);
  if (part.tool.startsWith("context-engine_")) showLiveContext(part);
}

// O modificare de cod făcută de agent -> card în coloana din mijloc.
function showLiveChange(part) {
  const input = part.state.input || {};
  const lines = [];
  const take = (text, type) =>
    String(text ?? "")
      .split("\n")
      .slice(0, 40)
      .forEach((line) => lines.push({ type, oldNo: null, newNo: null, text: line }));

  if (part.tool === "edit") {
    take(input.oldString, "del");
    take(input.newString, "add");
  } else {
    take(input.content, "add");
  }

  live.changeCount += 1;
  addChangeCard(
    {
      id: live.changeCount,
      author: agentName(part.sessionID),
      title: `Modificare în ${shortPath(input.filePath).split("/").pop()}`,
      path: shortPath(input.filePath),
      lines,
    },
    true
  );
}

// Ce a găsit unealta lui Alex -> card în coloana din dreapta.
function showLiveContext(part) {
  if (!live.contextShown) {
    els.context.innerHTML = "";
    live.contextShown = true;
  }
  const { name } = splitTool(part.tool);
  const card = document.createElement("div");
  card.className = "ctx-item";
  card.innerHTML = `
    <div class="ctx-head">
      <span class="ctx-path">${escapeHtml(name)}(${escapeHtml(describeInput(part.state.input))})</span>
      <span class="ctx-score">${escapeHtml(agentName(part.sessionID))}</span>
    </div>
    <div class="ctx-reason">Rezultat de la context-engine</div>
    <pre class="ctx-code">${escapeHtml(clip(part.state.output, 1200))}</pre>
  `;
  els.context.appendChild(card);
  els.budget.textContent = "date reale";
}

// Agentul cere voie pentru ceva -> rând cu butoanele Permite / Refuză.
function showPermission(permission) {
  const li = addStep(
    {
      kind: "agent",
      status: "running",
      tag: `${agentName(permission.sessionID)} cere voie`,
      title: permission.title || permission.type,
      detail: "Alege mai jos.",
    },
    false
  );
  const buttons = document.createElement("div");
  buttons.className = "perm-actions";
  buttons.innerHTML = `
    <button class="btn secondary" data-r="reject">✕ Refuză</button>
    <button class="btn primary" data-r="once">✓ Permite</button>
  `;
  buttons.addEventListener("click", async (event) => {
    const response = event.target.dataset.r;
    if (!response) return;
    buttons.remove();
    try {
      await oc(`/session/${permission.sessionID}/permissions/${permission.id}`, {
        method: "POST",
        body: { response },
      });
      li.querySelector(".detail").textContent = response === "once" ? "Ai permis." : "Ai refuzat.";
    } catch (err) {
      li.querySelector(".detail").textContent = "Nu am putut trimite răspunsul: " + err.message;
    }
  });
  li.appendChild(buttons);
}

function onLiveEvent(event) {
  if (!live) return;
  const p = event.properties || {};

  switch (event.type) {
    case "session.created":
    case "session.updated":
      // Când Planner-ul pornește Coder-ul, OpenCode face o sesiune-copil. O urmărim și pe ea.
      if (p.info?.parentID && live.sessions.has(p.info.parentID)) live.sessions.add(p.info.id);
      break;

    case "message.part.updated":
      if (p.part && live.sessions.has(p.part.sessionID)) handlePart(p.part);
      break;

    case "permission.updated":
      if (live.sessions.has(p.sessionID)) showPermission(p);
      break;

    case "session.status":
      if (p.sessionID === live.root && p.status?.type === "retry") setStatus("running", "Reîncerc…");
      break;

    case "session.error":
      if (!p.sessionID || live.sessions.has(p.sessionID)) {
        const err = p.error || {};
        failLive(err.data?.message || err.name || "Eroare necunoscută la OpenCode");
      }
      break;

    case "session.idle":
      if (p.sessionID === live.root) finishLive();
      break;
  }
}

// ---------- Pornire și oprire ----------

async function runLive() {
  const text = els.prompt.value.trim();
  if (!text) return;

  stopEvents();
  resetPanels();
  els.qaBtn.disabled = true;
  setBusy(true);
  setStatus("running", "Mă conectez…");

  live = {
    root: null,
    sessions: new Set(),
    steps: new Map(),
    done: new Set(),
    changeCount: 0,
    contextShown: false,
    prompt: text,
    source: null,
    finished: false,
  };
  addStep({ kind: "agent", title: "Cererea ta", detail: text });

  try {
    live.source = await openEvents(); // întâi ascultăm, ca să nu pierdem primele evenimente
    const session = await oc("/session", { method: "POST", body: { title: text.slice(0, 60) } });
    live.root = session.id;
    live.sessions.add(session.id);

    await oc(`/session/${session.id}/prompt_async`, {
      method: "POST",
      body: { agent: LIVE.agent, model: LIVE.model, parts: [{ type: "text", text }] },
    });
    setStatus("running", "Lucrează…");
  } catch (err) {
    failLive(err.message);
  }
}

function stopEvents() {
  if (live?.source) live.source.close();
}

function finishLive() {
  if (!live || live.finished) return;
  live.finished = true;
  stopEvents();
  phase = "live-done";
  els.sendBtn.textContent = "Rulează din nou";
  setBusy(false);
  setStatus("done", "Gata");
}

function failLive(message) {
  if (live) live.finished = true;
  stopEvents();
  addStep({ kind: "agent", status: "fail", title: "Eroare", detail: message });
  setBusy(false);
  setStatus("warn", "Eroare");
}

// ---------- Comutatorul „OpenCode live” ----------

function applyMode() {
  const on = isLiveMode();
  els.notice.textContent = on
    ? `OpenCode live · agent: ${LIVE.agent} · model: ${LIVE.model.modelID}`
    : "Date de test · interfața nu e încă legată la OpenCode";
  els.notice.classList.toggle("live", on);
  els.project.textContent = on ? "agentic-ide" : MOCK.project;
  els.agent.textContent = on ? LIVE.agent : MOCK.agent;
  els.qaBtn.title = on ? "Agentul QA nu e încă gata (partea lui David)" : "";
  if (on && els.prompt.value.trim() === MOCK.prompt) els.prompt.value = LIVE.prompt;
  if (!on && els.prompt.value.trim() === LIVE.prompt) els.prompt.value = MOCK.prompt;
}

if (location.protocol === "file:") {
  // Deschisă direct din Finder, pagina nu poate vorbi cu OpenCode. Doar date de test.
  els.liveToggle.disabled = true;
  els.liveToggle.parentElement.title = "Pornește pagina cu „node server.js” și deschide http://localhost:3000";
} else {
  els.liveToggle.checked = true;
}
els.liveToggle.addEventListener("change", applyMode);
applyMode();
