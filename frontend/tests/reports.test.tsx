import { test, expect, vi } from "vitest";
import {
  normalize,
  number,
  days,
  utc,
  type Summary,
} from "../src/reports/contracts";
import { validateCSV, header, csv } from "../src/reports/transport";
test("inclusive leap day and 30-day UTC bounds", () => {
  const end = "2024-03-01";
  for (const start of [end, "2024-02-01"])
    expect(normalize({ period: "custom", start, end }, end).start).toBe(start);
  for (const start of ["2024-01-31", "2024-03-02", "2024-02-30"])
    expect(() => normalize({ period: "custom", start, end }, end)).toThrow();
  expect(() =>
    normalize({ period: "custom", start: end, end }, "2024-02-29"),
  ).toThrow();
  expect(normalize({ period: "30d", start: end })).toEqual({ period: "30d" });
  expect(() =>
    normalize({
      period: "7d",
      key_id: crypto.randomUUID(),
      source: "playground",
    }),
  ).toThrow();
  expect(utc("2024-03-01T00:00:00.001234+00:00")).toBe(
    "2024-03-01 00:00:00.001234",
  );
});
test("covered gaps differ from unavailable days and missing tokens", () => {
  expect(number(null)).toBe("—");
  expect(number(0)).toBe("0");
  const a = {
    start: "2024-02-28T00:00:00Z",
    end_exclusive: "2024-03-01T00:00:01Z",
    account_created: "2024-02-28T00:01:00Z",
    days: [{ day: "2024-03-01", requests: 8 }],
  } as Summary;
  expect(days(a).map((d) => d.requests)).toEqual([null, 0, 8]);
});
test("CSV shape, formula guard, escaping, Unicode and truncation", () => {
  const h = header + "\r\n";
  const row = (label: string) =>
    h + crypto.randomUUID() + ",,,,,,," + label + ",,,,,,,,\r\n";
  expect(validateCSV(h)).toBe(0);
  expect(validateCSV(row('"க, ""é"""'))).toBe(1);
  for (const text of [
    row(" =1"),
    row('"+SUM()"'),
    row("-2"),
    row("@A"),
    row('"'),
    row("").slice(0, -1),
    h + "bad\r\n",
    "{}",
  ])
    expect(() => validateCSV(text)).toThrow();
});

test("only a verified download creates an object URL and cleanup revokes it", async () => {
  const stamp = "2026-03-15T12:00:00.123456+00:00";
  const start = "2026-03-15T00:00:00+00:00";
  const windowInfo = {
    start,
    end_exclusive: stamp,
    as_of: stamp,
    retention_floor: start,
    account_created: start,
    partial: false,
  };
  const owner = crypto.randomUUID();
  const user = (id: string) =>
    Response.json({
      id,
      username: "tester",
      display_name: "Test",
      created: start,
      role: "developer",
      status: "active",
    });
  const file = () =>
    new Response(header + "\r\n", {
      headers: {
        "Content-Type": "text/csv",
        "X-Ownio-Start": start,
        "X-Ownio-End": stamp,
        "X-Ownio-As-Of": stamp,
        "X-Ownio-Partial": "false",
      },
    });
  const createObjectURL = vi.fn(() => "blob:test"),
    revokeObjectURL = vi.fn();
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  const responses = [
    user(owner),
    file(),
    user(crypto.randomUUID()),
    user(owner),
    Response.json({}),
    user(owner),
    file(),
    user(owner),
  ];
  vi.stubGlobal("Blob", (await import("node:buffer")).Blob);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => responses.shift()),
  );
  vi.stubGlobal(
    "URL",
    Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }),
  );
  const download = () =>
    csv(owner, { period: "today" }, windowInfo, new AbortController().signal);
  try {
    await expect(download()).rejects.toMatchObject({ status: 401 });
    await expect(download()).rejects.toThrow();
    expect(createObjectURL).not.toHaveBeenCalled();
    await expect(download()).resolves.toBe(0);
    expect(click).toHaveBeenCalledTimes(1);
    await vi.waitFor(
      () => expect(revokeObjectURL).toHaveBeenCalledWith("blob:test"),
      { timeout: 2400 },
    );
  } finally {
    vi.unstubAllGlobals();
    click.mockRestore();
  }
});
