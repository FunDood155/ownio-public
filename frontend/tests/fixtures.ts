import type { Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
export async function fixture(page: Page) {
  const now = new Date(),
    as_of = now.toISOString();
  const days = [12, 26, 19, 41, 33, 56, 37].map((requests, i) => ({
    requests,
    day: new Date(+now - (6 - i) * 86400000).toISOString().slice(0, 10),
  }));
  const models = ["available", "available", "busy", "offline"].map(
    (state, i) => ({
      id: "qwen3.5-" + ["0.8b", "2b", "4b", "9b"][i],
      state,
      observed_at: as_of,
      inventory_age_s: 2,
    }),
  );
  const catalog = { as_of, state: "available", models };
  const created = new Date(+now - 86400000 * 68).toISOString();
  const data: Record<string, unknown> = {
    catalog,
    me: {
      id: randomUUID(),
      username: "sample.dev",
      display_name: "Alex Morgan",
      role: "developer",
      created,
      status: "active",
    },
    usage: {
      limits: { daily: 100, tokens: 75000, rpm: 5, keys: 5 },
      used: {
        daily: 36,
        tokens: 24680,
        rpm: 1,
        keys: 2,
        reset_utc:
          new Date(+now + 86400000).toISOString().slice(0, 10) + "T00:00:00Z",
      },
      remaining: { daily: 64, tokens: 50320, rpm: 4, keys: 3 },
      reservation: 5120,
      quota_eligible: true,
      outstanding: null,
      rpm_retry_utc: null,
    },
    analytics: {
      partial: false,
      account_created: created,
      start: days[0].day + "T00:00:00Z",
      end_exclusive: as_of,
      days,
      totals: { requests: 224, total_tokens: 127800, measured_samples: 210 },
    },
    requests: {
      partial: false,
      items: [
        "completed",
        "completed",
        "rejected",
        "completed",
        "cancelled",
      ].map((outcome, i) => ({
        id: randomUUID(),
        outcome,
        source: i % 2 ? "playground" : "api",
        model: models[i % 3].id,
        admitted: new Date(+now - 120000 * i).toISOString(),
        total_tokens: [928, 301, null, 683, null][i],
      })),
    },
  };
  await page.route("**/public/catalog", (r) => r.fulfill({ json: catalog }));
  await page.route("**/account/browser/*", (r) => {
    const op = r.request().url().split("/").pop()!;
    if (
      op === "me" &&
      ["/login", "/register"].includes(new URL(page.url()).pathname)
    )
      return r.fulfill({ status: 401, json: {} });
    return r.fulfill({ json: data[op] });
  });
  return data;
}
