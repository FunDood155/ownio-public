import { z } from "zod";
import { recent, Problem } from "../api/client";
const stamp = z.iso
  .datetime({ offset: true })
  .refine((s) => /(Z|\+00:00)$/.test(s));
const count = z.int().nonnegative(),
  value = z.number().nonnegative().nullable();
export const outcomes = recent.shape.items.element.shape.outcome;
export const source = z.enum(["api", "playground"]);
export const model = z
  .string()
  .regex(/^(?:[A-Za-z0-9._:-]{1,128}|\[detached\])$/);
export const filter = z.object({
  period: z.enum(["today", "7d", "30d", "90d", "custom"]),
  start: z.iso.date().optional(),
  end: z.iso.date().optional(),
  model: model.optional(),
  key_id: z.uuid().optional(),
  source: source.optional(),
  outcome: outcomes.optional(),
});
export type Filters = z.infer<typeof filter>;
export const initial: Filters = { period: "7d" };
export const day = 86400000;
export function normalize(
  f: Filters,
  today = new Date().toISOString().slice(0, 10),
  maxDays = 30,
) {
  const raw = { ...f };
  if (f.period !== "custom") {
    delete raw.start;
    delete raw.end;
  } else if (
    !f.start ||
    !f.end ||
    f.end < f.start ||
    f.end > today ||
    Date.parse(f.end) - Date.parse(f.start) >= maxDays * day
  )
    throw Error(
      `Choose 1–${maxDays} inclusive UTC days, ending no later than today.`,
    );
  if (f.key_id && f.source === "playground")
    throw Error(
      "Playground requests have no key. Clear the key or change source.",
    );
  const parsed = filter.safeParse(raw);
  if (!parsed.success) throw Error("Check the selected filters and dates.");
  return parsed.data;
}
export const windowInfo = z.object({
  start: stamp,
  end_exclusive: stamp,
  as_of: stamp,
  retention_floor: stamp,
  account_created: stamp.nullable(),
  partial: z.boolean(),
});
export type WindowInfo = z.infer<typeof windowInfo>;
const tokens = {
  prompt_tokens: count.nullable(),
  completion_tokens: count.nullable(),
  total_tokens: count.nullable(),
  charged: count.nullable(),
};
const metrics = z.object({
  ...tokens,
  requests: count,
  measured_samples: count,
  avg_wall_s: value,
  avg_inference_s: value,
  wall_samples: count,
  inference_samples: count,
});
export type Metrics = z.infer<typeof metrics>;
export const aggregate = windowInfo
  .extend({
    totals: metrics,
    days: z.array(metrics.extend({ day: z.iso.date() })),
    models: z.array(metrics.extend({ model })),
    keys: z.array(metrics.extend({ key_id: z.uuid().nullable() })),
    sources: z.array(metrics.extend({ source })),
    outcomes: z.array(metrics.extend({ outcome: outcomes })),
  })
  .refine((a) =>
    [a.days, a.models, a.keys, a.sources, a.outcomes].every(
      (rows) => rows.reduce((s, r) => s + r.requests, 0) === a.totals.requests,
    ),
  );
export type Summary = z.infer<typeof aggregate>;
export const record = recent.shape.items.element
  .extend({
    ...tokens,
    model,
    admitted: stamp,
    ended: stamp.nullable(),
    key_id: z.uuid().nullable(),
    key_ref: z
      .string()
      .regex(/^[a-f0-9]{12}$/)
      .nullable(),
    label: z.string().nullable(),
    provenance: z.enum(["reserved", "released", "conservative", "measured"]),
    route_scope: z.enum(["shared", "personal"]).nullable().optional(),
    quota_scope: z
      .enum(["standard", "owner_exempt", "personal_exempt"])
      .nullable()
      .optional(),
    code: z
      .string()
      .regex(/^[\w.-]{1,64}$/)
      .nullable(),
    status: count.nullable(),
    finish_reason: z.enum(["length", "stop"]).nullable(),
    timings: z
      .object({
        queue_s: value,
        prepare_s: value,
        load_ns: value,
        inference_s: value,
        first_content_s: value,
        wall_s: value,
        input_tps: value,
        output_tps: value,
      })
      .partial(),
  })
  .refine((r) =>
    r.source === "api"
      ? !!r.key_id && r.key_id.replaceAll("-", "").slice(0, 12) === r.key_ref
      : !r.key_id && !r.key_ref,
  );
export type RecordRow = z.infer<typeof record>;
export const page = windowInfo
  .extend({
    items: z.array(record).max(50),
    next: z.string().min(1).max(256).nullable(),
  })
  .refine(
    (p) =>
      (!p.next || p.items.length === 50) &&
      new Set(p.items.map((r) => r.id)).size === p.items.length,
  );
export type Page = z.infer<typeof page>;
export const number = (n?: number | null) =>
  n == null ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: 6 });
// Presentation only; CSV and detail measurements remain exact.
export function duration(n?: number | null) {
  if (n == null) return "—";
  if (n > 0 && n < 0.01) return "<0.01";
  return n.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}
export const utc = (s: string) =>
  s.replace(/Z$|\+00:00$/, "").replace("T", " ");
export const short = (s: string) => utc(s).slice(0, 19);
export const message = (e: unknown) =>
  e instanceof Problem
    ? e.status === 409
      ? "Report changed. Refresh and review your filters."
      : e.message
    : "Unable to verify this result. Refresh and try again.";
export const label = (v: string) =>
  v === "api" ? "API" : v.charAt(0).toUpperCase() + v.slice(1);
export const ref = (id: string) => id.replaceAll("-", "").slice(0, 12);
export function days(a: Summary) {
  const rows = [];
  for (
    let t = Date.parse(a.start);
    t < Date.parse(a.end_exclusive) && rows.length < 367;
    t += day
  ) {
    const date = new Date(t).toISOString().slice(0, 10),
      row = a.days.find((d) => d.day === date);
    rows.push({
      date,
      requests:
        row?.requests ??
        (a.account_created && t >= Date.parse(a.account_created) ? 0 : null),
    });
  }
  return rows;
}
