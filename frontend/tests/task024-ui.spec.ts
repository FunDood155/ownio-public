import { test, expect, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { fixture } from "./fixtures";
import type { Live, LiveServer } from "../src/management/contracts";
const id = () => randomUUID(),
  stamp = () => new Date().toISOString();
const fixtureCredential = "SYNTHETIC-ONE-TIME-PLACEHOLDER";
async function mock(
  page: Page,
  role: "contributor" | "owner" | "developer" | "delegate" = "contributor",
) {
  const base = await fixture(page);
  const user = {
    ...(base.me as { id: string }),
    role: role === "owner" ? "owner" : "developer",
    is_contributor: role === "contributor",
    is_admin: role === "delegate",
    permissions: role === "delegate" ? ["servers.view_shared"] : [],
    status: "active",
  };
  base.me = user;
  const serverA = id(),
    serverB = id(),
    serverC = id(),
    privateConfig = id(),
    globalConfig = id(),
    thirdConfig = id(),
    enrollment = id(),
    incident = id(),
    restriction = id(),
    operation = id();
  const digest = "sha256:" + "a".repeat(64);
  const configs = [
    {
      id: privateConfig,
      model_id: "qwen3.5-2b",
      private_owner: user.id,
      approval_state: "pending",
    },
    {
      id: globalConfig,
      model_id: "qwen3.5-2b",
      private_owner: null,
      approval_state: "approved",
    },
    {
      id: thirdConfig,
      model_id: "long-model-" + "abcdefghij".repeat(8),
      private_owner: null,
      approval_state: "approved",
    },
  ].map((c) => ({
    ...c,
    artifact_digest: digest,
    runtime_tag: c.model_id,
    model_version: "fixture",
    quantization: "Q4_K_M",
    parameter_count: 2000000000,
    supports_thinking: false,
    capabilities: ["chat"],
    context_limit: 4096,
    output_limit: 512,
    license_identifier: "Apache-2.0",
    license_reference: "https://example.invalid/license",
    publication_eligible: c.private_owner === null,
  }));
  const inventory = configs.slice(0, 2).map((c) => ({
    configuration_id: c.id,
    model_id: c.model_id,
    runtime_tag: c.runtime_tag,
    personal_enabled: true,
    share_preference: c.private_owner === null,
    connected: true,
    reachable: true,
    installed: true,
    loaded: false,
    ready: true,
  }));
  const servers: LiveServer[] = [
    {
      id: serverA,
      label: "Fixture machine",
      sharing_mode: "shared",
      own: true,
      hardware: { cpu: "Fixture processor", ram_mib: 16000, os: "Linux" },
      state: "enabled",
      approval_state: "approved",
      provisioning_state: "ready",
      connected: true,
      reachable: true,
      idle: true,
      assigned: false,
      runtime_status: "running",
      inventory: inventory.map((i) => ({ ...i, available: true })),
      resources: {
        stale: false,
        sampled_at: Math.floor(Date.now() / 1000),
        age_s: 1,
        cpu_percent: 13.2,
        cpu_count: 8,
        ram_total: 17179869184,
        ram_used: 4294967296,
        disk_total: 107374182400,
        disk_used: 21474836480,
      },
    },
    {
      id: serverB,
      label: "Fixture machine",
      sharing_mode: "private",
      own: true,
      hardware: null,
      state: "disabled",
      approval_state: "approved",
      provisioning_state: "provisioning",
      connected: false,
      reachable: false,
      idle: false,
      assigned: false,
      runtime_status: "unknown",
      inventory: [],
      resources: { stale: true, cpu_percent: 87.3 },
    },
    {
      id: serverC,
      label: "Busy fixture",
      sharing_mode: "shared",
      own: true,
      hardware: { os: "Windows" },
      state: "enabled",
      approval_state: "approved",
      provisioning_state: "ready",
      connected: true,
      reachable: true,
      idle: false,
      assigned: true,
      runtime_status: "running",
      inventory: [],
    },
  ];
  const notice = {
    id: id(),
    event_type: "model.approve",
    created_at: stamp(),
    read_at: null,
    incident_id: null,
  };
  const unknownNotice = {
    id: id(),
    event_type: "unknown.fixture",
    created_at: stamp(),
    read_at: stamp(),
    incident_id: null,
  };
  const snapshot: Live = {
    account: user.id,
    fleet: servers,
    incidents: [],
    notifications: [notice, unknownNotice],
    maintenance: {
      operating_mode: "normal",
      registration: true,
      paused: false,
    },
    requests: [],
    operations: [
      {
        id: operation,
        server_id: serverA,
        operation: "model.load",
        runtime_tag: "qwen3.5-2b",
        state: "uncertain",
        verified: null,
        ended_at: stamp(),
        failure_code: "fixture_uncertain",
      },
    ],
    restrictions: [
      {
        id: restriction,
        scope: "contributor_server",
        server_id: serverA,
        kind: "runtime_stop",
        activated_at: stamp(),
        health_verified_at: null,
      },
    ],
    audit: null,
    global_requests: null,
    analytics: null,
    queue: { waiting: 0, active: 0 },
  };
  const enrollments = [
    {
      id: enrollment,
      account: user.id,
      server_id: null,
      label: "Pending fixture",
      state: "issued",
      issued_at: stamp(),
      expires_at: new Date(Date.now() + 600000).toISOString(),
      consumed_at: null,
      reviewed_at: null,
      hardware: null,
      intended_models: null,
    },
  ];
  const reads: { op: string; body: Record<string, unknown> }[] = [];
  const key = id();
  const origin = "http://127.0.0.1:" + (process.env.OWNIO_UI_PORT ?? 8018);
  await page
    .context()
    .addCookies([{ name: "ownio_fixture", value: key, url: origin }]);
  async function publish(unavailable = false, reset = false) {
    const response = await page.request.post(origin + "/__fixture", {
      data: { snapshot, unavailable, reset },
    });
    expect(response.ok()).toBe(true);
  }
  await publish();
  let deny = false,
    failNotices = false;
  const activities = [
    {
      day: stamp().slice(0, 10),
      requests: 4,
      completed: 3,
      failed: 1,
      measured_tokens: 310,
      measured_samples: 3,
      charged: 410,
      avg_wall_s: 1.23456789,
      wall_samples: 3,
      avg_inference_s: 0.0054321,
      inference_samples: 2,
    },
    {
      day: new Date(Date.now() - 86400000).toISOString().slice(0, 10),
      requests: 1,
      completed: 1,
      failed: 0,
      measured_tokens: null,
      measured_samples: 0,
      charged: 50,
      avg_wall_s: null,
      wall_samples: 0,
      avg_inference_s: null,
      inference_samples: 0,
    },
  ];
  await page.route("**/account/browser/*", async (r) => {
    const op = r.request().url().split("/").pop()!,
      body = r.request().postDataJSON() ?? {};
    if (op === "events") return r.continue();
    reads.push({ op, body });
    if (deny) return r.fulfill({ status: 401, json: {} });
    const respond = (json: unknown) => r.fulfill({ json });
    if (op === "me") return respond(user);
    if (op === "configurations") return respond(configs);
    if (op === "enrollment-status") return respond(enrollments);
    if (op === "inventory")
      return respond(
        body.server === serverA
          ? [
              ...inventory,
              {
                configuration_id: null,
                runtime_tag: "unconfigured:latest",
                personal_enabled: false,
                share_preference: false,
                connected: true,
                reachable: true,
                installed: true,
                loaded: false,
                ready: false,
              },
            ]
          : [],
      );
    if (op === "fleet-activity")
      return respond(
        activities.map((a) => ({
          ...a,
          server_id: body.server,
          projection: body.view,
        })),
      );
    if (op === "enroll-issue")
      return respond({
        id: enrollment,
        token: fixtureCredential,
        expires_at: new Date(Date.now() + 900000).toISOString(),
      });
    if (op === "registry")
      return respond(
        ["provision", "rotate"].includes(String(body.operation))
          ? { secret: fixtureCredential, operation_id: id() }
          : { operation_id: id() },
      );
    if (op === "operation-preflight")
      return respond({
        disk_free: 5e9,
        memory_available: 4e9,
        disk_safe: true,
        memory_safe: true,
      });
    if (op === "operation-status" || op === "emergency-status")
      return respond({ state: "acknowledged", verified: false });
    if (op === "notification-page") {
      if (failNotices) return r.fulfill({ status: 503, json: {} });
      return respond({
        items: [{ ...notice, id: id(), event_type: "older.fixture" }],
        next: null,
      });
    }
    if (op === "notification-read") {
      const n = snapshot.notifications.find((e) => e.id === body.id);
      if (n) n.read_at = stamp();
      await publish();
      return respond({ ok: true });
    }
    if (
      [
        "operation-submit",
        "operation-cancel",
        "operation-reconcile",
        "restriction-activate",
        "restriction-release",
        "emergency-submit",
        "incident-resolve",
      ].includes(op)
    )
      return respond({ accepted: true, id: body.id });
    if (op === "restriction-health") return respond({ verified: true });
    return respond(base[op] ?? { ok: true });
  });
  return {
    base,
    user,
    serverA,
    serverB,
    serverC,
    privateConfig,
    globalConfig,
    thirdConfig,
    configs,
    inventory,
    activities,
    servers,
    snapshot,
    reads,
    enrollment,
    restriction,
    operation,
    incident,
    enrollments,
    notice,
    unknownNotice,
    publish,
    deny: () => {
      deny = true;
    },
    failNotices: () => {
      failNotices = true;
    },
  };
}
async function go(page: Page, path: string) {
  await page.goto(path);
  await expect(page.getByText("Live snapshots", { exact: true })).toBeVisible({
    timeout: 15000,
  });
}
async function confirm(page: Page, button: ReturnType<Page["getByRole"]>) {
  await button.click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Confirm", exact: true })
    .click();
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
        process.env.OWNIO_EVIDENCE + `/task024-${name}-${width}-${theme}.png`,
      fullPage: true,
    });
}
for (const [width, height] of [
  [1920, 1080],
  [1366, 768],
  [960, 768],
  [390, 844],
]) {
  test("contributor visual matrix " + width, async ({ page }) => {
    test.setTimeout(160000);
    const m = await mock(page);
    await page.setViewportSize({ width, height });
    await page.goto("/about");
    for (const theme of ["graphite", "porcelain"]) {
      await page.evaluate((t) => localStorage.setItem("ownio.theme", t), theme);
      await go(page, "/console/servers");
      await expect(page.locator(".machine-card")).toHaveCount(3);
      await expect(page.locator(".enrollment-form")).toHaveCount(0);
      await expect(page.locator(".machine-card").nth(1)).toContainText(
        "Offline",
      );
      await shot(page, "servers", width, theme);
      await page.getByRole("button", { name: "Enroll machine" }).click();
      await shot(page, "enrollment", width, theme);
      await go(page, "/console/model-management");
      await expect(page.locator(".configuration-card")).toHaveCount(3);
      const cols = await page
        .locator(".configuration-grid")
        .evaluate(
          (e) => getComputedStyle(e).gridTemplateColumns.split(" ").length,
        );
      expect(cols).toBe(width >= 1366 ? 3 : width >= 960 ? 2 : 1);
      await shot(page, "models", width, theme);
      await page
        .getByRole("combobox", { name: "Machine", exact: true })
        .selectOption(m.serverA);
      await expect(page.getByText("unconfigured:latest")).toBeVisible();
      await page
        .locator(".configuration-card")
        .first()
        .getByText("Configuration details", { exact: true })
        .click();
      await shot(page, "models-selected", width, theme);
      await go(page, "/console/performance");
      await page
        .getByRole("combobox", { name: "Machine", exact: true })
        .selectOption(m.serverA);
      await expect(page.getByText("13.2%", { exact: true })).toBeVisible();
      await expect(page.locator(".activity-table")).toHaveCount(2);
      const dimensions = await page
        .locator(".activity-panel")
        .evaluate((panel) => ({
          panel: panel.getBoundingClientRect().width,
          container: panel
            .closest(".contributor-console")!
            .getBoundingClientRect().width,
          tables: Array.from(panel.querySelectorAll(".activity-table")).map(
            (table) => ({
              available: table.clientWidth,
              content: table.scrollWidth,
            }),
          ),
        }));
      expect(dimensions.panel).toBeGreaterThanOrEqual(dimensions.container - 2);
      if (width >= 1366)
        for (const table of dimensions.tables)
          expect(table.content).toBeLessThanOrEqual(table.available + 1);
      await shot(page, "performance", width, theme);
      await go(page, "/console/server-settings");
      await page
        .getByRole("combobox", { name: "Machine", exact: true })
        .selectOption(m.serverA);
      await expect(
        page.getByRole("heading", { name: "Participation", exact: true }),
      ).toBeVisible();
      await shot(page, "settings", width, theme);
      await go(page, "/console/notifications");
      await expect(
        page.getByText("Model approved", { exact: true }),
      ).toBeVisible();
      await shot(page, "notifications", width, theme);
    }
  });
}
test("enrollment, registry exact targets, one-time secret and disconnect fence", async ({
  page,
  context,
}) => {
  const m = await mock(page);
  await go(page, "/console/servers");
  await page.getByRole("button", { name: "Enroll machine" }).click();
  await page.getByLabel("Machine name").fill("Synthetic new machine");
  await page
    .getByRole("button", { name: "Issue enrollment credential" })
    .click();
  await expect(
    page.getByText(fixtureCredential, { exact: true }),
  ).toBeVisible();
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page
    .getByRole("button", { name: "Copy credential", exact: true })
    .click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    fixtureCredential,
  );
  await page.getByRole("button", { name: "Hide permanently" }).click();
  await expect(page.getByText(fixtureCredential, { exact: true })).toHaveCount(
    0,
  );
  await confirm(page, page.getByRole("button", { name: "Cancel enrollment" }));
  await expect
    .poll(() => m.reads.find((r) => r.op === "enroll-cancel")?.body.id)
    .toBe(m.enrollment);
  const card = page.locator(".machine-card").first();
  await card.getByText("Registration actions", { exact: true }).click();
  await confirm(
    page,
    card.getByRole("button", { name: "Rotate", exact: true }),
  );
  await expect(
    page.getByText(fixtureCredential, { exact: true }),
  ).toBeVisible();
  expect(m.reads.find((r) => r.op === "registry")?.body).toEqual({
    server: m.serverA,
    operation: "rotate",
  });
  await m.publish(true);
  await expect(page.getByText(/Live data unavailable/)).toBeVisible();
  await expect(page.getByText(fixtureCredential, { exact: true })).toHaveCount(
    0,
  );
  await expect(page.locator(".machine-card")).toHaveCount(0);
  await m.publish(false);
  await expect(page.locator(".machine-card")).toHaveCount(3, {
    timeout: 20000,
  });
  await expect(page.getByText(fixtureCredential, { exact: true })).toHaveCount(
    0,
  );
});
test("distinct configurations, scoped policy and download exact operation", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/model-management");
  await expect(page.locator(".configuration-card")).toHaveCount(3);
  await page.getByLabel("Search registered configurations").fill("qwen3.5-2b");
  await expect(page.locator(".configuration-card")).toHaveCount(2);
  const personal = page.locator(".configuration-card").first(),
    global = page.locator(".configuration-card").nth(1);
  await expect(personal).toContainText("Personal configuration");
  await expect(global).toContainText("Approved global configuration");
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await expect(page.getByText("unconfigured:latest")).toBeVisible();
  await personal.getByText(/Manage on Fixture machine/).click();
  await expect(
    personal.getByRole("button", { name: /shared preference/ }),
  ).toHaveCount(0);
  await global.getByText(/Manage on Fixture machine/).click();
  await confirm(
    page,
    global.getByRole("button", { name: "Remove shared preference" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "model-policy")?.body)
    .toEqual({
      server: m.serverA,
      configuration: m.globalConfig,
      personal: true,
      shared: false,
    });
  await confirm(
    page,
    personal.getByRole("button", { name: "Request shared approval" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "model-submit")?.body.id)
    .toBe(m.privateConfig);
  await page.getByText("Download model", { exact: true }).click();
  await page.getByLabel("Runtime tag", { exact: true }).fill("synthetic:tag");
  await page.getByLabel("Expected bytes").fill("4096");
  await page
    .getByRole("button", { name: "Check hardware requirements" })
    .click();
  await confirm(page, page.getByRole("button", { name: "Confirm download" }));
  await expect
    .poll(() => m.reads.find((r) => r.op === "operation-submit")?.body)
    .toMatchObject({
      server: m.serverA,
      operation: "model.download",
      runtime_tag: "synthetic:tag",
      expected_bytes: 4096,
      confirmed: true,
    });
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverB);
  await page.getByText("Download model", { exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Check hardware requirements" }),
  ).toBeDisabled();
});
test("performance uses exact own-machine scope, freshness and latency precision", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/performance");
  await expect(page.getByText(/Select a machine to view/)).toBeVisible();
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await expect(page.getByText("13.2%", { exact: true })).toBeVisible();
  await expect(page.locator(".activity-table")).toHaveCount(2);
  await expect(page.getByText("1.23", { exact: true })).toHaveAttribute(
    "title",
    "1.23456789",
  );
  await page.getByLabel("Exact model").fill("qwen3.5-2b");
  await page.getByRole("button", { name: "Apply model" }).click();
  await expect
    .poll(() => m.reads.filter((r) => r.op === "fleet-activity").at(-1)?.body)
    .toMatchObject({ view: "own", server: m.serverA, model: "qwen3.5-2b" });
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverB);
  await expect(page.getByText(/samples stale or unverified/)).toBeVisible();
  await expect(page.getByText("87.3%", { exact: true })).toHaveCount(0);
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverC);
  await expect(page.getByText(/not sampled or not reported/)).toBeVisible();
});
test("server settings exact target confirmations, separate emergency scope and unavailable runtime", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/server-settings");
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await page
    .getByRole("combobox", { name: "Mode", exact: true })
    .selectOption("private");
  await page
    .getByRole("combobox", { name: "Desired participation", exact: true })
    .selectOption("draining");
  await page
    .getByRole("combobox", { name: "Local opt-in preference", exact: true })
    .selectOption("no");
  await confirm(
    page,
    page.getByRole("button", { name: "Apply participation settings" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "server-preference")?.body)
    .toEqual({
      server: m.serverA,
      mode: "private",
      desired: "draining",
      local_opt_in: false,
    });
  await confirm(
    page,
    page
      .locator(".routine-grid")
      .getByRole("button", { name: "runtime stop", exact: true }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "operation-submit")?.body)
    .toMatchObject({
      server: m.serverA,
      operation: "runtime.stop",
      confirmed: true,
    });
  await expect(
    page.getByRole("button", { name: "Activate restriction" }),
  ).toBeDisabled();
  await page
    .getByRole("combobox", { name: "Emergency machine", exact: true })
    .selectOption(m.serverA);
  await page
    .getByRole("combobox", { name: "Restriction", exact: true })
    .selectOption("local_suspend");
  await confirm(
    page,
    page.getByRole("button", { name: "Activate restriction" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "restriction-activate")?.body)
    .toMatchObject({
      server: m.serverA,
      scope: "contributor_server",
      kind: "local_suspend",
    });
  await expect(
    page.getByRole("button", { name: "Release restriction" }),
  ).toBeDisabled();
  await page
    .getByRole("combobox", {
      name: "Associated restriction (when required)",
      exact: true,
    })
    .selectOption(m.restriction);
  await confirm(
    page,
    page.getByRole("button", { name: "cancel queued", exact: true }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "emergency-submit")?.body)
    .toMatchObject({
      server: m.serverA,
      scope: "contributor_server",
      kind: "cancel_queued",
      restriction: m.restriction,
    });
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverB);
  await expect(
    page
      .locator(".routine-grid")
      .getByRole("button", { name: "runtime stop", exact: true }),
  ).toBeDisabled();
});
test("notifications read is not resolution, unknown event and cursor navigation", async ({
  page,
}) => {
  const m = await mock(page);
  m.snapshot.incidents = [
    {
      id: m.incident,
      server_id: m.serverB,
      state: "suppressed",
      outcome: "fixture",
      detected_at: stamp(),
    },
  ];
  m.snapshot.notifications = Array.from({ length: 100 }, (_, i) =>
    i === 0
      ? m.notice
      : i === 1
        ? m.unknownNotice
        : { ...m.unknownNotice, id: id(), event_type: "fixture." + i },
  );
  await m.publish();
  await go(page, "/console/notifications");
  await expect(page.getByText("Model approved", { exact: true })).toBeVisible();
  await expect(
    page.getByText("unknown.fixture", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Verify manual recovery" }),
  ).toBeDisabled();
  await page.getByRole("button", { name: "Mark as read" }).click();
  await expect
    .poll(() => m.reads.find((r) => r.op === "notification-read")?.body.id)
    .toBe(m.notice.id);
  await expect(page.locator(".incident-row")).toHaveCount(1);
  expect(m.reads.some((r) => r.op === "incident-resolve")).toBe(false);
  await page.getByRole("button", { name: "Older", exact: true }).click();
  await expect(page.getByText("older.fixture", { exact: true })).toBeVisible();
  await expect
    .poll(() => m.reads.find((r) => r.op === "notification-page")?.body.cursor)
    .toBe(
      String(m.snapshot.notifications.at(-1)?.created_at) +
        "|" +
        String(m.snapshot.notifications.at(-1)?.id),
    );
  await page.getByRole("button", { name: "Newer", exact: true }).click();
  await expect(page.getByText("Model approved", { exact: true })).toBeVisible();
});
test("developer contributor route denied", async ({ page }) => {
  const m = await mock(page, "developer");
  await page.goto("/console/servers");
  await expect(
    page.getByRole("heading", { name: "Access denied" }),
  ).toBeVisible();
  expect(m.reads.some((r) => r.op === "enrollment-status")).toBe(false);
});

test("owner private spectator remains aggregate-only", async ({ page }) => {
  const m = await mock(page, "owner");
  m.snapshot.fleet = [
    {
      id: m.serverB,
      label: "Spectator fixture",
      own: false,
      sharing_mode: "private",
      hardware: { os: "Linux" },
      serving_models: ["fixture-model"],
    },
  ];
  await m.publish();
  await page.goto("/admin/private");
  await expect(
    page.getByText("Spectator fixture", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Serving models: fixture-model")).toBeVisible();
  await expect(page.getByLabel("Exact model")).toHaveCount(0);
  await expect(page.getByLabel("Source", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Measured tokens", { exact: true })).toHaveCount(
    0,
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "fleet-activity")?.body)
    .toMatchObject({ view: "private", server: m.serverB });
  expect(
    m.reads.find((r) => r.op === "fleet-activity")?.body,
  ).not.toHaveProperty("model");
});
test("role change and machine removal cancel an open destructive confirmation", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/servers");
  const card = page.locator(".machine-card").first();
  await card.getByText("Registration actions", { exact: true }).click();
  await card.getByRole("button", { name: "Deregister", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  m.snapshot.fleet = m.snapshot.fleet.filter((s) => s.id !== m.serverA);
  await m.publish();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator(".machine-card")).toHaveCount(2);
  expect(m.reads.some((r) => r.op === "registry")).toBe(false);
  m.user.is_contributor = false;
  await m.publish();
  await expect(
    page.getByRole("heading", { name: "Access denied" }),
  ).toBeVisible({ timeout: 15000 });
});
test("registry lifecycle exact targets and enrollment closure discard credentials", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/servers");
  const first = page.locator(".machine-card").first(),
    second = page.locator(".machine-card").nth(1);
  await second.getByText("Registration actions", { exact: true }).click();
  for (const operation of ["Provision", "Reconcile"]) {
    await confirm(
      page,
      second.getByRole("button", { name: operation, exact: true }),
    );
    await expect
      .poll(() => m.reads.filter((r) => r.op === "registry").at(-1)?.body)
      .toEqual({ server: m.serverB, operation: operation.toLowerCase() });
    if (operation === "Provision") {
      await expect(
        second.getByText(fixtureCredential, { exact: true }),
      ).toBeVisible();
      await second.getByRole("button", { name: "Hide permanently" }).click();
    } else
      await expect(
        second.getByText(fixtureCredential, { exact: true }),
      ).toHaveCount(0);
  }
  await first.getByText("Registration actions", { exact: true }).click();
  for (const operation of ["Revoke", "Deregister"]) {
    await confirm(
      page,
      first.getByRole("button", { name: operation, exact: true }),
    );
    await expect
      .poll(() => m.reads.filter((r) => r.op === "registry").at(-1)?.body)
      .toEqual({ server: m.serverA, operation: operation.toLowerCase() });
    await expect(
      first.getByText(fixtureCredential, { exact: true }),
    ).toHaveCount(0);
  }
  await page.getByRole("button", { name: "Enroll machine" }).click();
  await page.getByLabel("Machine name").fill("Synthetic enrollment");
  await page
    .getByRole("button", { name: "Issue enrollment credential" })
    .click();
  await expect(
    page.getByText(fixtureCredential, { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Close enrollment" }).click();
  await page.getByRole("button", { name: "Enroll machine" }).click();
  await expect(page.getByText(fixtureCredential, { exact: true })).toHaveCount(
    0,
  );
});

test("registration and exact installed model commands, operation lookup and reconciliation", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/model-management");
  await page
    .getByText("Register personal model configuration", { exact: true })
    .click();
  const fields = {
    "Model alias": "fixture-new",
    "Exact runtime tag": "fixture:new",
    "Verified sha256 digest": "sha256:" + "b".repeat(64),
    "Model version": "synthetic",
    Quantization: "Q4_K_M",
    "License identifier": "Apache-2.0",
    "HTTPS license reference": "https://example.invalid/license",
    "Parameter count": "1000000000",
    "Context limit": "2048",
    "Output limit": "256",
  };
  for (const [label, value] of Object.entries(fields))
    await page.getByLabel(label, { exact: true }).fill(value);
  await page.getByLabel("Streaming supported").check();
  await page
    .getByRole("button", { name: "Register configuration", exact: true })
    .click();
  await expect
    .poll(() => m.reads.find((r) => r.op === "model-create")?.body)
    .toMatchObject({
      personal: true,
      alias: "fixture-new",
      runtime_tag: "fixture:new",
      artifact_digest: fields["Verified sha256 digest"],
      parameter_count: 1000000000,
      context_limit: 2048,
      output_limit: 256,
      capabilities: ["chat", "streaming"],
    });
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await expect(page.getByText("unconfigured:latest")).toBeVisible();
  const card = page.locator(".configuration-card").nth(1);
  await card.getByText(/Manage on Fixture machine/).click();
  await expect(
    card.getByRole("button", { name: "model unload", exact: true }),
  ).toBeDisabled();
  for (const action of ["load", "delete"]) {
    await confirm(
      page,
      card.getByRole("button", { name: "model " + action, exact: true }),
    );
    await expect
      .poll(
        () => m.reads.filter((r) => r.op === "operation-submit").at(-1)?.body,
      )
      .toMatchObject({
        server: m.serverA,
        operation: "model." + action,
        configuration: m.globalConfig,
        runtime_tag: m.configs[1].runtime_tag,
        artifact_digest: m.configs[1].artifact_digest,
        confirmed: true,
      });
  }
  const panel = page.locator(".operation-panel");
  await confirm(
    page,
    panel.getByRole("button", { name: "Reconcile operation" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "operation-reconcile")?.body)
    .toEqual({ id: m.operation, confirmed: true });
  await panel.getByText("Look up an exact operation ID").click();
  await panel
    .getByLabel("Exact operation ID", { exact: true })
    .fill(m.operation);
  await panel.getByRole("button", { name: "Check operation status" }).click();
  await expect
    .poll(() => m.reads.find((r) => r.op === "operation-status")?.body)
    .toEqual({ id: m.operation });
  const queued = id();
  m.snapshot.operations.push({
    id: queued,
    server_id: m.serverA,
    operation: "model.download",
    state: "queued",
    verified: null,
    ended_at: null,
  });
  await m.publish();
  await confirm(
    page,
    panel.getByRole("button", { name: "Request cancellation" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "operation-cancel")?.body)
    .toEqual({ id: queued });
  const submitted = m.reads.filter((r) => r.op === "operation-submit").length;
  await page
    .getByRole("link", { name: "Server settings", exact: true })
    .click();
  await page
    .getByRole("link", { name: "Model management", exact: true })
    .click();
  await expect(page.locator(".operation-panel")).toBeVisible();
  expect(m.reads.filter((r) => r.op === "operation-submit")).toHaveLength(
    submitted,
  );
});

test("restriction health, explicit release and exact command status", async ({
  page,
}) => {
  const m = await mock(page);
  await go(page, "/console/server-settings");
  await page
    .getByRole("combobox", { name: "Emergency machine", exact: true })
    .selectOption(m.serverA);
  await expect(
    page.getByRole("button", { name: "Release restriction" }),
  ).toBeDisabled();
  await confirm(
    page,
    page.getByRole("button", { name: "Verify restriction health" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "restriction-health")?.body)
    .toEqual({ id: m.restriction });
  await expect(
    page.getByRole("button", { name: "Release restriction" }),
  ).toBeDisabled();
  m.snapshot.restrictions[0].health_verified_at = stamp();
  await m.publish();
  await confirm(
    page,
    page.getByRole("button", { name: "Release restriction" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "restriction-release")?.body)
    .toEqual({ id: m.restriction, confirmed: true });
  const command = id();
  await page
    .getByText("Emergency command status lookup", { exact: true })
    .click();
  await page.getByLabel("Emergency command ID").fill(command);
  await page.getByRole("button", { name: "Check status", exact: true }).click();
  await expect
    .poll(() => m.reads.find((r) => r.op === "emergency-status")?.body)
    .toEqual({ id: command });
});

test("empty notices, critical modal dismissal and explicit recovery verification", async ({
  page,
}) => {
  const m = await mock(page);
  m.snapshot.notifications = [];
  await m.publish();
  await go(page, "/console/notifications");
  await expect(
    page.getByText("No notifications in the current view."),
  ).toBeVisible();
  await expect(
    page.getByText("No unresolved recovery incidents reported."),
  ).toBeVisible();
  m.snapshot.incidents = [
    {
      id: m.incident,
      server_id: m.serverA,
      state: "critical",
      outcome: "fixture",
      detected_at: stamp(),
    },
  ];
  await m.publish();
  await expect(page.getByRole("dialog")).toContainText(
    "Critical Ollama recovery failure",
  );
  await page.getByRole("button", { name: "Dismiss for this session" }).click();
  await expect(page.locator(".incident-row")).toHaveCount(1);
  expect(m.reads.some((r) => r.op === "incident-resolve")).toBe(false);
  await confirm(
    page,
    page.getByRole("button", { name: "Verify manual recovery" }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "incident-resolve")?.body)
    .toEqual({ id: m.incident, confirmed: true });
});

test("empty machines, expired enrollment, keyboard navigation and empty activity", async ({
  page,
}) => {
  const m = await mock(page);
  m.snapshot.fleet = [];
  m.enrollments[0].expires_at = new Date(Date.now() - 60000).toISOString();
  m.activities.splice(0);
  await m.publish();
  await go(page, "/console/servers");
  await expect(page.getByText(/No enrolled machines/)).toBeVisible();
  await expect(page.getByText("Expired", { exact: true })).toBeVisible();
  await expect(page.getByText("No pending enrollments.")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  const menu = page.getByRole("button", { name: "Open navigation" });
  await menu.focus();
  await page.keyboard.press("Enter");
  const drawer = page.getByRole("dialog", { name: "Navigation" });
  await expect(drawer).toBeVisible();
  const current = drawer.getByRole("link", { name: "My servers", exact: true });
  await expect(current).toHaveAttribute("aria-current", "page");
  await expect(current.locator("svg")).toHaveCount(1);
  const performance = drawer.getByRole("link", {
    name: "Performance",
    exact: true,
  });
  await performance.focus();
  await page.keyboard.press("Enter");
  await expect(
    page.getByRole("heading", { name: "Performance", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("No machines enrolled.", { exact: true }),
  ).toBeVisible();
  m.snapshot.fleet = m.servers;
  await m.publish();
  await expect(page.getByText(/Select a machine to view/)).toBeVisible();
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await expect(
    page
      .getByText(/No recorded aggregate rows in the current projection/)
      .first(),
  ).toBeVisible();
});

test("delegated infrastructure viewer cannot control shared machines or view private spectator", async ({
  page,
}) => {
  const m = await mock(page, "delegate");
  m.snapshot.fleet = [
    { ...m.servers[0], own: false, label: "Shared viewer fixture" },
  ];
  await m.publish();
  await page.goto("/admin/infrastructure");
  await expect(
    page.getByText("Shared viewer fixture", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Drain shared", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Disable shared", exact: true }),
  ).toHaveCount(0);
  await page.goto("/admin/private");
  await expect(
    page.getByRole("heading", { name: "Access denied" }),
  ).toBeVisible();
  expect(m.reads.some((r) => r.op === "shared-control")).toBe(false);
});

test("loaded artifact unload, busy runtime and exact assigned cancellation if projected", async ({
  page,
}) => {
  const m = await mock(page);
  m.inventory[1].loaded = true;
  const job = id();
  m.snapshot.requests = [{ id: job, server_id: m.serverC, outcome: "running" }];
  await m.publish();
  await go(page, "/console/model-management");
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await expect(page.getByText("unconfigured:latest")).toBeVisible();
  const card = page.locator(".configuration-card").nth(1);
  await card.getByText(/Manage on Fixture machine/).click();
  await expect(
    card.getByRole("button", { name: "model load", exact: true }),
  ).toBeDisabled();
  await confirm(
    page,
    card.getByRole("button", { name: "model unload", exact: true }),
  );
  await expect
    .poll(() => m.reads.find((r) => r.op === "operation-submit")?.body)
    .toMatchObject({
      server: m.serverA,
      operation: "model.unload",
      configuration: m.globalConfig,
      runtime_tag: m.configs[1].runtime_tag,
      artifact_digest: m.configs[1].artifact_digest,
      confirmed: true,
    });
  await go(page, "/console/server-settings");
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverC);
  await expect(
    page.getByRole("button", { name: "runtime stop", exact: true }),
  ).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "runtime restart", exact: true }),
  ).toBeDisabled();
  await confirm(
    page,
    page.getByRole("button", { name: "inference cancel", exact: true }),
  );
  await expect
    .poll(() => m.reads.filter((r) => r.op === "operation-submit").at(-1)?.body)
    .toMatchObject({
      server: m.serverC,
      operation: "inference.cancel",
      job,
      confirmed: true,
    });
  await page
    .getByRole("combobox", { name: "Machine", exact: true })
    .selectOption(m.serverA);
  await expect(
    page.getByRole("button", { name: "inference cancel", exact: true }),
  ).toHaveCount(0);
});

test("notification page error is not an empty view and reconnect clears rows", async ({
  page,
}) => {
  const m = await mock(page);
  m.snapshot.notifications = Array.from({ length: 100 }, () => ({
    ...m.unknownNotice,
    id: id(),
  }));
  await m.publish();
  await go(page, "/console/notifications");
  await expect(page.getByText("unknown.fixture", { exact: true })).toHaveCount(
    100,
  );
  m.failNotices();
  await page.getByRole("button", { name: "Older", exact: true }).click();
  await expect(page.getByRole("alert").first()).toBeVisible({ timeout: 15000 });
  await expect(
    page.getByText("No notifications in the current view."),
  ).toHaveCount(0);
  await m.publish(true);
  await expect(page.getByText(/Live data unavailable/)).toBeVisible();
  await expect(page.getByText("unknown.fixture", { exact: true })).toHaveCount(
    0,
  );
});
