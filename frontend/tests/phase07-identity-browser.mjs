/* global URL, document, fetch, console */
// Disposable V3 fixture only. The Python harness owns the prebound loopback socket.
import assert from "node:assert/strict";
import process from "node:process";
import { chromium } from "@playwright/test";

const origin = "http://127.0.0.1:8000";
const browser = await chromium.launch({
  executablePath: process.env.OWNIO_CHROMIUM,
});
try {
  const page = await browser.newPage();
  const bad = [];
  page.on("pageerror", () => bad.push("page error"));
  page.on("request", (request) => {
    if (new URL(request.url()).origin !== origin) bad.push("external request");
    if (
      request.url().includes("/account/") &&
      (!request.url().includes("/account/browser/") ||
        request.headers().authorization)
    )
      bad.push("credential transport");
  });
  await page.goto(origin + "/login");
  await page.locator("#username").fill("alice");
  await page.locator("#password").fill("synthetic-user-123");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.waitForURL(/\/console\//);
  const cookie = (await page.context().cookies()).find(
    (x) => x.name === "ownio_console",
  );
  assert(
    cookie?.httpOnly &&
      cookie.sameSite === "Strict" &&
      cookie.path === "/account/browser",
  );
  assert(
    !(await page.evaluate(() => document.cookie.includes("ownio_console"))),
  );
  await page.goto(origin + "/console/settings");
  await page.getByRole("heading", { name: "Settings" }).waitFor();
  await page.getByText("Edit", { exact: true }).click();
  await page.locator("#display_name").fill("Browser Verified");
  await page.getByText("Save changes", { exact: true }).click();
  await page.getByRole("status").waitFor();
  const results = await page.evaluate(async () => {
    const post = (op, body = {}, csrf = true) =>
      fetch("/account/browser/" + op, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(csrf ? { "X-Ownio-CSRF": "1" } : {}),
        },
        body: JSON.stringify(body),
      });
    const me = await post("me");
    const meBody = await me.json();
    const capacity = await (await post("usage")).json();
    const noCsrf = await post("me", {}, false);
    const catalog = await (await post("catalog")).json();
    const logout = await post("logout");
    const after = await post("me");
    return {
      name: meBody.display_name,
      code: me.status,
      keys: capacity.limits?.keys,
      csrf: noCsrf.status,
      catalog: catalog.state,
      logout: logout.status,
      after: after.status,
    };
  });
  assert.deepEqual(results, {
    name: "Browser Verified",
    code: 200,
    keys: 5,
    csrf: 403,
    catalog: "unavailable",
    logout: 200,
    after: 401,
  });
  assert.equal(bad.length, 0);
  assert(
    !(await page.context().cookies()).some((x) => x.name === "ownio_console"),
  );
  console.log(
    "PASS Chromium built frontend sign-in, secure cookie, profile, key capacity, CSRF, catalog and sign-out",
  );
} finally {
  await browser.close();
}
