import { describe, test, expect, vi, afterEach } from "vitest";
import { render, fireEvent, cleanup } from "@testing-library/react";
import {
  send,
  ok,
  analytics,
  recent,
  accountUsage,
  usage,
} from "../src/api/client";
import { Field, passwordError, displayError } from "../src/components/Forms";
import { usernameError } from "../src/features/Access";
import { week } from "../src/features/Overview";
import { destination } from "../src/app/session";
import { refreshDelay } from "../src/features/Website";
afterEach(() => {
  vi.unstubAllGlobals();
  cleanup();
});
describe("account transport", () => {
  test("cookie-only post with CSRF and response projection", async () => {
    const request = vi.fn(async () =>
      Response.json({ ok: true, extra: "discard" }),
    );
    vi.stubGlobal("fetch", request);
    expect(await send("logout", ok)).toEqual({ ok: true });
    expect(request).toHaveBeenCalledWith(
      "/account/browser/logout",
      expect.objectContaining({
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        headers: { "X-Ownio-CSRF": "1", "Content-Type": "application/json" },
      }),
    );
  });
  test.each([400, 401, 403, 409, 413, 429, 503, 504])(
    "safe error %s",
    async (status) => {
      vi.stubGlobal("fetch", async () =>
        Response.json(
          { error: { code: "<raw>" } },
          { status, headers: { "Retry-After": "3" } },
        ),
      );
      await expect(send("login", ok)).rejects.toMatchObject({
        status,
        wait: 3,
        message: expect.not.stringContaining("raw"),
      });
    },
  );
  test("malformed body", async () => {
    vi.stubGlobal("fetch", async () => new Response("bad"));
    await expect(send("me", ok)).rejects.toMatchObject({ status: 0 });
  });
  test("return destinations", () => {
    for (const path of [
      "//host",
      "/login",
      "https://example.org",
      "/console/settings?x",
      "/console/../login",
      null,
    ])
      expect(destination(path)).toBe("/console/");
    expect(destination("/console/settings")).toBe("/console/settings");
  });
});
test("field is accessible and starts masked", () => {
  const view = render(
    <Field label="Password" type="password" name="current" />,
  );
  const field = view.getByLabelText("Password") as HTMLInputElement;
  expect(field.type).toBe("password");
  fireEvent.click(view.getByLabelText("Show password"));
  expect(field.type).toBe("text");
});
test("policy and display names", () => {
  const generated = Array.from({ length: 13 }, (_, i) =>
    String.fromCharCode(65 + i),
  ).join("");
  expect(passwordError(generated, generated)).toBeTruthy();
  expect(passwordError(generated, generated, true)).toBe("");
  expect(passwordError(generated, generated + "x", true)).toBeTruthy();
  expect(displayError(" ")).toBeTruthy();
  expect(displayError("Ana García")).toBe("");
  for (const n of ["ab", "Admin", "bad name"])
    expect(usernameError(n)).toBeTruthy();
  expect(usernameError("abc_1")).toBe("");
});
test("partial UTC leap week, real zero, unmeasured tokens", () => {
  const data = analytics.parse({
    partial: true,
    start: "2024-02-26T00:00:00Z",
    end_exclusive: "2024-03-04T00:00:00Z",
    account_created: "2024-02-28T12:00:00Z",
    days: [{ day: "2024-02-29", requests: 7 }],
    totals: { requests: 7, total_tokens: null, measured_samples: 0 },
  });
  expect(week(data).map((v) => v.requests)).toEqual([
    null,
    null,
    0,
    7,
    0,
    0,
    0,
  ]);
  expect(week(data)[6].day).toBe("2024-03-03");
  expect(
    recent.parse({
      partial: false,
      items: [
        {
          id: crypto.randomUUID(),
          admitted: data.start,
          source: "api",
          model: "sample",
          outcome: "rejected",
          total_tokens: null,
        },
      ],
    }).items[0].total_tokens,
  ).toBeNull();
});
test("bounded backoff", () =>
  expect([0, 1, 2, 3].map(refreshDelay)).toEqual([
    30000,
    60000,
    120000,
    false,
  ]));

test("V3 accounting retains null owner limits without fabricating admission state", () => {
  const snapshot = {
    schema: 3,
    rpm_used: 2,
    shared_rpm: 10,
    personal_rpm: 10,
    daily_used: 4,
    charged_tokens: 36,
    daily_limit: null,
    token_limit: null,
    key_limit: 5,
    used: { keys: 2 },
    limits: { keys: 5 },
    remaining: { keys: 3 },
  };
  expect(accountUsage.parse(snapshot)).toEqual(snapshot);
  expect(usage.safeParse(snapshot).success).toBe(false);
  expect(accountUsage.safeParse({ ...snapshot, daily_limit: -1 }).success).toBe(
    false,
  );
});
