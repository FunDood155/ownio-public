import { test, expect } from "vitest";
import { validate, state, keys, issue } from "../src/keys/contracts";
import { destination, client } from "../src/app/session";
import { Problem, send } from "../src/api/client";
import { issued } from "../src/keys/contracts";
import { vi } from "vitest";
test("exact key boundaries", () => {
  for (const name of ["Z", "x".repeat(48), "g. 123_-"])
    for (const days of ["", "1", "365"]) expect(validate(name, days)).toBe("");
  for (const name of ["", " ", "a".repeat(49), "a/b", "न", "\t", "a\n"])
    expect(validate(name)).toBeTruthy();
  for (const days of ["0", "-1", "366", "1.2", "1e2", " "])
    expect(validate("A", days)).toBeTruthy();
});
test("time zones and precedence", () => {
  const expires = "2026-01-01T01:00:00+01:00",
    now = Date.parse("2026-01-01T00:00:00Z");
  expect(state({ revoked: null, expires }, now - 1)).toBe("Active");
  expect(state({ revoked: null, expires }, now)).toBe("Expired");
  expect(state({ revoked: expires, expires }, now)).toBe("Revoked");
});
test("one-time response excluded from metadata and cache", async () => {
  const id = crypto.randomUUID(),
    secret = crypto.randomUUID();
  const row = {
    id,
    key_ref: id.replaceAll("-", "").slice(0, 12),
    label: "Worker",
    created: new Date().toISOString(),
    expires: null,
    revoked: null,
    last_inference_at: null,
    secret,
  };
  expect(JSON.stringify(keys.parse([row])).includes(secret)).toBe(false);
  expect(keys.safeParse([row, row]).success).toBe(false);
  vi.stubGlobal("fetch", async () => Response.json({ id, secret }));
  try {
    await send("key-create", issued, { label: "Worker" });
    expect(client.getMutationCache().getAll()).toHaveLength(0);
    expect(client.getQueryCache().getAll()).toHaveLength(0);
  } finally {
    vi.unstubAllGlobals();
  }
});
test("destination and bounded error messages", () => {
  for (const dest of ["/console/keys", "/console/docs"]) {
    expect(destination(dest)).toBe(dest);
    expect(destination(dest + "?next=//bad")).toBe("/console/");
  }
  for (const code of [403, 404, 409, 413, 429, 503, 504, 0])
    expect(issue(new Problem(code, "diagnostic", 30), true)).not.toContain(
      "diagnostic",
    );
});
