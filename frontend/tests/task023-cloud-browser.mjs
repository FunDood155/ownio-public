/* global URL, console, window, document, Event */
import assert from "node:assert/strict";
import { chromium } from "@playwright/test";
import { createServer } from "node:http";
import { readFileSync, existsSync, statSync } from "node:fs";
import { resolve, extname } from "node:path";
import process from "node:process";

const base = resolve("dist-cloud"),
  publicBase = resolve("dist-public");
function server(root, entry) {
  return createServer((req, res) => {
    const pathname = new URL(req.url, "http://127.0.0.1").pathname;
    if (pathname.startsWith("/account/") || pathname.startsWith("/public/")) {
      res.writeHead(503, { "Content-Type": "application/json" });
      res.end("{}");
      return;
    }
    let p = resolve(root, "." + pathname);
    if (!p.startsWith(root + "/") || !existsSync(p) || !statSync(p).isFile())
      p = resolve(root, entry);
    const mime =
      {
        ".html": "text/html",
        ".js": "application/javascript",
        ".css": "text/css",
        ".svg": "image/svg+xml",
        ".woff2": "font/woff2",
      }[extname(p)] ?? "application/octet-stream";
    res.writeHead(200, { "Content-Type": mime });
    res.end(readFileSync(p));
  });
}
const cloud = server(base, "index.html"),
  pub = server(publicBase, "public-site.html");
await Promise.all([
  new Promise((r) => cloud.listen(0, "127.0.0.1", r)),
  new Promise((r) => pub.listen(0, "127.0.0.1", r)),
]);
const browser = await chromium.launch({
  executablePath: process.env.OWNIO_CHROMIUM,
  args: ["--no-sandbox"],
});
try {
  const context = await browser.newContext(),
    page = await context.newPage();
  const cloudUrl = "http://127.0.0.1:" + cloud.address().port,
    publicUrl = "http://127.0.0.1:" + pub.address().port;
  const identity = {
    id: "f0fd0df7-c6bb-4b71-9361-ff322e3264df",
    username: "fixture.dev",
    display_name: "Fixture Dev",
    role: "developer",
    status: "active",
    is_admin: false,
    is_contributor: false,
    permissions: [],
  };
  await page.route("**/*", async (r) => {
    assert(
      [cloudUrl, publicUrl].includes(new URL(r.request().url()).origin),
      "Unexpected external request",
    );
    if (r.request().url().endsWith("/browser/me"))
      return r.fulfill({ json: identity });
    return r.continue();
  });
  await page.goto(cloudUrl + "/");
  await page.getByText("Status unknown", { exact: true }).waitFor();
  // Isolate Boundary requests from the independent feed reconnect checks.
  await page.route("**/browser/events", () => {
    // Intentionally leave the synthetic event stream pending.
  });
  await page.goto(cloudUrl + "/console/");
  const workspace = page.locator(".session-content");
  await workspace.waitFor();
  await workspace.evaluate((el) => el.setAttribute("data-original", "true"));
  let checks = 0;
  let release;
  const delayed = new Promise((r) => (release = r));
  await page.route("**/browser/me", async (r) => {
    checks++;
    await delayed;
    await r.fulfill({ json: identity });
  });
  // Synthetic visible focus events on the actual built cloud application.
  await page.evaluate(() => window.dispatchEvent(new Event("blur")));
  assert.equal(await page.evaluate(() => document.visibilityState), "visible");
  assert.equal(await page.locator(".session-shield").count(), 0);
  assert.equal(checks, 0);
  await page.evaluate(() => {
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("focus"));
  });
  await page.getByText("Checking session…").waitFor();
  await page.evaluate(() => window.dispatchEvent(new Event("blur")));
  release();
  await page.locator("[data-original=true]").waitFor();
  assert.equal(await page.locator(".session-shield").count(), 0);
  assert.equal(checks, 1);
  await page.unroute("**/browser/me");
  console.log(
    "PASS cloud visible blur, deduplicated focus verification, uninterrupted same-identity DOM",
  );
  await page.goto(cloudUrl + "/admin/");
  await page.getByRole("heading", { name: "Access denied" }).waitFor();
  await page.goto(cloudUrl + "/console/notifications");
  await page.getByRole("heading", { name: "Access denied" }).waitFor();
  identity.role = "owner";
  identity.is_admin = true;
  await page.goto(cloudUrl + "/admin/");
  await page.getByRole("heading", { name: "Private management" }).waitFor();
  assert(
    (await page
      .getByRole("link", { name: "Open private Ownio" })
      .getAttribute("href")) === "https://fixture.tailnet.ts.net",
  );
  const requests = [];
  page.on("request", (r) => requests.push(r.url()));
  await page.goto(publicUrl + "/");
  await page.locator("h1").waitFor();
  assert(
    !requests.some(
      (u) => u.includes("/account/") || u.includes("/public/catalog"),
    ),
  );
  await page.goto(publicUrl + "/console/settings");
  await page.getByText("Page not available here.", { exact: false }).waitFor();
  assert(
    !requests.some(
      (u) => u.includes("/account/") || u.includes("/public/catalog"),
    ),
  );
  console.log(
    "PASS cloud unknown availability, developer private route rejection, owner private redirect, static public offline and private-route fallback",
  );
} finally {
  await browser.close();
  cloud.close();
  pub.close();
}
