// Serverul mic al interfeței. Pornește-l din folderul packages/ui cu:
//
//   node server.js
//
// și deschide http://localhost:3000 în browser.
//
// Face două lucruri:
//   1. trimite browserului fișierele din folderul ăsta (index.html, app.js, ...);
//   2. tot ce începe cu /oc/ trimite mai departe la serverul OpenCode
//      (pornit separat cu `opencode serve --port 4096` din rădăcina repo-ului).
// Așa pagina vorbește cu o singură adresă și browserul nu blochează cererile (CORS).
// Nu are nevoie de npm install: folosește doar ce vine cu Node.

const http = require("http");
const fs = require("fs");
const path = require("path");

const PORT = Number(process.env.UI_PORT || 3000);
const OPENCODE = new URL(process.env.OPENCODE_URL || "http://127.0.0.1:4096");
const ROOT = __dirname;

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
};

// /oc/session/123 -> http://127.0.0.1:4096/session/123
function proxyToOpenCode(req, res) {
  const headers = { ...req.headers, host: OPENCODE.host };
  delete headers.origin; // pentru OpenCode cererea vine de la server, nu din browser
  delete headers.referer;

  const upstream = http.request(
    {
      hostname: OPENCODE.hostname,
      port: OPENCODE.port,
      path: req.url.slice("/oc".length) || "/",
      method: req.method,
      headers,
    },
    (answer) => {
      res.writeHead(answer.statusCode || 502, answer.headers);
      answer.pipe(res); // merge și pentru /event, care trimite evenimente încontinuu
    }
  );

  upstream.on("error", (err) => {
    if (res.headersSent) return res.end();
    res.writeHead(502, { "content-type": "application/json; charset=utf-8" });
    res.end(
      JSON.stringify({
        error: `Nu pot vorbi cu OpenCode la ${OPENCODE.href}. Ai pornit "opencode serve --port 4096" în folderul agentic-ide?`,
        detail: err.message,
      })
    );
  });

  res.on("close", () => upstream.destroy()); // pagina s-a închis: oprim și cererea către OpenCode
  req.pipe(upstream);
}

function serveFile(req, res) {
  let urlPath = decodeURIComponent(new URL(req.url, "http://localhost").pathname);
  if (urlPath === "/") urlPath = "/index.html";

  const file = path.join(ROOT, path.normalize(urlPath));
  if (!file.startsWith(ROOT)) {
    res.writeHead(403);
    return res.end();
  }

  fs.readFile(file, (err, data) => {
    if (err) {
      res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
      return res.end(`Nu există: ${urlPath}`);
    }
    res.writeHead(200, {
      "content-type": TYPES[path.extname(file)] || "application/octet-stream",
      "cache-control": "no-store",
    });
    res.end(data);
  });
}

http
  .createServer((req, res) => {
    if (req.url.startsWith("/oc/")) proxyToOpenCode(req, res);
    else serveFile(req, res);
  })
  .listen(PORT, "127.0.0.1", () => {
    console.log(`Interfața: http://localhost:${PORT}`);
    console.log(`OpenCode:  ${OPENCODE.href} (prin /oc/)`);
  });
