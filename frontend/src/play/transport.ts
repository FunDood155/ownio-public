import { z } from "zod";
import { cloudMode, apiOrigin } from "../cloud-mode";
import { accountPost } from "../api/client";
import { Problem } from "../api/client";
import {
  type Body,
  type Reply,
  id,
  finish,
  measured,
  bytes,
} from "./contracts";
const base = z.object({
  id: z.string().regex(/^chatcmpl-[a-f0-9]{32}$/),
  model: z.string(),
});
const delta = z
  .object({
    role: z.literal("assistant").optional(),
    content: z.string().optional(),
    reasoning_content: z.string().optional(),
  })
  .strict();
const chunk = base.extend({
  object: z.literal("chat.completion.chunk"),
  choices: z
    .array(
      z.object({
        index: z.literal(0),
        delta,
        finish_reason: finish.nullable(),
      }),
    )
    .max(1),
  usage: measured.optional(),
});
const completion = base.extend({
  object: z.literal("chat.completion"),
  choices: z.tuple([
    z.object({
      index: z.literal(0),
      message: z.object({
        role: z.literal("assistant"),
        content: z.string(),
        reasoning_content: z.string().optional(),
      }),
      finish_reason: finish,
    }),
  ]),
  usage: measured,
});
type Hooks = {
  header: (ref?: string) => void;
  piece: (answer: string, thinking: string) => void;
};
export const limits = { headers: 435000, idle: 250000, total: 455000 };
const interrupted = () =>
  new Problem(0, "Incomplete delivery. Check usage before retrying.");
