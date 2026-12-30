import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { z } from "zod";
import { accountPost, accountFailure, send, Problem } from "../api/client";
import { useSession } from "../app/session";
import { verify } from "../play/contracts";
import { keys } from "../keys/contracts";
import { type Filters, type WindowInfo, utc } from "./contracts";
export function useOwned<T>(
  op: string,
  schema: z.ZodType<T>,
  body: object = {},
  enabled = true,
) {
  const { user, expire } = useSession();
  const query = useQuery({
    queryKey: ["personal", user.id, "report", op, body],
    gcTime: 0,
    staleTime: 0,
    enabled,
    queryFn: async ({ signal }) => {
      const data = await send(op, schema, body, signal);
      await verify(user.id, signal);
      signal.throwIfAborted();
      return data;
    },
  });
  useEffect(() => {
    if (query.error instanceof Problem && query.error.status === 401) expire();
  }, [query.error, expire]);
  return query;
}
export function useDirectory() {
  const { user, expire } = useSession();
  const q = useQuery({
    queryKey: ["personal", user.id, "report", "directory"],
    gcTime: 0,
    queryFn: async ({ signal }) => {
      const list = new Map<string, string>();
      for (let offset = 0; offset <= 100000; offset += 50) {
        const batch = await send("keys", keys, { offset }, signal);
        for (const k of batch) {
          if (list.has(k.id))
            throw new Problem(0, "Keys changed. Refresh to reload names.");
          list.set(k.id, k.label + " · " + k.key_ref);
        }
        if (batch.length < 50) break;
      }
      await verify(user.id, signal);
      signal.throwIfAborted();
      return list;
    },
  });
  useEffect(() => {
    if (q.error instanceof Problem && q.error.status === 401) expire();
  }, [q.error, expire]);
  return q;
}
export const header =
  "id,admitted,ended,model,source,key_ref,key_id,label,prompt_tokens,completion_tokens,total_tokens,charged,provenance,wall_s,outcome,finish_reason";
// Inspect only. The original bytes go into the download.
export function validateCSV(text: string) {
  if (!text.startsWith(header + "\r\n") || !text.endsWith("\r\n"))
    throw Error();
  let column = 0,
    quoted = false,
    closed = false,
    field = "",
    rows = 0;
  for (let i = header.length + 2; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c !== '"') field += c;
      else if (text[i + 1] === '"') {
        field += c;
        i++;
      } else {
        quoted = false;
        closed = true;
      }
    } else if (c === "," || c === "\r") {
      if (
        /^\s*[=+@-]/.test(field) ||
        (!column && !z.uuid().safeParse(field).success)
      )
        throw Error();
      if (c === "\r") {
        if (text[++i] !== "\n" || column !== 15 || ++rows > 10000)
          throw Error();
        column = 0;
      } else column++;
      field = "";
      closed = false;
    } else if (c === '"' && !field && !closed) quoted = true;
    else if (closed || c === '"' || c === "\n" || c === "\0") throw Error();
    else field += c;
  }
  if (quoted || closed || column || field) throw Error();
  return rows;
}
export async function csv(
  owner: string,
  f: Filters,
  w: WindowInfo,
  signal: AbortSignal,
) {
  const limit = AbortSignal.any([signal, AbortSignal.timeout(45000)]);
  await verify(owner, limit);
  const res = await accountPost("export", { ...f, as_of: w.as_of }, limit);
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    throw accountFailure(res.status, data?.error?.code);
  }
  if (
    res.status !== 200 ||
    res.headers.get("content-type")?.split(";")[0] !== "text/csv" ||
    !res.body
  )
    throw Error();
  for (const [name, v] of Object.entries({
    "As-Of": w.as_of,
    Start: w.start,
    End: w.end_exclusive,
    Partial: String(w.partial),
  })) {
    if (utc(res.headers.get("X-Ownio-" + name) ?? "") !== utc(v)) throw Error();
  }
  const reader = res.body.getReader(),
    chunks: Uint8Array<ArrayBuffer>[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if ((size += value.byteLength) > 16 * 1024 * 1024) throw Error();
      chunks.push(new Uint8Array(value));
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
  const blob = new Blob(chunks, { type: "text/csv;charset=utf-8" });
  const rows = validateCSV(
    new TextDecoder("utf-8", { fatal: true }).decode(await blob.arrayBuffer()),
  );
  await verify(owner, limit);
  limit.throwIfAborted();
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = "ownio-requests.csv";
    link.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return rows;
}
