/* global process, URL, setInterval, clearInterval */
import http from "node:http";
import { readFile, stat } from "node:fs/promises";
import { resolve, extname, sep } from "node:path";
// Isolated test-only loopback server. No external endpoints or real operations.
const root = resolve(process.env.OWNIO_UI_DIST ?? "dist");
const fixtures = new Map();
const clients = new Map();
const frame = (event, value) =>
  "event: " + event + "\ndata: " + JSON.stringify(value) + "\n\n";
const types = {
  ".html": "text/html",
  ".js": "application/javascript",
  ".css": "text/css",
  ".svg": "image/svg+xml",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".png": "image/png",
  ".json": "application/json",
};
const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, "http://127.0.0.1");
    const id = (req.headers.cookie ?? "").match(
      /(?:^|; )ownio_fixture=([a-z0-9-]+)/,
    )?.[1];
    if (url.pathname === "/__fixture" && req.method === "POST" && id) {
      let raw = "";
      for await (const c of req) {
        raw += c;
        if (raw.length > 1e6) throw Error("Fixture too large");
      }
      const { snapshot, unavailable, reset } = JSON.parse(raw);
      fixtures.set(id, { snapshot, unavailable });
      for (const stream of clients.get(id) ?? []) {
        if (reset || unavailable) {
          stream.write(frame("reset", {}));
          stream.end();
        } else stream.write(frame("update", snapshot));
      }
      res.writeHead(200, { "content-type": "application/json" });
      res.end("{}");
      return;
    }
    if (url.pathname === "/account/browser/events" && req.method === "POST") {
      const f = fixtures.get(id);
      if (!f || f.unavailable) {
        res.writeHead(503);
        res.end();
        return;
      }
      res.writeHead(200, {
        "content-type": "text/event-stream",
        "cache-control": "no-store",
        "x-accel-buffering": "no",
      });
      res.write(frame("snapshot", f.snapshot));
      const list = clients.get(id) ?? new Set();
      list.add(res);
      clients.set(id, list);
      const timer = setInterval(() => res.write(": keepalive\n\n"), 1000);
      res.on("close", () => {
        clearInterval(timer);
        list.delete(res);
      });
      return;
    }
    if (
      req.method !== "GET" ||
      url.pathname.startsWith("/account/") ||
      url.pathname.startsWith("/public/")
    ) {
      res.writeHead(404);
      res.end();
      return;
    }
    let path = resolve(root, "." + decodeURIComponent(url.pathname));
    if (path !== root && !path.startsWith(root + sep)) {
      res.writeHead(403);
      res.end();
      return;
    }
    try {
      if (!(await stat(path)).isFile()) path = resolve(root, "index.html");
    } catch {
      path = resolve(root, "index.html");
    }
    res.writeHead(200, {
      "content-type": types[extname(path)] ?? "application/octet-stream",
    });
    res.end(await readFile(path));
  } catch {
    if (!res.headersSent) res.writeHead(500);
    res.end();
  }
});
server.listen(Number(process.env.OWNIO_UI_PORT ?? 8018), "127.0.0.1");