const errors: Record<number, string> = {
  400: "Check message sizes, model and thinking settings.",
  401: "Session expired.",
  403: "Access denied. Check account permissions and origin.",
  404: "Model unavailable. Refresh models.",
  409: "Another request or a model conflict prevents generation.",
  413: "Shorten the request.",
  429: "Quota or queue limit reached. Check account capacity.",
  503: "Service unavailable. Refresh models and capacity.",
  504: "The queue or generation timed out. Check usage.",
};
export async function generate(
  body: Body,
  signal: AbortSignal,
  start: number,
  hooks: Hooks,
  server?: string,
): Promise<Reply> {
  const timeout = new AbortController(),
    combined = AbortSignal.any([signal, timeout.signal]);
  const expire = () => timeout.abort();
  const total = setTimeout(expire, limits.total);
  let timer = setTimeout(expire, limits.headers),
    reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  const cancel = () => {
    void reader?.cancel().catch(() => {});
  };
  combined.addEventListener("abort", cancel);
  try {
    const payload = JSON.stringify(body);
    let ticket: string | undefined;
    if (cloudMode) {
      const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(payload))),
        value => value.toString(16).padStart(2, "0")).join("");
      const issued = await accountPost("playground-ticket", {sha256: hash},
        AbortSignal.any([combined, AbortSignal.timeout(12000)]), server);
      if (!issued.ok) throw new Problem(issued.status, errors[issued.status] ?? "Generation unavailable.");
      ticket = z.object({ticket: z.string().regex(/^[A-Za-z0-9_-]{43}$/)}).parse(await issued.json()).ticket;
    }
    const response = await fetch(cloudMode ? apiOrigin + "/public/playground" : "/account/browser/playground", {
      method: "POST",
      credentials: cloudMode ? "omit" : "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: combined,
      headers: {
        "Content-Type": "application/json",
        ...(cloudMode ? {"X-Ownio-Ticket": ticket!} : {"X-Ownio-CSRF": "1"}),
        ...(server ? { "X-Ownio-Server": server } : {}),
      },
      body: payload,
    });
    combined.throwIfAborted();
    const request = id.safeParse(response.headers.get("X-Request-ID")).data;
    hooks.header(request);
    reader = response.body?.getReader();
    if (!reader)
      throw new Problem(
        response.status,
        errors[response.status] ?? "Response body missing.",
      );
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let buffer = "",
      raw = 0,
      content = "",
      thinking = "",
      first: number | null = null,
      reason: Reply["finish"] | undefined,
      usage: Reply["usage"] | undefined,
      role = false,
      completionID = "",
      size = 0;
    const check = (part: z.infer<typeof base>) => {
      if (
        part.model !== body.model ||
        (request && part.id !== "chatcmpl-" + request) ||
        (completionID && completionID !== part.id)
      )
        throw interrupted();
      completionID = part.id;
    };
    function event(frame: string) {
      if (
        frame
          .split(/\r?\n/)
          .some(
            (line) =>
              line &&
              !line.startsWith(":") &&
              !/^(data|event|id|retry)(:|$)/.test(line),
          )
      )
        throw interrupted();
      const data = frame
        .split(/\r?\n/)
        .filter((l) => l.startsWith("data:") || l === "data")
        .map((l) => l.slice(5).replace(/^ /, ""))
        .join("\n");
      if (!data) return false;
      if (data === "[DONE]") {
        if (!reason) throw interrupted();
        return true;
      }
      const item = chunk.parse(JSON.parse(data));
      check(item);
      if (!item.choices.length) {
        if (!reason || usage !== undefined || item.usage === undefined)
          throw interrupted();
        usage = item.usage;
        return false;
      }
      const { delta: d, finish_reason: end } = item.choices[0];
      if (
        reason ||
        (!role && !d.role) ||
        (role && d.role) ||
        item.usage !== undefined
      )
        throw interrupted();
      role = true;
      const text = d.content ?? "",
        thought = d.reasoning_content ?? "";
      size += bytes(text) + bytes(thought);
      if (size > 262144) throw interrupted();
      if (text && first === null) first = performance.now() - start;
      content += text;
      thinking += thought;
      if (text || thought) hooks.piece(content, thinking);
      if (end) reason = end;
      return false;
    }
    const sse = response.ok && body.stream;
    if (
      response.ok &&
      !response.headers
        .get("content-type")
        ?.startsWith(sse ? "text/event-stream" : "application/json")
    )
      throw interrupted();
    while (true) {
      clearTimeout(timer);
      timer = setTimeout(expire, limits.idle);
      const { value, done } = await reader.read();
      combined.throwIfAborted();
      raw += value?.length ?? 0;
      if (raw > (response.ok ? 16 * 1024 * 1024 : 65536)) throw interrupted();
      buffer += decoder.decode(value, { stream: !done });
      if (sse) {
        let delimiter;
        while ((delimiter = /\r?\n\r?\n/.exec(buffer))) {
          const frame = buffer.slice(0, delimiter.index);
          buffer = buffer.slice(delimiter.index + delimiter[0].length);
          if (event(frame))
            return {
              model: body.model,
              content,
              usage: usage ?? null,
              finish: reason!,
              request,
              first,
            };
        }
      }
      if (buffer.length > 2000000) throw interrupted();
      if (done) break;
    }
    if (!response.ok) {
      let code: unknown;
      try {
        code = JSON.parse(buffer)?.error?.code;
      } catch {
        /* HTTP status remains authoritative */
      }
      const delay = Number(response.headers.get("Retry-After"));
      throw new Problem(
        response.status,
        code === "thinking_unsupported"
          ? "Thinking is unsupported for this model."
          : (errors[response.status] ??
              "Generation failed. Check account status."),
        delay > 0 && Number.isFinite(delay)
          ? Math.ceil(delay)
          : response.status === 429
            ? 2
            : 0,
      );
    }
    if (sse) throw interrupted();
    const json = completion.parse(JSON.parse(buffer));
    check(json);
    const choice = json.choices[0];
    if (
      bytes(choice.message.content) +
        bytes(choice.message.reasoning_content ?? "") >
      262144
    )
      throw interrupted();
    return {
      model: json.model,
      content: choice.message.content,
      finish: choice.finish_reason,
      usage: json.usage,
      first: null,
      request,
    };
  } catch (e) {
    if (signal.aborted) throw signal.reason;
    if (timeout.signal.aborted)
      throw new Problem(
        0,
        "Generation timed out. Check usage before retrying.",
      );
    throw e instanceof Problem ? e : interrupted();
  } finally {
    clearTimeout(timer);
    clearTimeout(total);
    combined.removeEventListener("abort", cancel);
    cancel();
    reader?.releaseLock();
  }
}
