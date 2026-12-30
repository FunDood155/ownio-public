import { test, expect } from "@playwright/test";
import { fixture } from "./fixtures";
import { randomUUID } from "node:crypto";

test("independent panel retry, reservations and stale inventory", async ({
  page,
}) => {
  const data = await fixture(page);
  data.catalog = {
    as_of: new Date().toISOString(),
    state: "stale",
    models: [],
  };
  data.usage = {
    ...(data.usage as object),
    outstanding: { model: "test.model", outcome: "queued", charged: 5120 },
  };
  await page.route(
    "**/browser/analytics",
    (r) => r.fulfill({ status: 503, json: {} }),
    { times: 1 },
  );
  await page.goto("/console/");
  await expect(page.getByText("stale", { exact: true })).toBeVisible();
  await expect(page.getByText(/queued · 5,120/)).toBeVisible();
  await expect(page.locator(".recent .request").last()).toContainText("—");
  await page.getByText("Retry", { exact: true }).click();
  await expect(page.locator(".trend-head")).toContainText("224 requests");
  await page.locator("summary").click();
  await expect(page.locator("details .row")).toHaveCount(7);
  await page.route("**/browser/usage", (r) => r.fulfill({ json: {} }), {
    times: 1,
  });
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByRole("alert")).toContainText("Out of date");
  await expect(page.locator(".trend-head")).toContainText("224 requests");
});
test("denied session, failed logout and retry", async ({ page }) => {
  await fixture(page);
  await page.route(
    "**/browser/me",
    (r) => r.fulfill({ status: 403, json: {} }),
    { times: 1 },
  );
  await page.goto("/console/");
  await expect(page.locator("body")).not.toContainText("Alex Morgan");
  await page.getByText("Try again").click();
  await page.route("**/browser/logout", (r) => r.abort(), { times: 1 });
  await page.getByText("Sign out").click();
  await expect(page.getByRole("status")).toContainText("unconfirmed");
  await expect(page.locator("body")).not.toContainText("Alex Morgan");
  await page.route("**/browser/logout", (r) =>
    r.fulfill({ json: { ok: true } }),
  );
  await page.getByText("Retry sign out").click();
  await expect(page.locator("#username")).toBeVisible();
});
test("late A result stays out of B and expiry clears B", async ({ page }) => {
  const data = await fixture(page);
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => (release = resolve));
  const started = page.waitForRequest("**/browser/requests");
  const prior = data.requests;
  await page.route(
    "**/browser/requests",
    async (r) => {
      await delayed;
      await r.fulfill({ json: prior });
    },
    { times: 1 },
  );
  await page.goto("/console/");
  await started;
  data.me = {
    ...(data.me as object),
    id: randomUUID(),
    display_name: "Other Person",
  };
  data.requests = { items: [], partial: true };
  await page.evaluate(() =>
    new BroadcastChannel("ownio.access").postMessage("changed"),
  );
  await expect(page.getByText(/No recorded requests/)).toBeVisible();
  release();
  await expect(page.locator(".recent")).not.toContainText("qwen");
  await expect(page.locator("aside")).toContainText("Other Person");
  await page.route("**/browser/usage", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.locator("#username")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("Other Person");
});
test("no duplicate login or automatic retry during cooldown", async ({
  page,
}) => {
  await fixture(page);
  let calls = 0;
  await page.route("**/browser/login", async (r) => {
    calls++;
    await r.fulfill({ status: 429, headers: { "Retry-After": "2" }, json: {} });
  });
  await page.goto("/login");
  await page.locator("#username").fill("tester");
  await page.locator("#password").fill(randomUUID());
  await page.locator("form").evaluate((el: HTMLFormElement) => {
    el.requestSubmit();
    el.requestSubmit();
  });
  await expect(page.getByRole("alert")).toContainText("Too many");
  await expect(page.locator("#password")).toHaveValue("");
  const submit = page.getByRole("button", { name: "Sign in", exact: true });
  await expect(submit).toBeDisabled();
  await expect(submit).toBeEnabled();
  expect(calls).toBe(1);
});
test("public failure, keyboard, blocked storage and 200% layout", async ({
  page,
}) => {
  await fixture(page);
  await page.addInitScript(() =>
    Object.defineProperty(window, "localStorage", {
      get() {
        throw Error();
      },
    }),
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.keyboard.press("Tab");
  await expect(page.getByText("Skip to content")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
  await page.getByLabel("Switch to Porcelain").click();
  await expect(page.locator("html")).toHaveCSS("color-scheme", "light");
  await expect(page.locator("header button").first()).toHaveCSS(
    "transition-duration",
    "0s",
  );
  await page.evaluate(() => (document.documentElement.style.zoom = "200%"));
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(1440);
  await page.getByLabel("Copy qwen3.5-2b").click();
  await expect(page.getByText(/Select ID to copy|Copied/)).toBeVisible();
  await page.route("**/public/catalog", (r) => r.abort(), { times: 1 });
  await page.getByLabel("Refresh availability").click();
  await expect(page.getByText("Status unknown")).toBeVisible();
  await page.getByLabel("Refresh availability").click();
  await expect(page.getByText("qwen3.5-2b")).toBeVisible();
  for (const path of ["/about", "/privacy", "/terms"]) {
    await page.goto(path);
    await expect(page.locator("h1")).toBeVisible();
  }
});
test("narrow layout with long names, clipboard denial and old snapshot", async ({
  page,
}) => {
  const data = await fixture(page);
  data.me = {
    ...(data.me as object),
    display_name: "Z".repeat(64),
    username: "x".repeat(32),
  };
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/console/settings");
  await expect(page.locator("h1")).toHaveText("Settings");
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await page.addInitScript(() =>
    Object.defineProperty(navigator, "clipboard", { value: undefined }),
  );
  await page.goto("/");
  await page.getByLabel("Copy qwen3.5-2b").click();
  await expect(page.getByText("Select ID to copy")).toBeVisible();
  await page.route("**/public/catalog", (r) =>
    r.fulfill({
      json: { ...(data.catalog as object), as_of: "2020-01-01T00:00:00Z" },
    }),
  );
  await page.getByLabel("Refresh availability").click();
  await expect(page.getByText("Status unknown")).toBeVisible();
  await expect(page.getByText("available", { exact: true })).toHaveCount(0);
});
