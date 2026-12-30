import { z } from "zod";
import { analytics, Problem } from "../api/client";
const date = z.iso.datetime({ offset: true });
const row = z
  .object({
    id: z.uuid(),
    key_ref: z.string().regex(/^[a-f0-9]{12}$/),
    label: z.string(),
    created: date,
    expires: date.nullable(),
    revoked: date.nullable(),
    last_inference_at: date.nullable(),
  })
  .refine((k) => k.id.replaceAll("-", "").startsWith(k.key_ref));
export type KeyRow = z.infer<typeof row>;
export const keys = z
  .array(row)
  .max(50)
  .refine((rows) => new Set(rows.map((k) => k.id)).size === rows.length);
export const issued = z.object({ id: z.uuid(), secret: z.string().min(1) });
const count = z.number().int().nonnegative();
export const keyCapacity = z.object({
  used: z.object({ keys: count }),
  remaining: z.object({ keys: count }),
  limits: z.object({ keys: count }),
});
export const report = analytics.extend({
  as_of: date,
  totals: analytics.shape.totals.extend({ charged: count.nullable() }),
  outcomes: z.array(
    z.object({
      outcome: z.enum([
        "queued",
        "running",
        "completed",
        "failed",
        "cancelled",
        "rejected",
      ]),
      requests: count,
    }),
  ),
});
export function state(
  k: Pick<KeyRow, "revoked" | "expires">,
  now = Date.now(),
) {
  return k.revoked
    ? "Revoked"
    : k.expires && Date.parse(k.expires) <= now
      ? "Expired"
      : "Active";
}
export function validate(label: string, days = "") {
  if (!label.trim() || !/^[a-zA-Z0-9 ._-]{1,48}$/.test(label))
    return "Use 1–48 letters (A–Z or a–z), digits, spaces, dots, underscores or hyphens. Include a non-space character.";
  if (
    days &&
    (!/^[0-9]+$/.test(days) || Number(days) < 1 || Number(days) > 365)
  )
    return "Enter 1–365 whole days or leave blank.";
  return "";
}
export function issue(e: unknown, create = false) {
  if (e instanceof Problem) {
    if (e.status === 409)
      return "Capacity changed. Check available slots before creating a key.";
    if (e.status === 404 || e.status === 403)
      return "Access denied or key no longer available. Refresh your personal keys.";
    if (e.status === 413)
      return "Request or report too large. Check the fields or retry when activity falls.";
    if (e.status === 429)
      return (
        "Too many attempts. Wait " + e.wait + " seconds before refreshing."
      );
    if (e.status > 0 && e.status < 500) return e.message;
  }
  return create
    ? "A key may have been issued. Its secret cannot be recovered. Refresh and identify any unwanted key by name, time and reference before revoking it."
    : "Result unconfirmed. Refresh your keys and check the current state before trying again.";
}
