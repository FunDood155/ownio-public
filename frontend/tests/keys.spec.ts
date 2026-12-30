import { test, expect, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { fixture } from "./fixtures";
const path = "/console/keys";
function key(label = "Staging worker", id = randomUUID()) {
  return {
    id,
    key_ref: id.replaceAll("-", "").slice(0, 12),
    label,
    created: "2026-08-12T09:00:00Z",
    revoked: null as string | null,
    expires: null as string | null,
    last_inference_at: null as string | null,
  };
}
async function mock(page: Page) {
  const data = await fixture(page);
  const rows: ReturnType<typeof key>[] = [];
  const sentinel = randomUUID();
  const today = new Date().toISOString();
  const q = data.usage as Record<string, { keys: number }>;
  data.analytics = {
    ...(data.analytics as object),
    as_of: today,
    totals: {
      requests: 3,
      total_tokens: null,
      charged: 5120,
      measured_samples: 0,
    },
    outcomes: [
      { outcome: "rejected", requests: 2 },
      { outcome: "cancelled", requests: 1 },
    ],
    partial: true,
  };
  const creates: object[] = [];
  const flags = { failed: false, lost: false, after: false, limit: 5 };
  await page.route(
    "**/browser/{keys,usage,key-create,analytics}",
    async (r) => {
      const body = r.request().postDataJSON();
      switch (r.request().url().split("/").pop()) {
        case "analytics":
          if (body.source !== "api" || body.period !== "7d")
            throw Error("Incorrect attribution");
          return r.fulfill({
            json: body.outcome
              ? {
                  ...(data.analytics as object),
                  totals: {
                    requests: 0,
                    total_tokens: null,
                    charged: null,
                    measured_samples: 0,
                  },
                }
              : data.analytics,
          });
        case "keys":
          return flags.failed
            ? r.fulfill({ status: 503, json: {} })
            : r.fulfill({ json: rows.slice(body.offset, body.offset + 50) });
        case "usage":
          q.limits.keys = flags.limit;
          q.used.keys = rows.filter(
            (k) =>
              !k.revoked && (!k.expires || Date.parse(k.expires) > Date.now()),
          ).length;
          q.remaining.keys = flags.limit - q.used.keys;
          return r.fulfill({ json: q });
        default: {
          creates.push(body);
          const item = key(body.label);
          rows.unshift(item);
          flags.failed = flags.after;
          if (flags.lost) return r.abort();
          return r.fulfill({ json: { id: item.id, secret: sentinel } });
        }
      }
    },
  );
  return { rows, creates, flags, sentinel, data };
}
async function create(page: Page) {
  await page.getByText("Create key", { exact: true }).click();
  await page.locator("#label").fill("Local service");
  await page.locator("#label").press("Enter");
}
for (const [width, height] of [
  [1440, 900],
  [768, 1024],
  [390, 844],
  [320, 800],
]) {
  test("credential matrix " + width, async ({ page }) => {
    const { rows, flags, sentinel } = await mock(page);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.name));
    page.on("console", (m) => {
      if (m.type() === "error" || m.text().includes(sentinel))
        errors.push(
          m.text().includes(sentinel) ? "sensitive" : m.text().slice(0, 180),
        );
    });
    page.on("request", (r) => {
      if (new URL(r.url()).origin !== "http://127.0.0.1:8000")
        errors.push("external");
    });
    await page.setViewportSize({ width, height });
    for (const theme of ["graphite", "porcelain"]) {
      rows.length = 0;
      flags.limit = 5;
      await page.goto("/about");
      await page.evaluate((t) => {
        localStorage.clear();
        localStorage.setItem("ownio.theme", t);
      }, theme);
      async function shot(name: string) {
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(80);
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
        ).toBeLessThanOrEqual(width);
        expect((await page.content()).includes(sentinel)).toBe(false);
        if (process.env.OWNIO_EVIDENCE)
          await page.screenshot({
            path:
              process.env.OWNIO_EVIDENCE +
              "/keys-" +
              name +
              "-" +
              width +
              "-" +
              theme +
              ".png",
            fullPage: ![
              "create",
              "rename",
              "revoke",
              "saved",
              "usage",
            ].includes(name),
          });
      }
      await page.goto(path);
      await expect(page.getByText("No personal keys yet")).toBeVisible();
      await shot("empty");
      await page.getByText("First integration", { exact: true }).click();
      await expect(page.getByText(/0 successful/)).toBeVisible();
      await shot("checklist");
      await page.getByText("First integration", { exact: true }).click();
      await page.getByText("Create key").click();
      await page.locator("#label").fill("Production worker");
      await shot("create");
      await page.locator("#label").press("Enter");
      await expect(page.getByText("Save your secret once")).toBeVisible();
      await shot("saved");
      await page.getByText("I stored it securely").click();
      rows.push(
        {
          ...key("Research pipeline"),
          expires: "2031-01-01T00:00:00Z",
          last_inference_at: new Date().toISOString(),
        },
        { ...key("Research pipeline"), expires: "2026-01-01T00:00:00Z" },
        { ...key("Old integration"), revoked: new Date().toISOString() },
      );
      await page.getByLabel("Refresh keys").click();
      await expect(page.locator("article")).toHaveCount(4);
      await shot("inventory");
      for (const name of ["Rename", "Revoke", "Usage"]) {
        await page
          .locator("article")
          .first()
          .getByText(name, { exact: true })
          .click();
        if (name === "Usage")
          await expect(
            page.getByText("Unknown", { exact: true }),
          ).toBeVisible();
        await shot(name.toLowerCase());
        await page.keyboard.press("Escape");
        await expect(
          page.locator("article").first().getByText(name, { exact: true }),
        ).toBeFocused();
      }
      flags.limit = 2;
      await page.getByLabel("Refresh keys").click();
      await expect(page.getByText(/No slots/)).toBeVisible();
      await shot("capacity");
      await page.getByText("Integration guide").click();
      await expect(page.locator("pre")).toHaveCount(5);
      await shot("guide");
      await page.getByRole("button", { name: "Node.js" }).click();
      await shot("node");
    }
    expect(errors).toEqual([]);
  });
}
test("one-time containment, duplicate Enter, manual fallback and tab return", async ({
  page,
}) => {
  const { sentinel, creates, flags } = await mock(page);
  flags.after = true;
  const leaks: string[] = [];
  page.on("console", (m) => {
    if (m.text().includes(sentinel)) leaks.push("console");
  });
  page.on("request", (r) => {
    if ((r.url() + r.postData()).includes(sentinel)) leaks.push("request");
  });
  await page.addInitScript(() =>
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async () => {
          throw Error();
        },
      },
    }),
  );
  await page.goto(path);
  await create(page);
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Key issued. Inventory/)).toBeVisible();
  expect(creates).toEqual([{ label: "Local service" }]);
  await page.getByText("Copy secret").click();
  await expect(page.getByText(/Copy failed/)).toBeVisible();
  const shown = await page.evaluate(() => {
    Array.from(document.querySelectorAll("button"))
      .find((b) => b.textContent === "Reveal")
      ?.click();
    return true;
  });
  expect(shown).toBe(true);
  const present = await page.locator(".key-value").textContent();
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", {
      value: "hidden",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(page.locator(".key-value")).toHaveCount(0);
  expect(present === sentinel).toBe(true);
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", {
      value: "visible",
      configurable: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async () => {} },
    });
  });
  await page.getByText("Copy secret").click();
  await expect(page.getByText(/Copied to clipboard/)).toBeVisible();
  await page.getByText("Close without saving").click();
  flags.failed = false;
  await page.getByLabel("Refresh keys").click();
  await page.getByText("Integration guide").click();
  await page.goBack();
  await expect(page.getByText("Local service", { exact: true })).toBeVisible();
  expect(
    await page.evaluate(
      async (s) =>
        !(
          document.body.innerText +
          location.href +
          JSON.stringify(localStorage) +
          JSON.stringify(sessionStorage)
        ).includes(s) &&
        (await indexedDB.databases()).length === 0 &&
        (await caches.keys()).length === 0,
      sentinel,
    ),
  ).toBe(true);
  expect(creates.length).toBe(1);
  expect(leaks).toEqual([]);
});
test("lost issuance is never replayed, refresh and expiry", async ({
  page,
}) => {
  const { creates, flags, rows } = await mock(page);
  flags.lost = true;
  await page.goto(path);
  await create(page);
  await expect(page.getByText(/may have been issued/)).toBeVisible();
  rows[0].expires = new Date(Date.now() + 1700).toISOString();
  await page.reload();
  await expect(
    page.locator(".key-line").getByText("Expired", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("0 / 5 active")).toBeVisible();
  expect(creates.length).toBe(1);
});
test("pagination, long names, zoom, key limit and identity loss", async ({
  page,
}) => {
  const { rows, flags } = await mock(page);
  for (let i = 0; i < 50; i++)
    rows.push({ ...key("A".repeat(48)), revoked: new Date().toISOString() });
  rows.push(key("Older active"));
  flags.limit = 1;
  await page.goto(path);
  await expect(page.locator("article")).toHaveCount(50);
  await expect(page.getByText("Create key")).toBeDisabled();
  await page.evaluate(() => (document.body.style.zoom = "200%"));
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.getByText("Older", { exact: true }).click();
  await expect(page.getByText("Older active")).toBeVisible();
  await page.route("**/browser/keys", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.getByLabel("Refresh keys").click();
  await expect(page.locator("#username")).toBeVisible();
});
test("name and lifetime errors, cancel, issuance and account change", async ({
  page,
}) => {
  const { creates, data } = await mock(page);
  await page.goto(path);
  await page.getByText("Create key").click();
  await page.getByText("Cancel").click();
  await page.getByText("Create key").click();
  await page.locator("#label").fill("   ");
  await page.locator("#label").press("Enter");
  await expect(page.getByRole("alert")).toContainText("non-space");
  await page.locator("#label").fill("A".repeat(48));
  await page.locator("#days").fill("366");
  await page.locator("#days").press("Enter");
  await expect(page.getByRole("alert")).toContainText("whole days");
  await page.locator("#days").fill("365");
  await page.locator("#days").press("Enter");
  await expect(page.getByText("Save your secret once")).toBeVisible();
  expect(creates).toEqual([{ label: "A".repeat(48), days: 365 }]);
  data.me = {
    ...(data.me as object),
    id: randomUUID(),
    display_name: "Switched",
  };
  await page.evaluate(() =>
    new BroadcastChannel("ownio.access").postMessage("changed"),
  );
  await expect(page.getByText("Switched")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});
test("guide copy, 503 recovery, revoke cancellation and stale creation refusal", async ({
  page,
}) => {
  const { rows, flags } = await mock(page);
  rows.push(key());
  flags.failed = true;
  await page.addInitScript(() =>
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async () => {} },
    }),
  );
  await page.goto(path);
  await expect(page.getByText(/Inventory unavailable/)).toBeVisible();
  await expect(page.getByText("No personal keys yet")).toHaveCount(0);
  flags.failed = false;
  await page.getByText("Retry", { exact: true }).click();
  await page.locator("article").getByText("Revoke").click();
  await page.getByText("Cancel").click();
  await expect(page.locator("article").getByText("Revoke")).toBeFocused();
  await page.route("**/browser/key-create", (r) =>
    r.fulfill({ status: 409, json: { error: { code: "key_limit" } } }),
  );
  await create(page);
  await expect(page.getByText(/Capacity changed/)).toBeVisible();
  await page.getByText("Integration guide").click();
  await page
    .locator("section")
    .first()
    .getByText("Copy", { exact: true })
    .click();
  await expect(page.getByText("Copied", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Python", exact: true }).click();
  await expect(page.locator("section pre").first()).toContainText(
    "http.client",
  );
  await page.evaluate(() => (document.body.style.zoom = "200%"));
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});
test("late issue is discarded after account switch, logout removes reveal", async ({
  page,
}) => {
  const { data, sentinel } = await mock(page);
  await page.goto(path);
  let hold!: () => void;
  const release = new Promise<void>((resolve) => {
    hold = resolve;
  });
  await page.route("**/browser/key-create", async (r) => {
    await release;
    await r.fulfill({ json: { id: randomUUID(), secret: sentinel } });
  });
  const req = page.waitForRequest("**/browser/key-create");
  await create(page);
  await req;
  data.me = {
    ...(data.me as object),
    id: randomUUID(),
    display_name: "Different",
  };
  hold();
  await expect(page.getByText("Different")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.unroute("**/browser/key-create");
  await create(page);
  await expect(page.getByText("Save your secret once")).toBeVisible();
  await page.route("**/browser/me", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.evaluate(() =>
    new BroadcastChannel("ownio.access").postMessage("changed"),
  );
  await expect(page.locator("#username")).toBeVisible();
  await page.goBack();
  expect((await page.content()).includes(sentinel)).toBe(false);
});
