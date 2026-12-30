import { z } from "zod";
const count = z.number().int().nonnegative();
const stamp = z.iso.datetime({ offset: true });
const state = z.enum([
  "available",
  "offline",
  "busy",
  "unknown",
  "stale",
  "unavailable",
]);
export const catalog = z.object({
  state,
  as_of: stamp,
  settings: z
    .object({
      stream: z.boolean(),
      temperature: z.tuple([z.number(), z.number()]),
      max_tokens: z.tuple([count, count]),
      context: count,
      max_messages: count,
      message_bytes: count,
      total_bytes: count,
      roles: z.array(z.string()),
    })
    .partial()
    .optional(),
  models: z.array(
    z.object({
      id: z.string().min(1),
      state,
      think: z.array(z.boolean()).nullish(),
      output_limit: count.max(1024).optional(),
      context_limit: count.max(4096).optional(),
      observed_at: stamp,
      inventory_age_s: z.number().nonnegative(),
    }),
  ),
});
export const me = z.object({
  id: z.uuid(),
  username: z.string(),
  display_name: z.string(),
  created: stamp.optional(),
  is_admin: z.boolean().optional(),
  is_contributor: z.boolean().optional(),
  permissions: z.array(z.string()).optional(),
  role: z.enum(["developer", "owner", "admin", "contributor"]),
  status: z.literal("active"),
});
export type User = z.infer<typeof me>;
const quota = z.object({
  daily: count,
  rpm: count,
  tokens: count,
  keys: count,
});
export const usage = z.object({
  used: quota.extend({ reset_utc: stamp }),
  remaining: quota,
  limits: quota,
  reservation: count,
  quota_eligible: z.boolean(),
  rpm_retry_utc: stamp.nullable(),
  outstanding: z
    .object({
      id: z.uuid().optional(),
      source: z.enum(["api", "playground"]).optional(),
      provenance: z.string().optional(),
      outcome: z.enum(["queued", "running"]),
      charged: count,
      model: z.string(),
    })
    .nullable(),
});
// V3 exposes actual accounting and key capacity, not an invented admission
// reservation, rolling-window retry timestamp or outstanding request state.
export const v3Usage = z.object({
  schema: z.literal(3),
  rpm_used: count,
  shared_rpm: count,
  personal_rpm: count.nullable(),
  daily_used: count,
  charged_tokens: count,
  daily_limit: count.nullable(),
  token_limit: count.nullable(),
  key_limit: count,
  used: z.object({ keys: count }),
  limits: z.object({ keys: count }),
  remaining: z.object({ keys: count }),
  // Managed Central adds these admission fields to the V3 accounting projection.
  // Older/restricted accounting-only responses deliberately omit them.
  quota_eligible: z.boolean().optional(),
  outstanding: usage.shape.outstanding.optional(),
  reservation: count.optional(),
  rpm_retry_utc: stamp.nullable().optional(),
});
export const accountUsage = z.union([v3Usage, usage]);
export const analytics = z.object({
  start: stamp,
  end_exclusive: stamp,
  partial: z.boolean(),
  account_created: stamp.nullable(),
  totals: z.object({
    requests: count,
    total_tokens: count.nullable(),
    measured_samples: count,
  }),
  days: z.array(z.object({ day: z.iso.date(), requests: count })),
});
export const recent = z.object({
  partial: z.boolean(),
  items: z.array(
    z.object({
      id: z.uuid(),
      model: z.string(),
      source: z.enum(["api", "playground"]),
      admitted: stamp,
      outcome: z.enum([
        "queued",
        "running",
        "completed",
        "failed",
        "cancelled",
        "rejected",
      ]),
      total_tokens: count.nullable(),
    }),
  ),
});
export const ok = z.object({ ok: z.literal(true) });
export const login = z.object({
  expires_in: count,
  purpose: z.enum(["normal", "recovery"]).optional(),
});
export const pending = z.object({ status: z.literal("pending") });
export class Problem extends Error {
  constructor(
    public status: number,
    message: string,
    public wait = 0,
  ) {
    super(message);
  }
}
const messages: Record<number, string> = {
  400: "Check the submitted fields and try again.",
  401: "Sign in with valid credentials for an approved account.",
  403: "Access denied. Use the trusted Central address.",
  404: "Record unavailable or no longer retained.",
  409: "That account could not be created. Try a different username.",
  413: "The submitted information is too long.",
  429: "Too many attempts. Please wait before trying again.",
  503: "Service unavailable. Check your connection and try again.",
  504: "The service timed out. Check the result before trying again.",
};
const codes: Record<string, string> = {
  outside_retention:
    "Outside retention. Select a later UTC start within the last 30 days.",
  expired_window:
    "The 15-minute report window expired. Refresh to restart from the newest records.",
  narrow_report:
    "Too many groups. Select a shorter period, one model or one key.",
  narrow_export:
    "More than 10,000 matches. Narrow the dates, model or outcome before exporting.",
  registration_closed: "Registration is currently closed.",
  weak_password: "Check the password requirements and confirmation.",
  invalid_username: "Choose a different username.",
  invalid_credentials: messages[401],
};
export function accountPost(
  op: string,
  body: object,
  signal: AbortSignal,
  server?: string,
) {
  return fetch("/account/browser/" + op, {
    method: "POST",
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    signal,
    headers: {
      "Content-Type": "application/json",
      "X-Ownio-CSRF": "1",
      ...(server ? { "X-Ownio-Server": server } : {}),
    },
    body: JSON.stringify(body),
  });
}
export function accountFailure(status: number, code: unknown) {
  return new Problem(
    status,
    typeof code === "string" && Object.hasOwn(codes, code)
      ? codes[code]
      : (messages[status] ?? "Report unavailable. Refresh and try again."),
  );
}
export async function send<T>(
  op: string,
  schema: z.ZodType<T>,
  body: object = {},
  signal?: AbortSignal,
  server?: string,
): Promise<T> {
  const pub = op === "public";
  try {
    const timeout = AbortSignal.any([
      AbortSignal.timeout(12000),
      ...(signal ? [signal] : []),
    ]);
    const res = pub
      ? await fetch("/public/catalog", {
          credentials: "same-origin",
          redirect: "error",
          cache: "no-store",
          signal: timeout,
        })
      : await accountPost(op, body, timeout, server);
    const json = await res.json().catch(() => null);
    if (!res.ok) {
      const code = json?.error?.code;
      const ref = res.headers.get("X-Request-ID");
      const suffix =
        ref && /^[a-f0-9]{32}$/.test(ref) ? " Reference " + ref + "." : "";
      const delay = Number(res.headers.get("Retry-After"));
      throw new Problem(
        res.status,
        ((op === "password" && code === "invalid_credentials"
          ? "Current password is incorrect."
          : Object.hasOwn(codes, code)
            ? codes[code]
            : messages[res.status]) ??
          "Request failed. Check the result before retrying.") + suffix,
        Number.isFinite(delay) && delay > 0
          ? Math.ceil(delay)
          : res.status === 429
            ? 60
            : 0,
      );
    }
    const parsed = schema.safeParse(json);
    signal?.throwIfAborted();
    if (!parsed.success)
      throw new Problem(0, "The service returned an unexpected response.");
    return parsed.data;
  } catch (e) {
    if (e instanceof Problem || signal?.aborted) throw e;
    throw new Problem(0, "Could not reach Central. Check your connection.");
  }
}
