import { test, expect, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { fixture } from "./fixtures";
import { header } from "../src/reports/transport";

async function synthetic(page: Page) {
  const data = await fixture(page);
  const now = new Date();
  const stamp = now.toISOString();
  const start =
    new Date(+now - 6 * 86400000).toISOString().slice(0, 10) + "T00:00:00Z";
  const retention = new Date(+now - 89 * 86400000).toISOString();
  const created = new Date(+now - 4 * 86400000).toISOString();
  const longId = "long-model-identifier-" + "abcdefghij".repeat(9);
  const catalog = data.catalog as {
    models: {
      id: string;
      state: string;
      observed_at: string;
      inventory_age_s: number;
    }[];
  };
  catalog.models.push({
    id: longId,
    state: "offline",
    observed_at: stamp,
    inventory_age_s: 2,
  });
  const keys = ["Active", "Revoked", "Expired"].map((label, i) => {
    const id = randomUUID();
    return {
      id,
      key_ref: id.replaceAll("-", "").slice(0, 12),
      label: label + " fixture " + "Name".repeat(i * 4),
      created,
      revoked: i === 1 ? created : null,
      expires: i === 2 ? created : null,
      last_inference_at: null,
    };
  });
  data.keys = keys;
  const rows = Array.from({ length: 61 }, (_, i) => ({
    id: randomUUID(),
    model: i === 0 ? longId : "qwen3.5-2b",
    source: "playground",
    outcome: i % 3 === 0 ? "failed" : "completed",
    admitted: new Date(+now - 60000 * (i + 1)).toISOString(),
    ended: stamp,
    key_id: null,
    key_ref: null,
    label: null,
    provenance: "measured",
    code: null,
    status: 200,
    finish_reason: "stop",
    prompt_tokens: 1,
    completion_tokens: 2,
    total_tokens: 3,
    charged: 3,
    timings: { wall_s: 1.23456789, inference_s: 0.0054321 },
  }));
  const window = {
    start,
    end_exclusive: stamp,
    as_of: stamp,
    retention_floor: retention,
    account_created: created,
    partial: true,
  };
  const metrics = {
    requests: 61,
    prompt_tokens: 61,
    completion_tokens: 122,
    total_tokens: 183,
    charged: 183,
    measured_samples: 61,
    avg_wall_s: 1.23456789,
    avg_inference_s: 0.0054321,
    wall_samples: 61,
    inference_samples: 61,
  };
  const aggregate = {
    ...window,
    totals: metrics,
    days: [{ ...metrics, day: stamp.slice(0, 10) }],
    models: [{ ...metrics, model: longId }],
    keys: [{ ...metrics, key_id: null }],
    sources: [{ ...metrics, source: "playground" }],
    outcomes: [{ ...metrics, outcome: "completed" }],
  };
  const reads: { cursor?: string; as_of?: string }[] = [];
  let inference = 0;
  await page.route("**/browser/catalog", (r) => {
    const observed_at = new Date().toISOString();
    return r.fulfill({
      json: {
        ...catalog,
        as_of: observed_at,
        models: catalog.models.map((model) => ({ ...model, observed_at })),
      },
    });
  });
  await page.route("**/browser/usage", (r) =>
    r.fulfill({
      json:
        new URL(page.url()).pathname === "/console/"
          ? {
              schema: 3,
              rpm_used: 1,
              shared_rpm: 5,
              personal_rpm: 8,
              daily_used: 36,
              charged_tokens: 24680,
              daily_limit: 100,
              token_limit: 75000,
              key_limit: 5,
              used: { keys: 2 },
              limits: { keys: 5 },
              remaining: { keys: 3 },
              quota_eligible: true,
              outstanding: null,
              reservation: 5120,
              rpm_retry_utc: null,
            }
          : data.usage,
    }),
  );
  await page.route("**/browser/events", (r) =>
    r.fulfill({ status: 503, json: {} }),
  );
  await page.route("**/browser/playground", (r) => {
    inference++;
    return r.fulfill({ status: 503, json: {} });
  });
  await page.route("**/browser/analytics", (r) =>
    r.fulfill({
      json:
        new URL(page.url()).pathname === "/console/"
          ? data.analytics
          : aggregate,
    }),
  );
  await page.route("**/browser/requests", (r) => {
    if (new URL(page.url()).pathname === "/console/")
      return r.fulfill({ json: data.requests });
    const body = r.request().postDataJSON();
    reads.push(body);
    const offset = body.cursor ? 50 : 0;
    return r.fulfill({
      json: {
        ...window,
        items: rows.slice(offset, offset + 50),
        next: offset === 0 ? "fixture-cursor-50" : null,
      },
    });
  });
  await page.route("**/browser/request", (r) =>
    r.fulfill({
      json: rows.find((row) => row.id === r.request().postDataJSON().id),
    }),
  );
  await page.route("**/browser/export", (r) =>
    r.fulfill({
      contentType: "text/csv",
      headers: {
        "X-Ownio-As-Of": stamp,
        "X-Ownio-Start": start,
        "X-Ownio-End": stamp,
        "X-Ownio-Partial": "true",
      },
      body: header + "\r\n",
    }),
  );
  return { data, rows, reads, catalog, longId, inference: () => inference };
}
async function vis(page: Page, value: string) {
  await page.evaluate((v) => {
    Object.defineProperty(document, "visibilityState", {
      value: v,
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  }, value);
}
async function shot(page: Page, name: string, width: number, theme: string) {
  await page.evaluate(() => document.fonts.ready);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
    name,
  ).toBeLessThanOrEqual(width);
  if (process.env.OWNIO_EVIDENCE)
    await page.screenshot({
      path:
        process.env.OWNIO_EVIDENCE +
        "/task023-" +
        name +
        "-" +
        width +
        "-" +
        theme +
        ".png",
      fullPage: true,
    });
}
test("warm overview keeps actual DOM, disclosure, scroll and no panel refetch; offline stays blocked", async ({
  page,
}) => {
  const { data } = await synthetic(page);
  await page.goto("/console/");
  await expect(page.locator(".trend-head")).toBeVisible();
  await page
    .locator(".trend-head")
    .evaluate((el) => el.setAttribute("data-original", "true"));
  await page.locator(".duo summary").click();
  let reads = 0;
  page.on("request", (r) => {
    if (/\/browser\/(catalog|usage|analytics|requests)$/.test(r.url())) reads++;
  });
  let release!: () => void;
  const delayed = new Promise<void>((r) => {
    release = r;
  });
  await page.route("**/browser/me", async (r) => {
    await delayed;
    await r.fulfill({ json: data.me });
  });
  await vis(page, "hidden");
  const before = Date.now();
  await vis(page, "visible");
  await expect(page.getByText("Checking session…")).toBeVisible();
  await expect(page.locator(".session-content")).toHaveAttribute("inert", "");
  await expect(page.locator(".trend-head")).not.toBeVisible();
  await page.waitForTimeout(1300);
  await expect(page.locator("[data-original=true]")).toHaveCount(1);
  expect(reads).toBe(0);
  release();
  await expect(page.locator("[data-original=true]")).toBeVisible();
  await expect(page.locator(".duo details")).toHaveAttribute("open", "");
  console.log(
    "Delayed successful warm validation ms:",
    Date.now() - before,
    "DOM remounts: 0, panel reads:",
    reads,
  );
  await page.unroute("**/browser/me");
  await page.route("**/browser/me", (r) =>
    r.fulfill({ status: 503, json: {} }),
  );
  await vis(page, "hidden");
  await vis(page, "visible");
  await expect(
    page.getByText("Session verification unavailable"),
  ).toBeVisible();
  await expect(page.locator(".session-content")).toHaveAttribute("inert", "");
  await page.unroute("**/browser/me");
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.locator("[data-original=true]")).toBeVisible();
});
test("unselected and selected draft, controls sheet and focus continuity without inference", async ({
  page,
}) => {
  const mock = await synthetic(page);
  await page.goto("/console/playground");
  await expect(page.getByText("Not selected", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Send", exact: true }),
  ).toBeDisabled();
  await page.getByLabel("Model", { exact: true }).selectOption("qwen3.5-2b");
  await page
    .getByLabel("Message", { exact: true })
    .fill("Synthetic in-memory draft");
  await page.getByLabel("Generation controls").click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await vis(page, "hidden");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await vis(page, "visible");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(
    "Synthetic in-memory draft",
  );
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue(
    "qwen3.5-2b",
  );
  expect(mock.inference()).toBe(0);
});
test("10-row view traverses 61 entries and stable 50-row server cursor without skips", async ({
  page,
}) => {
  const mock = await synthetic(page);
  await page.goto("/console/history");
  const rows = page.locator("button.history-row");
  await expect(rows).toHaveCount(10);
  const texts: string[] = [];
  for (let i = 0; i < 7; i++) {
    await expect(rows).toHaveCount(i === 6 ? 1 : 10);
    texts.push(...(await rows.locator("time").allTextContents()));
    if (i < 6)
      await page.getByRole("button", { name: "Older", exact: true }).click();
  }
  expect(new Set(texts).size).toBe(61);
  expect(mock.reads).toHaveLength(2);
  expect(mock.reads[1].as_of).toBeTruthy();
  expect(mock.reads[1].cursor).toBe("fixture-cursor-50");
  await expect(
    page.getByRole("button", { name: "Older", exact: true }),
  ).toBeDisabled();
  for (let i = 0; i < 6; i++)
    await page.getByRole("button", { name: "Newer", exact: true }).click();
  await expect(rows).toHaveCount(10);
  expect(await rows.locator("time").allTextContents()).toEqual(
    texts.slice(0, 10),
  );
  await rows.first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.locator(".request-detail dl")).toContainText("1.23456789");
  await vis(page, "hidden");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await vis(page, "visible");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.locator(".advanced-filters summary").click();
  await page.getByLabel("Outcome").selectOption("failed");
  await expect(
    page.getByText("Changes pending.", { exact: false }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Export CSV" })).toHaveCount(0);
  await page.getByRole("button", { name: "Reset", exact: true }).click();
  await expect(page.getByRole("button", { name: "Export CSV" })).toBeVisible();
});
for (const [width, height] of [
  [1920, 1080],
  [1366, 768],
  [960, 768],
  [390, 844],
]) {
  test("developer layout matrix " + width, async ({ page }) => {
    test.setTimeout(120000);
    const mock = await synthetic(page);
    await page.setViewportSize({ width, height });
    await page.goto("/about");
    for (const theme of ["graphite", "porcelain"]) {
      await page.evaluate((t) => localStorage.setItem("ownio.theme", t), theme);
      await page.goto("/console/");
      await expect(page.locator(".trend-head")).toBeVisible();
      await expect(page.locator(".developer-overview .capacity")).toHaveCSS(
        "display",
        "grid",
      );
      await expect(page.getByText("Personal-route RPM limit: 8")).toBeVisible();
      await expect(page.locator(".capacity")).toContainText("Within quota");
      await shot(page, "overview", width, theme);
      await page.goto("/console/models");
      await expect(page.locator(".modelcard")).toHaveCount(5);
      const columns = await page
        .locator(".modelgrid")
        .evaluate(
          (el) => getComputedStyle(el).gridTemplateColumns.split(" ").length,
        );
      expect(columns).toBe(width >= 1366 ? 3 : width >= 960 ? 2 : 1);
      await shot(page, "models", width, theme);
      await page.locator(".modelcard").last().locator("summary").click();
      await shot(page, "models-expanded", width, theme);
      const saved = mock.catalog.models;
      mock.catalog.models = [saved[0]];
      await page.getByRole("button", { name: "Refresh", exact: true }).click();
      await expect(page.locator(".modelcard")).toHaveCount(1);
      if (width >= 1366)
        expect(
          (await page.locator(".modelcard").boundingBox())!.width,
        ).toBeLessThan(600);
      await shot(page, "models-single", width, theme);
      mock.catalog.models = saved;
      await page.goto("/console/playground");
      await page.getByLabel("Model", { exact: true }).selectOption("");
      await expect(
        page.getByText("Not selected", { exact: true }),
      ).toBeVisible();
      await shot(page, "playground-unselected", width, theme);
      await page
        .getByLabel("Model", { exact: true })
        .selectOption("qwen3.5-2b");
      await shot(page, "playground-selected", width, theme);
      await page.goto("/console/keys");
      await expect(page.locator(".key-line:not(.headings)")).toHaveCount(3);
      await expect(page.locator(".key-line [data-state=active]")).toHaveCount(
        1,
      );
      await expect(page.locator(".key-line [data-state=expired]")).toHaveCount(
        1,
      );
      await expect(page.locator(".key-line [data-state=revoked]")).toHaveCount(
        1,
      );
      await shot(page, "keys", width, theme);
      await page.getByLabel("Status", { exact: true }).selectOption("Expired");
      await expect(page.locator(".key-line:not(.headings)")).toHaveCount(1);
      await page.getByLabel("Status", { exact: true }).selectOption("All");
      await page.goto("/console/analytics");
      await expect(page.locator(".report-metrics")).toBeVisible();
      await expect(page.locator(".report-metrics")).toContainText("1.23 s");
      await shot(page, "analytics", width, theme);
      await page.locator(".advanced-filters summary").click();
      await page.getByLabel("Period · UTC").selectOption("custom");
      await expect(page.getByLabel("From", { exact: true })).toBeVisible();
      await shot(page, "analytics-filters", width, theme);
      await page.goto("/console/history");
      await expect(page.locator("button.history-row")).toHaveCount(10);
      await shot(page, "history", width, theme);
      await page.goto("/console/settings");
      await expect(
        page.getByRole("switch", { name: "Save chat history" }),
      ).toBeVisible();
      await shot(page, "settings", width, theme);
    }
  });
}

test("cross-tab closing immediately discards private state, revoked session cannot restore", async ({
  page,
}) => {
  const { data } = await synthetic(page);
  await page.goto("/console/playground");
  await page
    .getByLabel("Message", { exact: true })
    .fill("Ephemeral fixture draft");
  // A visibly unfocused developer window must still honor explicit closing.
  await page.evaluate(() => window.dispatchEvent(new Event("blur")));
  await expect(page.locator(".lab")).toBeVisible();
  await page.evaluate(() => {
    const channel = new BroadcastChannel("ownio.access");
    channel.postMessage("closing");
    channel.close();
  });
  await expect(page.getByText(/Sign-out started in another tab/)).toBeVisible();
  await expect(page.locator(".lab")).toHaveCount(0);
  await vis(page, "hidden");
  await vis(page, "visible");
  await expect(page.getByText(/Sign-out started in another tab/)).toBeVisible();
  const next = {
    ...(data.me as object),
    id: randomUUID(),
    display_name: "Different fixture",
  };
  data.me = next;
  await page.route("**/browser/me", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/browser/recovery-status", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.evaluate(() => {
    const channel = new BroadcastChannel("ownio.access");
    channel.postMessage("changed");
    channel.close();
  });
  await expect(page.locator("#username")).toBeVisible();
  await expect(page.locator("body")).not.toContainText(
    "Ephemeral fixture draft",
  );
});

test("visible-window blur is readable; focus verifies without remount or panel reads", async ({
  page,
}) => {
  const { data } = await synthetic(page);
  // Keep the separate management feed pending for this short fixture run.
  // Its existing error/reconnect path has its own independent /me requests;
  // those are not Boundary focus checks and are covered by management tests.
  await page.route("**/browser/events", () => {
    // Intentionally leave the synthetic event stream pending.
  });
  await page.goto("/console/");
  const trend = page.locator(".trend-head");
  await expect(trend).toBeVisible();
  // All four Overview panels perform their own initial identity fences.
  // Finish those reads before measuring the Boundary's return check.
  await expect(
    page.getByRole("button", { name: "Refresh", exact: true }),
  ).toBeEnabled();
  await trend.evaluate((el) => el.setAttribute("data-original", "true"));
  await page.locator(".duo summary").click();
  let reads = 0,
    checks = 0;
  const requests = new Promise<void>((resolve) => {
    page.on("request", (r) => {
      if (/\/browser\/(catalog|usage|analytics|requests)$/.test(r.url()))
        reads++;
      if (r.url().endsWith("/browser/me")) {
        checks++;
        resolve();
      }
    });
  });
  let release!: () => void;
  const delayed = new Promise<void>((r) => (release = r));
  await page.route("**/browser/me", async (r) => {
    await delayed;
    await r.fulfill({ json: data.me });
  });
  // Synthetic window events inside real Chromium. The document stays visible.
  await page.evaluate(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("blur"));
  });
  expect(await page.evaluate(() => document.visibilityState)).toBe("visible");
  await expect(trend).toBeVisible();
  await expect(page.locator(".session-shield")).toHaveCount(0);
  expect(checks).toBe(0);
  await page.evaluate(() => {
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("focus"));
  });
  await requests;
  await expect(page.getByText("Checking session…")).toBeVisible();
  await page.evaluate(() => {
    window.dispatchEvent(new Event("blur"));
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("blur"));
  });
  release();
  await expect(page.locator("[data-original=true]")).toBeVisible();
  await expect(page.locator(".duo details")).toHaveAttribute("open", "");
  await expect(page.locator(".session-shield")).toHaveCount(0);
  expect(checks).toBe(1);
  expect(reads).toBe(0);
});
