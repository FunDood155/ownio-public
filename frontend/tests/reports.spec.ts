import { test, expect, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
async function login(page: Page, path = "/console/analytics") {
  await page.goto(path);
  await page.locator("#username").fill("reportdev");
  await page.locator("#password").fill(process.env.OWNIO_FIXTURE_PASSWORD!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.locator("h1")).toHaveText(
    path.endsWith("history") ? "Request history" : "Analytics",
  );
}
test("managed aggregates, personal history, exact export, privacy and cross-links", async ({
  page,
}) => {
  const reads: string[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/browser/requests"))
      reads.push(r.postDataJSON().as_of);
  });
  await login(page);
  await expect(page.locator(".report-metrics strong")).toHaveText([
    "112",
    "168",
    "71,848",
    "2.00 s",
  ]);
  await expect(
    page
      .locator(".breakdown")
      .nth(1)
      .getByText(/Batch worker/),
  ).toHaveCount(2);
  const download = page.waitForEvent("download");
  await page.getByText("Export CSV").click();
  const file = await download;
  expect(file.suggestedFilename()).toBe("ownio-requests.csv");
  const text = await readFile(await file.path(), "utf8");
  expect(text.trim().split("\n")).toHaveLength(113);
  expect(text.includes("ownio_sk_")).toBe(false);
  await page.getByText("View history").click();
  const rows = page.locator("button.history-row");
  await expect(rows).toHaveCount(10);
  await rows.first().click();
  await expect(page.locator(".request-detail dl")).toContainText(
    "Gateway wall",
  );
  await page.keyboard.press("Escape");
  await expect(rows.first()).toBeFocused();
  await page.getByText("Older", { exact: true }).click();
  await expect(page.getByText("Newer", { exact: true })).toBeEnabled();
  for (let i = 1; i < 11; i++)
    await page.getByText("Older", { exact: true }).click();
  await expect(rows).toHaveCount(2);
  expect(new Set(reads).size).toBe(1);
  expect(reads[0]).toBeTruthy();
  await page.getByText("Newer", { exact: true }).click();
  await expect(rows).toHaveCount(10);
  for (let i = 0; i < 10; i++)
    await page.getByText("Newer", { exact: true }).click();
  await expect(page.getByText("Newer", { exact: true })).toBeDisabled();
  expect(new Set(reads).size).toBe(1);
  await page.getByText("View analytics").click();
  await page.locator(".breakdown").getByText("API", { exact: true }).click();
  await expect(page.locator(".report-scope strong")).toContainText("API");
  await expect(rows).toHaveCount(10);
  await page.getByText("Settings", { exact: true }).click();
  const toggle = page.getByLabel("Save chat history");
  await expect(toggle).toBeChecked();
  await toggle.click();
  await expect(page.getByText(/Memory only. Previous/)).toBeVisible();
  await page.reload();
  await expect(toggle).not.toBeChecked();
  page.once("dialog", (d) => d.accept());
  await page.getByText("Clear local data").click();
  await expect(page.getByText(/checklist cleared/)).toBeVisible();
  await toggle.click();
  await expect(page.getByText(/Saving enabled/)).toBeVisible();
});
for (const [width, height] of [
  [1440, 900],
  [768, 1024],
  [390, 844],
  [320, 800],
]) {
  test("report matrix " + width, async ({ page }) => {
    test.setTimeout(115000);
    const errors: string[] = [];
    page.on("request", (r) => {
      if (new URL(r.url()).origin !== "http://127.0.0.1:8000")
        errors.push("external");
    });
    page.on("pageerror", (e) => errors.push(e.name));
    page.on("console", (m) => {
      if (m.type() === "error" && !/Failed to load resource/.test(m.text()))
        errors.push("console");
    });
    await page.setViewportSize({ width, height });
    await login(page);
    for (const theme of ["graphite", "porcelain"]) {
      await page.evaluate((t) => localStorage.setItem("ownio.theme", t), theme);
      await page.goto("/console/analytics");
      await expect(page.locator(".report-metrics")).toBeVisible();
      async function shot(state: string) {
        // Full-page captures include fixed offscreen controls at the current scroll offset.
        if (state !== "detail")
          await page.evaluate(() => window.scrollTo(0, 0));
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(100);
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
          state,
        ).toBeLessThanOrEqual(width);
        if (process.env.OWNIO_EVIDENCE)
          await page.screenshot({
            path:
              process.env.OWNIO_EVIDENCE +
              "/report-" +
              state +
              "-" +
              width +
              "-" +
              theme +
              ".png",
            fullPage: state !== "detail",
          });
      }
      await shot("analytics");
      await page.getByLabel("Period · UTC").selectOption("30d");
      await page.getByText("Apply", { exact: true }).click();
      await expect(page.locator(".partial")).toBeVisible();
      await shot("partial");
      await page.getByLabel("Period · UTC").selectOption("today");
      await page.getByText("Apply", { exact: true }).click();
      await expect(page.getByText("No recorded activity")).toBeVisible();
      await shot("empty");
      await page.route(
        "**/browser/analytics",
        (r) => r.fulfill({ status: 503, json: {} }),
        { times: 1 },
      );
      await page.getByText("Reset", { exact: true }).click();
      await expect(page.getByText(/Service unavailable/)).toBeVisible();
      await shot("unavailable");
      await page.getByText("Restart report").click();
      await page
        .locator(".breakdown")
        .getByText("API", { exact: true })
        .click();
      const rows = page.locator("button.history-row");
      await expect(rows).toHaveCount(10);
      await shot("filtered");
      await rows.first().click();
      await expect(page.locator(".request-detail dl")).toBeVisible();
      await shot("detail");
      await page.keyboard.press("Escape");
      await page.route(
        "**/browser/export",
        (r) =>
          r.fulfill({
            status: 413,
            json: { error: { code: "narrow_export" } },
          }),
        { times: 1 },
      );
      await page.getByText("Export CSV").click();
      await expect(page.getByText(/More than 10,000/)).toBeVisible();
      await shot("export-error");
      await page.goto("/console/settings");
      await expect(page.getByText("Local privacy")).toBeVisible();
      await shot("privacy");
    }
    expect(errors).toEqual([]);
  });
}

