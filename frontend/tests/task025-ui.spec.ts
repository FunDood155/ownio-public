import { test, expect, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { fixture } from "./fixtures";
import type { Live, LiveServer } from "../src/management/contracts";
const id = () => randomUUID(),
  stamp = () => new Date().toISOString();
const fixtureCredential = "SYNTHETIC-ONE-TIME-PLACEHOLDER";
async function mock(
  page: Page,
  role: "contributor" | "owner" | "developer" | "delegate" = "owner",
  grants: string[] = [],
) {
  const base = await fixture(page);
  const user = {
    ...(base.me as { id: string }),
    role: role === "owner" ? "owner" : "developer",
    is_contributor: role === "contributor" || role === "owner",
    is_admin: role === "delegate",
    permissions: role === "delegate" ? grants : [],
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
      label: "Long-machine-" + "abcdefghij".repeat(8),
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
  const enrollments: {
    id: string;
    account: string;
    server_id: string | null;
    label: string;
    state: string;
    issued_at: string;
    expires_at: string;
    consumed_at: string | null;
    reviewed_at: string | null;
    hardware: Record<string, string> | null;
    intended_models: string[] | null;
  }[] = [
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
  const target = id(),
    peer = id(),
    pending = id(),
    deleting = id();
  const accounts = [
    { ...user, username: "fixture-owner", display_name: "Fixture Owner" },
    {
      id: target,
      username: "duplicate.fixture",
      display_name: "Synthetic Account",
      role: "developer",
      status: "active",
      is_admin: false,
      is_contributor: true,
      permissions: [],
    },
    {
      id: peer,
      username: "duplicate.fixture",
      display_name: "Synthetic Admin",
      role: "developer",
      status: "active",
      is_admin: true,
      is_contributor: false,
      permissions: ["accounts.view"],
    },
    {
      id: pending,
      username: "long-name-" + "abcdefghij".repeat(6),
      display_name: "Pending registration",
      role: "developer",
      status: "pending",
      is_admin: false,
      is_contributor: false,
      permissions: [],
    },
    {
      id: deleting,
      username: "delete.fixture",
      display_name: "Deleting account",
      role: "developer",
      status: "deleting",
      is_admin: false,
      is_contributor: false,
      permissions: [],
    },
  ];
  const apps = [
    {
      account: pending,
      username: "pending.fixture",
      status: "pending",
      updated: stamp(),
    },
    {
      account: target,
      username: "duplicate.fixture",
      status: "approved",
      updated: stamp(),
    },
    {
      account: peer,
      username: "rejected.fixture",
      status: "rejected",
      updated: stamp(),
    },
  ];
  const spectator = id();
  servers.push({
    id: spectator,
    label: "Private spectator fixture",
    sharing_mode: "private",
    own: false,
    hardware: { cpu: "Spectator CPU", ram_mib: 8000 },
    serving_models: ["spectator-model"],
  });
  const requestRows = Array.from({ length: 63 }, (_, i) => ({
    id: id(),
    account: target,
    server_id: serverA,
    admitted: new Date(Date.now() - i * 60000).toISOString(),
    model: "fixture-request-" + String(i + 1).padStart(2, "0"),
    outcome: i % 4 ? "completed" : "failed",
    charged: 410,
    measured_tokens: i % 4 ? 310 : null,
    prompt_tokens: i % 4 ? 100 : null,
    completion_tokens: i % 4 ? 210 : null,
    provenance: i % 4 ? "runtime" : null,
  }));
  const auditRows = Array.from({ length: 113 }, (_, i) => ({
    id: 1000 - i,
    at: new Date(Date.now() - i * 60000).toISOString(),
    action: i % 2 ? "account.approve" : "fixture.unknown",
    actor: user.id,
    target_uuid: target,
    target_kind: "account",
    result: "success",
    event_stage: "completed",
    visibility: "shared",
  }));
  snapshot.global_requests =
    role === "owner" || grants.includes("requests.view_global")
      ? requestRows.slice(0, 50)
      : null;
  snapshot.audit =
    role === "owner" || grants.includes("audit.view")
      ? auditRows.slice(0, 100)
      : null;
  if (role !== "owner" && !grants.includes("servers.view_shared"))
    snapshot.fleet = [];
  enrollments.push({
    ...enrollments[0],
    id: id(),
    account: target,
    label: "Registered fixture",
    state: "registered",
    hardware: null,
    intended_models: ["fixture-model"],
  });
  const publication = id();
  const reviews = [
    {
      id: publication,
      account: target,
      private_configuration: privateConfig,
      global_configuration: null,
      configuration: configs[0],
      state: "pending",
      created_at: stamp(),
      reviewed_at: null,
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
    failNotices = false,
    failHistory = false;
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
    if (op === "accounts")
      return respond(
        accounts.slice(Number(body.offset ?? 0), Number(body.offset ?? 0) + 50),
      );
    if (op === "applications")
      return respond(
        apps.slice(Number(body.offset ?? 0), Number(body.offset ?? 0) + 50),
      );
    if (op === "model-reviews") return respond(reviews);
    if (op === "global-history") {
      if (failHistory) return r.fulfill({ status: 503, json: {} });
      const start =
        requestRows.findIndex((x) => x.admitted + "|" + x.id === body.cursor) +
        1;
      const items = requestRows.slice(start, start + 50);
      return respond({
        items,
        next:
          start + 50 < requestRows.length
            ? items.at(-1)!.admitted + "|" + items.at(-1)!.id
            : null,
      });
    }
    if (op === "audit" && failHistory)
      return r.fulfill({ status: 503, json: {} });
    if (op === "audit")
      return respond(
        auditRows.filter((x) => x.id < Number(body.before_id)).slice(0, 100),
      );
    if (op === "quota-target")
      return respond([
        { account: body.id, rpm: 4, daily: null, tokens: 120000, keys: 5 },
      ]);
    if (op === "quota-usage")
      return respond({
        account: body.id,
        utc_day: stamp().slice(0, 10),
        rpm_used: 2,
        shared_rpm: 2,
        personal_rpm: null,
        daily_used: 15,
        charged_tokens: 410,
        measured_tokens: 310,
        measured_samples: 3,
        daily_limit: 100,
        token_limit: 120000,
        keys_used: 1,
        key_limit: 5,
        exempt_requests: 0,
        exempt_charged_tokens: 0,
        exempt_measured_tokens: null,
        exempt_measured_samples: 0,
        owner_exempt: false,
        personal_exempt: false,
      });
    if (op === "maintenance") return respond({ accepted: true });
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
          server_id: body.server ?? serverA,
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
    target,
    peer,
    pending,
    deleting,
    accounts,
    apps,
    reviews,
    publication,
    requestRows,
    auditRows,
    spectator,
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
    failHistory: () => {
      failHistory = true;
    },
    failNotices: () => {
      failNotices = true;
    },
  };
}
async function go(page: Page, path: string) {
  await page.goto(path);
  await expect(page.getByText("Live snapshots", { exact: true })).toBeVisible({
    timeout: 30000,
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
  if (process.env.OWNIO_EVIDENCE) {
    const path =
      process.env.OWNIO_EVIDENCE + `/task025-${name}-${width}-${theme}.png`;
    if (process.env.OWNIO_EVIDENCE_RESUME !== "1" || !existsSync(path))
      await page.screenshot({ path, fullPage: true, timeout: 60000 });
  }
}
const routes = [
  ["dashboard", "Administration"],
  ["users", "Users"],
  ["contributors", "Contributors"],
  ["infrastructure", "Shared infrastructure"],
  ["quotas", "Quota exceptions"],
  ["analytics", "Analytics"],
  ["requests", "Requests"],
  ["audit", "Audit"],
  ["administrators", "Administrators"],
  ["enrollments", "Hardware approvals"],
  ["catalog", "Model approvals"],
  ["private", "Private spectator"],
  ["platform", "Platform controls"],
] as const;
for (const [width, height] of [
  [1920, 1080],
  [1366, 768],
  [960, 768],
  [390, 844],
]) {
  test("admin responsive matrix " + width, async ({ page }) => {
    test.setTimeout(600000);
    const f = await mock(page);
    await page.setViewportSize({ width, height });
    await page.goto("/about");
    for (const theme of ["graphite", "porcelain"]) {
      await page.evaluate((t) => localStorage.setItem("ownio.theme", t), theme);
      for (const [path, title] of routes) {
        await go(page, path === "dashboard" ? "/admin/" : "/admin/" + path);
        await expect(
          page.getByRole("heading", { name: title, exact: true }),
        ).toBeVisible();
        if (path === "users")
          await expect(page.locator(".admin-table tbody tr")).toHaveCount(5);
        if (path === "contributors")
          await expect(page.locator(".admin-table tbody tr")).toHaveCount(3);
        if (path === "infrastructure") {
          await expect(page.locator(".admin-machine-card")).toHaveCount(2);
          if (width === 960 || width === 390) {
            const widths = await page
              .locator(".admin-machine-card")
              .evaluateAll((cards) =>
                cards.map((card) => ({
                  x: card.getBoundingClientRect().x,
                  width: card.getBoundingClientRect().width,
                })),
              );
            expect(widths[0].x).toBeCloseTo(widths[1].x, 0);
            expect(widths[0].width).toBeCloseTo(widths[1].width, 0);
          }
        }
        if (path === "quotas") {
          await page
            .getByRole("textbox", { name: "Account ID" })
            .fill(f.target);
          await page
            .getByRole("button", { name: "View quota and usage" })
            .click();
          await expect(
            page.getByRole("heading", { name: "Stored overrides" }),
          ).toBeVisible();
          await expect(page.locator(".admin-table tbody tr")).toHaveCount(1);
        }
        if (path === "analytics")
          await expect(page.locator(".activity-table")).toHaveCount(2);
        if (path === "requests")
          await expect(page.locator(".admin-table tbody tr")).toHaveCount(10);
        if (path === "audit")
          await expect(page.locator(".admin-table tbody tr")).toHaveCount(100);
        if (path === "administrators") {
          await page
            .getByRole("combobox", { name: "Eligible account" })
            .selectOption(f.peer);
          await expect(
            page.getByRole("checkbox", { name: "Admin capability" }),
          ).toBeChecked();
        }
        if (path === "enrollments")
          await expect(
            page.getByText("Registered fixture", { exact: true }),
          ).toBeVisible();
        if (path === "catalog")
          await expect(page.locator(".admin-config-card")).toHaveCount(2);
        if (path === "private")
          await expect(
            page.getByText("Private spectator fixture", { exact: true }),
          ).toBeVisible();
        if (width >= 1366) {
          const tableSizes = await page
            .locator(".admin-table,.activity-table")
            .evaluateAll((es) =>
              es.map((e) => ({ w: e.clientWidth, s: e.scrollWidth })),
            );
          expect(
            tableSizes.every((x) => x.s <= x.w + 2),
            path + " " + JSON.stringify(tableSizes),
          ).toBeTruthy();
        }
        await shot(page, path, width, theme);
      }
      if (width === 1920 || width === 390) {
        for (const [path, cls] of [
          ["model-management", ".configuration-card"],
          ["servers", ".machine-card"],
        ]) {
          await go(page, "/console/" + path);
          await expect(page.locator(cls).first()).toBeVisible();
          await expect(page.locator(cls).count()).resolves.toBeGreaterThan(1);
          const statuses = await page
            .locator(cls + " .status")
            .evaluateAll((es) =>
              es.map((e) => ({
                height: e.getBoundingClientRect().height,
                width: e.getBoundingClientRect().width,
                text: e.textContent,
                nowrap: getComputedStyle(e).whiteSpace,
              })),
            );
          expect(statuses.length).toBeGreaterThan(0);
          expect(
            statuses.every(
              (s) => s.height < 40 && s.width > 25 && s.nowrap === "nowrap",
            ),
            JSON.stringify(statuses),
          ).toBeTruthy();
          await shot(page, "contributor-" + path, width, theme);
        }
      }
    }
  });
}
test("dashboard scope, exact request history traversal and audit anchor", async ({
  page,
}) => {
  const f = await mock(page);
  await go(page, "/admin/");
  await expect(
    page.getByText("Private spectator fixture", { exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByText("fixture-request-01", { exact: false }),
  ).toBeVisible();
  await go(page, "/admin/requests");
  const seen: string[] = [];
  for (let i = 0; i < 7; i++) {
    const expected = f.requestRows
      .slice(i * 10, (i + 1) * 10)
      .map((r) => r.model);
    await expect(page.locator(".admin-table tbody tr")).toHaveCount(
      expected.length,
    );
    await expect(
      page.locator(".admin-table tbody td:nth-child(2)").first(),
    ).toHaveText(expected[0]);
    const actual = await page
      .locator(".admin-table tbody td:nth-child(2)")
      .allTextContents();
    expect(actual).toEqual(expected);
    seen.push(...actual);
    if (i < 6)
      await page.getByRole("button", { name: "Older requests" }).click();
    if (i === 0) {
      f.snapshot.global_requests = [
        {
          ...f.requestRows[0],
          id: id(),
          admitted: stamp(),
          model: "new-live-head",
        },
        ...f.requestRows.slice(0, 49),
      ];
      await f.publish();
    }
  }
  expect(new Set(seen).size).toBe(63);
  await page.getByRole("button", { name: "Newer requests" }).click();
  await expect(
    page
      .locator(".admin-table tbody td:nth-child(2)")
      .getByText("fixture-request-51", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Newer requests" }).click();
  await expect(
    page
      .locator(".admin-table tbody td:nth-child(2)")
      .getByText("fixture-request-41", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Latest live" }).click();
  await expect(
    page
      .locator(".admin-table tbody td:nth-child(2)")
      .getByText("new-live-head", { exact: true }),
  ).toBeVisible();
  await go(page, "/admin/audit");
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(100);
  await page.getByRole("button", { name: "Older", exact: true }).click();
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(13);
  expect(
    f.reads.some((x) => x.op === "audit" && Number(x.body.before_id) === 901),
  ).toBeTruthy();
  await page.getByRole("button", { name: "Newer", exact: true }).click();
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(100);
});
test("account detail, credential reset, and exact grant replacement", async ({
  page,
}) => {
  const f = await mock(page);
  await go(page, "/admin/users");
  const row = page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "Synthetic Account" });
  await row.locator("summary").click();
  await expect(row.getByText(f.target, { exact: true })).toBeVisible();
  await row.getByRole("button", { name: "Reset credentials" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(f.target);
  await dialog
    .locator('input[name="password"]')
    .fill("Synthetic-Only-Password-92");
  await dialog
    .locator('input[name="confirmation"]')
    .fill("Synthetic-Only-Password-92");
  await dialog.getByRole("button", { name: "Review reset" }).click();
  await dialog.getByRole("button", { name: "Back and clear" }).click();
  await expect(dialog.locator('input[name="password"]')).toHaveValue("");
  await dialog.locator('input[name="password"]').fill("short");
  await dialog.locator('input[name="confirmation"]').fill("short");
  await dialog.getByRole("button", { name: "Review reset" }).click();
  await expect(dialog.getByRole("alert")).toBeVisible();
  expect(f.reads.some((x) => x.op === "reset")).toBeFalsy();
  await dialog
    .locator('input[name="password"]')
    .fill("Synthetic-Only-Password-92");
  await dialog
    .locator('input[name="confirmation"]')
    .fill("Synthetic-Only-Password-92");
  await dialog.getByRole("button", { name: "Review reset" }).click();
  await dialog.getByRole("button", { name: "Confirm reset" }).click();
  await expect
    .poll(() => f.reads.find((x) => x.op === "reset")?.body)
    .toEqual({
      id: f.target,
      password: "Synthetic-Only-Password-92",
      confirmation: "Synthetic-Only-Password-92",
    });
  await expect(
    page.getByText("Credential reset accepted.", { exact: false }).first(),
  ).toBeVisible();
  await go(page, "/admin/administrators");
  await page
    .getByRole("combobox", { name: "Eligible account" })
    .selectOption(f.peer);
  await page.getByRole("checkbox", { name: /View accounts/ }).uncheck();
  await page.getByRole("checkbox", { name: /View audit records/ }).check();
  await confirm(
    page,
    page.getByRole("button", { name: "Save Admin permissions" }),
  );
  await expect
    .poll(() => f.reads.find((x) => x.op === "admin")?.body)
    .toEqual({ id: f.peer, enabled: true, permissions: ["audit.view"] });
  // An eligible non-Admin starts with no grants. No hidden default selection.
  await go(page, "/admin/administrators");
  await page
    .getByRole("combobox", { name: "Eligible account" })
    .selectOption(f.target);
  await expect(
    page.getByRole("checkbox", { name: "Admin capability" }),
  ).not.toBeChecked();
  await page.getByRole("checkbox", { name: "Admin capability" }).check();
  await expect(
    page.getByRole("checkbox", { name: /View accounts/ }),
  ).not.toBeChecked();
  await page.getByRole("checkbox", { name: /View accounts/ }).check();
  await confirm(
    page,
    page.getByRole("button", { name: "Save Admin permissions" }),
  );
  await expect
    .poll(() => f.reads.filter((x) => x.op === "admin").at(-1)?.body)
    .toEqual({ id: f.target, enabled: true, permissions: ["accounts.view"] });
  // Revocation sends disabled and the exact empty grant set, never a count.
  await go(page, "/admin/administrators");
  await page
    .getByRole("combobox", { name: "Eligible account" })
    .selectOption(f.peer);
  await page.getByRole("checkbox", { name: "Admin capability" }).uncheck();
  await confirm(
    page,
    page.getByRole("button", { name: "Save Admin permissions" }),
  );
  await expect
    .poll(() => f.reads.filter((x) => x.op === "admin").at(-1)?.body)
    .toEqual({ id: f.peer, enabled: false, permissions: [] });
  // Loss of live authority while reviewing a change must close the modal.
  await go(page, "/admin/administrators");
  await page
    .getByRole("combobox", { name: "Eligible account" })
    .selectOption(f.peer);
  await page.getByRole("checkbox", { name: /View audit records/ }).check();
  await page.getByRole("button", { name: "Save Admin permissions" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  const submitted = f.reads.filter((x) => x.op === "admin").length;
  await f.publish(true, true);
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await f.publish(false);
  await expect(page.getByText("Live snapshots", { exact: true })).toBeVisible({
    timeout: 30000,
  });
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(f.reads.filter((x) => x.op === "admin")).toHaveLength(submitted);
});
for (const [name, grants, path, heading, blocked] of [
  [
    "quota modify only",
    ["quotas.modify"],
    "quotas",
    "Quota exceptions",
    ["accounts", "quota-target", "quota-usage"],
  ],
  ["account review only", ["accounts.review"], "users", "Users", ["accounts"]],
  [
    "monitor only",
    ["servers.monitor_shared"],
    "infrastructure",
    "Shared infrastructure",
    ["accounts", "inventory"],
  ],
  [
    "control only",
    ["servers.control_shared"],
    "infrastructure",
    "Shared infrastructure",
    ["accounts", "inventory"],
  ],
] as const) {
  test(name + " does not enumerate protected data", async ({ page }) => {
    const f = await mock(page, "delegate", [...grants]);
    await go(page, "/admin/");
    await go(page, "/admin/" + path);
    await expect(
      page.getByRole("heading", { name: heading, exact: true }),
    ).toBeVisible();
    expect(
      f.reads.filter((x) => (blocked as readonly string[]).includes(x.op)),
    ).toEqual([]);
    if (path === "quotas") {
      await page.getByRole("textbox", { name: "Account ID" }).fill(f.target);
      await page
        .getByRole("button", { name: "Advanced: replace overrides" })
        .click();
      await page.getByRole("spinbutton", { name: "RPM limit" }).fill("4");
      await confirm(
        page,
        page.getByRole("button", { name: "Replace overrides" }),
      );
      await expect
        .poll(() => f.reads.find((x) => x.op === "quota")?.body)
        .toEqual({
          id: f.target,
          rpm: 4,
          daily: null,
          tokens: null,
          keys: null,
        });
    }
    if (path === "users") {
      await page.getByRole("textbox", { name: "Account ID" }).fill(f.pending);
      await confirm(
        page,
        page.getByRole("button", { name: "Approve or restore" }),
      );
      await expect
        .poll(() => f.reads.find((x) => x.op === "review")?.body)
        .toEqual({ id: f.pending, status: "active" });
    }
    if (name === "control only") {
      await page.getByRole("textbox", { name: "Server ID" }).fill(f.serverA);
      await confirm(page, page.getByRole("button", { name: "Disable shared" }));
      await expect
        .poll(() => f.reads.find((x) => x.op === "shared-control")?.body)
        .toEqual({ server: f.serverA, desired: "disabled" });
    }
    await page.goto("/admin/private");
    await expect(
      page.getByRole("heading", { name: "Access denied" }),
    ).toBeVisible();
  });
}
test("no grants denied dashboard", async ({ page }) => {
  const f = await mock(page, "delegate", []);
  await page.goto("/admin/");
  await expect(
    page.getByRole("heading", { name: "Access denied" }),
  ).toBeVisible();
  expect(
    f.reads.filter((x) =>
      ["accounts", "applications", "quota-target"].includes(x.op),
    ),
  ).toEqual([]);
});
test("approval targets, shared controls, and platform status", async ({
  page,
}) => {
  const f = await mock(page);
  await go(page, "/admin/enrollments");
  const row = page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "Registered fixture" });
  await row.locator("summary").click();
  await confirm(page, row.getByRole("button", { name: "Approve machine" }));
  await expect
    .poll(() => f.reads.find((x) => x.op === "enroll-review")?.body)
    .toEqual({ id: f.enrollments[1].id, approve: true });
  f.configs.push({
    ...f.configs[1],
    id: id(),
    artifact_digest: "sha256:" + "b".repeat(64),
  });
  await go(page, "/admin/catalog");
  await expect(
    page
      .getByRole("combobox", { name: "Matching approved global configuration" })
      .locator("option"),
  ).toHaveCount(2);
  await page
    .getByRole("combobox", { name: "Matching approved global configuration" })
    .selectOption(f.globalConfig);
  await confirm(
    page,
    page.getByRole("button", { name: "Approve publication" }),
  );
  await expect
    .poll(() => f.reads.find((x) => x.op === "model-decision")?.body)
    .toEqual({ id: f.publication, global_id: f.globalConfig });
  await go(page, "/admin/infrastructure");
  await confirm(
    page,
    page
      .locator(".admin-machine-card")
      .first()
      .getByRole("button", { name: "Drain shared" }),
  );
  await expect
    .poll(() => f.reads.find((x) => x.op === "shared-control")?.body)
    .toEqual({ server: f.serverA, desired: "draining" });
  const restrictionID = id();
  f.snapshot.restrictions.push({
    id: restrictionID,
    scope: "platform",
    server_id: null,
    kind: "scheduling_pause",
    activated_at: stamp(),
    health_verified_at: stamp(),
  });
  await f.publish();
  await go(page, "/admin/platform");
  await confirm(page, page.getByRole("button", { name: "Shared maintenance" }));
  await expect
    .poll(() => f.reads.find((x) => x.op === "maintenance")?.body)
    .toEqual({ confirmed: true, mode: "shared_maintenance" });
  await confirm(
    page,
    page.getByRole("button", { name: "Verify restriction health" }),
  );
  await expect
    .poll(() => f.reads.find((x) => x.op === "restriction-health")?.body)
    .toEqual({ id: restrictionID });
  await confirm(
    page,
    page.getByRole("button", { name: "Release restriction" }),
  );
  await expect
    .poll(() => f.reads.find((x) => x.op === "restriction-release")?.body)
    .toEqual({ id: restrictionID, confirmed: true });
});
test("empty and multi-page views, protection, and exact contributor approval", async ({
  page,
}) => {
  const f = await mock(page);
  for (let i = 0; i < 49; i++)
    f.accounts.push({
      ...f.accounts[1],
      id: id(),
      username: "paged-" + i,
      display_name: "Paged account " + i,
    });
  await go(page, "/admin/users");
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(50);
  const owner = page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "Fixture Owner" });
  await owner.locator("summary").click();
  await expect(
    owner.getByText("Protected account", { exact: true }),
  ).toBeVisible();
  const deleting = page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "Deleting account" });
  await deleting.locator("summary").click();
  await expect(
    deleting.getByText("Protected account", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(4);
  await page.getByRole("button", { name: "Previous", exact: true }).click();
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(50);
  await go(page, "/admin/contributors");
  const pending = page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "pending.fixture" });
  await pending.locator("summary").click();
  await confirm(
    page,
    pending.getByRole("button", { name: "Approve", exact: true }),
  );
  await expect
    .poll(() => f.reads.find((x) => x.op === "contribution")?.body)
    .toEqual({ id: f.pending, approve: true, decision: "approve" });
  f.apps.splice(0);
  await go(page, "/admin/contributors");
  await expect(
    page.getByText("No contributor applications on this page."),
  ).toBeVisible();
  await shot(page, "empty-applications", 1280, "graphite");
  f.enrollments.splice(0);
  await go(page, "/admin/enrollments");
  await expect(
    page.getByText("No registered machines awaiting review."),
  ).toBeVisible();
  await shot(page, "empty-enrollments", 1280, "graphite");
  f.accounts.splice(0);
  await go(page, "/admin/administrators");
  await expect(
    page.getByText("No delegated Admin accounts on this page."),
  ).toBeVisible();
  await shot(page, "empty-admins", 1280, "graphite");
});
test("private spectator isolation, scoped filters and loss of live authority", async ({
  page,
}) => {
  const f = await mock(page);
  await go(page, "/admin/private");
  await expect(
    page.getByText("Private spectator fixture", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Serving models: spectator-model")).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Tokens and latency" }),
  ).toHaveCount(0);
  await expect(page.getByRole("combobox", { name: "Source" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Drain shared" })).toHaveCount(
    0,
  );
  await go(page, "/admin/analytics");
  await page.getByRole("combobox", { name: "UTC period" }).selectOption("90");
  await page.getByRole("combobox", { name: "Source" }).selectOption("api");
  await page
    .getByRole("combobox", { name: "Outcome" })
    .selectOption("completed");
  await page
    .getByRole("textbox", { name: "Exact model" })
    .fill("fixture-model");
  await page.getByRole("button", { name: "Apply model" }).click();
  await expect
    .poll(() => f.reads.filter((x) => x.op === "fleet-activity").at(-1)?.body)
    .toMatchObject({
      view: "shared",
      source: "api",
      outcome: "completed",
      model: "fixture-model",
    });
  await expect(
    page.getByText("Private spectator fixture", { exact: true }),
  ).toHaveCount(0);
  await go(page, "/admin/users");
  await page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "Synthetic Account" })
    .locator("summary")
    .click();
  await page.getByRole("button", { name: "Reset credentials" }).click();
  await page
    .getByRole("dialog")
    .locator('input[name="password"]')
    .fill("Synthetic-Only-Password-92");
  await f.publish(true, true);
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(
    page.getByText("Live data unavailable.", { exact: false }),
  ).toBeVisible();
  await expect(
    page
      .locator(".admin-table tbody td:nth-child(1)")
      .getByText("Synthetic Account", { exact: true }),
  ).toHaveCount(0);
  await f.publish(false);
  await expect(page.getByText("Live snapshots", { exact: true })).toBeVisible({
    timeout: 30000,
  });
  await expect(
    page
      .locator(".admin-table tbody td:nth-child(1)")
      .getByText("Synthetic Account", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});
test("quota view-only and monitor-only exact reads", async ({ page }) => {
  const f = await mock(page, "delegate", [
    "quotas.view",
    "servers.monitor_shared",
  ]);
  await go(page, "/admin/quotas?account=" + f.target);
  await expect(page.getByRole("textbox", { name: "Account ID" })).toHaveValue(
    f.target,
  );
  await expect(
    page.getByRole("button", { name: "Advanced: replace overrides" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "View quota and usage" }).click();
  await expect(
    page.getByRole("heading", { name: "Stored overrides" }),
  ).toBeVisible();
  await expect
    .poll(() => f.reads.find((x) => x.op === "quota-usage")?.body)
    .toEqual({ id: f.target });
  await go(page, "/admin/infrastructure");
  await page.getByRole("textbox", { name: "Server ID" }).fill(f.serverA);
  await page
    .getByRole("button", { name: "Inspect permitted inventory" })
    .click();
  await expect(page.locator(".admin-table tbody tr")).toHaveCount(3);
  await expect
    .poll(() => f.reads.find((x) => x.op === "inventory")?.body)
    .toEqual({ server: f.serverA });
  await expect(page.getByRole("button", { name: "Drain shared" })).toHaveCount(
    0,
  );
  expect(f.reads.filter((x) => x.op === "accounts")).toEqual([]);
});
test("mobile grouped navigation and exact row disclosure keyboard access", async ({
  page,
}) => {
  const f = await mock(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await go(page, "/admin/");
  await page.getByRole("button", { name: "Open navigation" }).click();
  const group = page
    .getByRole("dialog")
    .locator(".admin-nav-group summary")
    .filter({ hasText: "Users & access" });
  await group.focus();
  await page.keyboard.press("Enter");
  await expect(
    page.getByRole("link", { name: "Users", exact: true }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Users", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Users", exact: true }),
  ).toBeVisible();
  const row = page
    .locator(".admin-table tbody tr")
    .filter({ hasText: "Synthetic Account" });
  await row.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expect(row.getByText(f.target, { exact: true })).toBeVisible();
  await shot(page, "user-detail", 390, "graphite");
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(
    page.getByRole("link", { name: "Users", exact: true }),
  ).toHaveAttribute("aria-current", "page");
  await page.getByRole("link", { name: "Developer console" }).click();
  await expect(
    page.getByRole("heading", { name: "Overview", exact: true }),
  ).toBeVisible();
});
test("request and audit projections distinguish empty, unavailable and failed older page", async ({
  page,
}) => {
  const f = await mock(page);
  f.snapshot.global_requests = [];
  f.snapshot.audit = null;
  await f.publish();
  await go(page, "/admin/requests");
  await expect(
    page.getByText("No retained request metadata in this view."),
  ).toBeVisible();
  await go(page, "/admin/audit");
  await expect(page.getByText("Audit projection unavailable.")).toBeVisible();
  f.snapshot.global_requests = f.requestRows.slice(0, 50);
  f.snapshot.audit = f.auditRows.slice(0, 100);
  await f.publish();
  await go(page, "/admin/requests");
  f.failHistory();
  for (let i = 0; i < 5; i++)
    await page.getByRole("button", { name: "Older requests" }).click();
  await expect(page.locator(".admin-console").getByRole("alert")).toBeVisible({
    timeout: 30000,
  });
  await expect(
    page.getByText("No retained request metadata in this view."),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Latest live" }).click();
  await expect(
    page
      .locator(".admin-table tbody td:nth-child(2)")
      .getByText("fixture-request-01", { exact: true }),
  ).toBeVisible();
  await go(page, "/admin/audit");
  await page.getByRole("button", { name: "Older", exact: true }).click();
  await expect(page.locator(".admin-console").getByRole("alert")).toBeVisible({
    timeout: 30000,
  });
  await expect(
    page.getByText("No retained audit records in this view."),
  ).toHaveCount(0);
});
