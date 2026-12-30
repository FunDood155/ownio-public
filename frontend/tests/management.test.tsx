import { describe, test, expect } from "vitest";
import {
  adminPages,
  adminVisible,
  administrator,
  contributor,
  permissions,
  type Live,
} from "../src/management/contracts";
import { applyFrame } from "../src/management/live";
import { destination } from "../src/app/session";
import type { User } from "../src/api/client";
const id = "10000000-0000-4000-8000-000000000001";
const base: User = {
  id,
  username: "demo",
  display_name: "Demo",
  role: "developer",
  status: "active",
  is_admin: false,
  is_contributor: false,
  permissions: [],
};
const snapshot: Live = {
  account: id,
  fleet: [],
  incidents: [],
  notifications: [],
  maintenance: { operating_mode: "normal", registration: true, paused: false },
  requests: [],
  operations: [],
  restrictions: [],
  audit: null,
  global_requests: null,
  analytics: null,
  queue: { waiting: 0, active: 0 },
};
describe("Management authorization and snapshot contracts", () => {
  test("15 individually named grants and independent capabilities", () => {
    expect(Object.keys(permissions)).toHaveLength(15);
    expect(administrator(base)).toBe(false);
    expect(contributor(base)).toBe(false);
    const admin = { ...base, is_admin: true, permissions: ["audit.view"] };
    expect(administrator(admin)).toBe(true);
    expect(contributor(admin)).toBe(false);
    expect(
      adminPages.filter((p) => adminVisible(admin, p)).map((p) => p.path),
    ).toEqual(["audit"]);
    expect(
      adminPages.filter((p) => adminVisible({ ...admin, permissions: [] }, p)),
    ).toEqual([]);
    expect(contributor({ ...admin, is_contributor: true })).toBe(true);
    expect(
      adminPages.every((p) => adminVisible({ ...base, role: "owner" }, p)),
    ).toBe(true);
  });
  test("exact destinations, no unsafe redirects", () => {
    expect(destination("/admin/users")).toBe("/admin/users");
    expect(destination("/console/server-settings")).toBe(
      "/console/server-settings",
    );
    for (const p of [
      "/admin/../login",
      "/admin/users?next=//evil",
      "//evil/admin",
      "/console/servers#secret",
    ])
      expect(destination(p)).toBe("/console/");
  });
  test("top-level replacement removes revoked data; reset and wrong identity fail closed", () => {
    const first = applyFrame(
      undefined,
      "snapshot",
      JSON.stringify({ ...snapshot, audit: [{ id: 1 }] }),
      id,
    );
    expect(first.audit).toHaveLength(1);
    expect(
      applyFrame(first, "update", JSON.stringify({ audit: null }), id).audit,
    ).toBeNull();
    expect(() => applyFrame(first, "reset", "{}", id)).toThrow();
    expect(() => applyFrame(undefined, "update", "{}", id)).toThrow();
    expect(() =>
      applyFrame(
        first,
        "snapshot",
        JSON.stringify({
          ...snapshot,
          account: "20000000-0000-4000-8000-000000000001",
        }),
        id,
      ),
    ).toThrow();
  });
});

test("offline legacy server with null label permits snapshot and resync", () => {
  const legacy = { id, label: null, sharing_mode: "private", hardware: null, connected: false };
  const first = applyFrame(undefined, "snapshot", JSON.stringify({ ...snapshot, fleet: [legacy] }), id);
  expect(first.fleet[0]?.label).toBe("Unreconciled server");
  expect(first.fleet[0]?.connected).toBe(false);
  const next = applyFrame(first, "update", JSON.stringify({ fleet: [{ ...legacy, label: "Reconciled", connected: true }] }), id);
  expect(next.fleet[0]?.label).toBe("Reconciled");
  expect(() => applyFrame(next, "reset", "{}", id)).toThrow();
});
