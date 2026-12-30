import { z } from "zod";
import { catalog, usage, send, me, Problem } from "../api/client";
export type Inventory = z.infer<typeof catalog>;
export type Model = Inventory["models"][number];
export type Capacity = z.infer<typeof usage>;
export const id = z.string().regex(/^[0-9a-f]{32}$/);
const n = z.number().nonnegative().nullable();
export const measured = z
  .object({
    prompt_tokens: z.int().nonnegative(),
    completion_tokens: z.int().nonnegative(),
    total_tokens: z.int().nonnegative(),
  })
  .nullable();
export const finish = z.enum(["stop", "length"]);
export const reply = z.object({
  content: z.string().max(262144),
  model: z.string().max(128),
  finish: finish,
  usage: measured,
  first: n,
  request: id.optional(),
});
export type Reply = z.infer<typeof reply>;
export const detail = z.object({
  id: z.uuid(),
  model: z.string(),
  source: z.literal("playground"),
  key_id: z.null(),
  outcome: z.enum([
    "queued",
    "running",
    "cancelled",
    "failed",
    "completed",
    "rejected",
  ]),
  charged: n,
  provenance: z.string(),
  prompt_tokens: n,
  completion_tokens: n,
  total_tokens: n,
  finish_reason: z.string().nullable(),
  timings: z
    .object({
      queue_s: n,
      prepare_s: n,
      load_ns: n,
      inference_s: n,
      wall_s: n,
      first_content_s: n,
      output_tps: n,
    })
    .partial(),
});
export type Detail = z.infer<typeof detail>;
export async function verify(owner: string, signal: AbortSignal) {
  if ((await send("me", me, {}, signal)).id !== owner)
    throw new Problem(401, "Account changed.");
}
export async function readDetail(
  ref: string,
  owner: string,
  signal: AbortSignal,
) {
  const d = await send("request", detail, { id: id.parse(ref) }, signal);
  if (d.id.replaceAll("-", "") !== ref) throw new Error();
  await verify(owner, signal);
  return d;
}
export const options = z.object({
  stream: z.boolean(),
  think: z.boolean(),
  system: z.string().max(8192),
  temperature: z.string().max(32),
  max: z.string().max(32),
});
export const defaults = {
  stream: true,
  think: false,
  system: "",
  temperature: "0.7",
  max: "512",
};
export type Settings = z.infer<typeof options>;
export function outputLimit(data: Inventory | undefined, model: string) {
  return Math.min(1024, data?.settings?.max_tokens?.[1] ?? 1024,
    data?.models.find(m => m.id === model)?.output_limit ?? 1024);
}
export function effectiveSettings(o: Settings, data: Inventory | undefined, model: string): Settings {
  const cap = outputLimit(data, model);
  const requested = Number(o.max);
  return cap > 0 && Number.isInteger(requested) && requested > cap
    ? { ...o, max: String(cap) } : o;
}
export const turn = z.object({ prompt: z.string().max(8192), answer: reply });
export type Turn = z.infer<typeof turn>;
export const bytes = (s: string) => new TextEncoder().encode(s).length;
export function status(
  data: Inventory | undefined,
  m?: Model,
  expired = false,
) {
  if (!data) return "unknown";
  if (expired || Date.now() - Date.parse(data.as_of) >= 45000) return "stale";
  if (data.state === "unavailable" && m?.state === "offline") return "offline";
  if (!["available", "busy"].includes(data.state)) return data.state;
  if (data.state === "busy" && m?.state === "available") return "busy";
  return m?.state ?? "unknown";
}
export function makeBody(
  model: string,
  prefix: Turn[],
  prompt: string,
  o: Settings,
) {
  const messages = [
    ...(o.system ? [{ role: "system", content: o.system }] : []),
    ...prefix.flatMap((t) => [
      { role: "user", content: t.prompt },
      { role: "assistant", content: t.answer.content },
    ]),
    { role: "user", content: prompt },
  ];
  return {
    model,
    messages,
    temperature: Number(o.temperature),
    max_tokens: Number(o.max),
    think: o.think,
    stream: o.stream,
    ...(o.stream ? { stream_options: { include_usage: true } } : {}),
  };
}
export type Body = ReturnType<typeof makeBody>;
export function validate(body: Body, data: Inventory | undefined, o: Settings) {
  const { messages, max_tokens: max, temperature: t, model } = body,
    s = data?.settings,
    m = data?.models.find((x) => x.id === model);
  if (!m)
    return model
      ? "Selected model is no longer published. Choose another model."
      : "Choose a published model.";
  if (!["available", "busy"].includes(status(data, m)))
    return "Model " + status(data, m) + ". Refresh or choose another model.";
  if (m.think?.length ? !m.think.includes(body.think) : body.think)
    return "Thinking setting unsupported. Check generation controls.";
  if (body.stream && s?.stream === false)
    return "Switch off streaming for this model.";
  if (
    !o.temperature.trim() ||
    !Number.isFinite(t) ||
    t < Math.max(0, s?.temperature?.[0] ?? 0) ||
    t > Math.min(2, s?.temperature?.[1] ?? 2)
  )
    return "Check temperature in generation controls (0–2).";
  if (
    !Number.isInteger(max) ||
    max < Math.max(1, s?.max_tokens?.[0] ?? 1) ||
    max > outputLimit(data, model)
  )
    return "Use an integer output limit from 1 to " + outputLimit(data, model) + " within model limits.";
  if (
    !messages.length ||
    messages.length > Math.min(s?.max_messages ?? 20, 20) ||
    messages.at(-1)?.role !== "user"
  )
    return "Start a new conversation or edit an earlier prompt. Check the message count and final user turn.";
  let total = 0;
  for (const [i, msg] of messages.entries()) {
    if (
      !(i ? ["user", "assistant"] : ["system", "user", "assistant"]).includes(
        msg.role,
      ) ||
      (s?.roles && !s.roles.includes(msg.role))
    )
      return "Check message roles. System instructions must come first.";
    if (!msg.content.trim())
      return "Messages cannot be blank. Edit the prompt or start a new chat.";
    const size = bytes(msg.content);
    total += size;
    if (size > Math.min(4096, s?.message_bytes ?? 4096))
      return (
        "Message " +
        (i + 1) +
        " is too long (" +
        size +
        " bytes). Shorten it or start a new chat."
      );
  }
  if (total > Math.min(s?.total_bytes ?? 8192, 8192))
    return "Combined messages exceed the byte limit. Shorten the conversation.";
  const limit = Math.min(4096, s?.context ?? 4096, m.context_limit ?? 4096),
    cost = total + 256 + 32 * (messages.length + 1) + max;
  if (cost > limit)
    return (
      "Context exceeds the gateway budget by " +
      (cost - limit) +
      ". Shorten text, lower output or start a new chat."
    );
  if (bytes(JSON.stringify(body)) > 32768)
    return "Request exceeds 32 KiB. Shorten the messages.";
  return "";
}