test.describe("UTC and asynchronous recovery", () => {
  test.use({ timezoneId: "America/Los_Angeles" });
  test("custom combined filters, account switch and aborted download", async ({
    page,
  }) => {
    await login(page);
    await expect(page.locator(".report-metrics")).toBeVisible();
    const date = (ago: number) =>
      new Date(Date.now() - ago * 86400000).toISOString().slice(0, 10);
    const form = page.locator(".report-filters");
    const apply = form.getByText("Apply", { exact: true });
    await form.getByLabel("Period").selectOption("custom");
    await form.getByLabel("From").fill(date(31));
    await form.getByLabel("Through").fill(date(31));
    await apply.click();
    await expect(page.getByText(/Outside retention/)).toBeVisible();
    await form.getByLabel("From").fill(date(29));
    await form.getByLabel("Through").fill(date(0));
    await apply.click();
    await expect(page.locator(".report-metrics strong").first()).toHaveText(
      "112",
    );
    await form.getByLabel("From").fill(date(1));
    await form.getByLabel("Through").fill(date(1));
    await form.locator("summary").click();
    await form.getByLabel("Model").selectOption("qwen3.5-2b");
    await form.getByLabel("Key").selectOption({ index: 1 });
    await form.getByLabel("Source").selectOption("playground");
    await expect(page.getByText(/Key cleared/)).toBeVisible();
    await form.getByLabel("Key").selectOption({ index: 1 });
    await expect(page.getByText(/Source changed/)).toBeVisible();
    await form.getByLabel("Outcome").selectOption("completed");
    await apply.click();
    // n = 21,45 are yesterday's completed model/key matches
    await expect(page.locator(".report-metrics strong").first()).toHaveText(
      "2",
    );
    await page.getByText("View history").click();
    await expect(page.locator("button.history-row")).toHaveCount(2);
    const download = page.waitForEvent("download");
    await page.getByText("Export CSV").click();
    expect(
      (await readFile(await (await download).path(), "utf8"))
        .trim()
        .split("\n"),
    ).toHaveLength(3);
    let downloads = 0;
    page.on("download", () => downloads++);
    const request = page.waitForRequest("**/browser/export");
    let resume!: () => void;
    const wait = new Promise<void>((resolve) => (resume = resolve));
    await page.route(
      "**/browser/export",
      async (r) => {
        const response = await r.fetch();
        await wait;
        await r.fulfill({ response });
      },
      { times: 1 },
    );
    await page.getByText("Export CSV").click();
    await request;
    await expect(page.getByText("Preparing…")).toBeDisabled();
    await page.getByText("Sign out").click();
    await expect(page.locator("#username")).toBeVisible();
    resume();
    await page.locator("#username").fill("seconddev");
    await page.locator("#password").fill(process.env.OWNIO_FIXTURE_PASSWORD!);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.locator("#username")).toHaveCount(0);
    await page.goto("/console/history");
    await expect(page.getByText(/No matching requests/)).toBeVisible();
    await expect(page.locator("body")).not.toContainText("Batch worker");
    expect(downloads).toBe(0);
  });
  test("delayed page, expired cutoff, zoom and cross-tab local clearing", async ({
    page,
  }) => {
    await login(page, "/console/history");
    const rows = page.locator("button.history-row");
    await expect(rows).toHaveCount(10);
    await page.route(
      "**/browser/requests",
      (r) =>
        r.fulfill({ status: 400, json: { error: { code: "expired_window" } } }),
      { times: 1 },
    );
    for (let i = 0; i < 5; i++)
      await page.getByText("Older", { exact: true }).click();
    await expect(page.getByText(/window expired/)).toBeVisible();
    await page.getByText("Restart report").click();
    await expect(rows).toHaveCount(10);
    let resume!: () => void;
    const wait = new Promise<void>((resolve) => (resume = resolve));
    const pending = page.waitForRequest("**/browser/requests");
    await page.route(
      "**/browser/requests",
      async (r) => {
        const response = await r.fetch();
        await wait;
        await r.fulfill({ response });
      },
      { times: 1 },
    );
    for (let i = 0; i < 5; i++)
      await page.getByText("Older", { exact: true }).click();
    await pending;
    await page.locator(".advanced-filters summary").click();
    await page.getByLabel("Outcome").selectOption("failed");
    await page.getByText("Apply", { exact: true }).click();
    await expect(rows).toHaveCount(10);
    resume();
    await page.evaluate(() => (document.documentElement.style.zoom = "2"));
    await rows.first().press("Enter");
    await expect(page.locator(".request-detail dl")).toContainText("Failed");
    await page.keyboard.press("Escape");
    await expect(rows.first()).toBeFocused();
    await expect(rows).toHaveCount(10);
    await page.goto("/console/playground");
    const field = page.getByLabel("Message", { exact: true });
    await field.fill("Test draft");
    await page.waitForTimeout(500);
    await page.reload();
    await expect(field).toHaveValue("Test draft");
    const tab = await page.context().newPage();
    await tab.goto("/console/settings");
    tab.once("dialog", (d) => d.accept());
    await tab.getByText("Clear local data").click();
    await expect(tab.getByText(/checklist cleared/)).toBeVisible();
    await expect(
      page.getByText(/History changed in another tab/),
    ).toBeVisible();
    await page.reload();
    await expect(field).toHaveValue("");
  });
});
