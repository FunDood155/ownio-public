import { useEffect, useRef, useState } from "react";
import { z } from "zod";
import { options, defaults, turn, id, bytes } from "./contracts";

const pending = z.object({ model: z.string(), request: id.optional() });
const chat = z.object({
  id: z.uuid(),
  title: z.string().max(100),
  updated: z.number(),
  model: z.string().max(128),
  draft: z.string().max(16384),
  options,
  turns: z.array(turn).max(20),
  editing: z.int().nonnegative().nullable(),
  pending: pending.optional(),
});
export type Chat = z.infer<typeof chat>;
const book = z
  .object({ active: z.uuid(), chats: z.array(chat).min(1).max(40) })
  .refine((b) => b.chats.some((c) => c.id === b.active));
export type Book = z.infer<typeof book>;
const stored = z.object({
  rev: z.int().nonnegative(),
  enabled: z.boolean(),
  book: book.nullable(),
});
type RecordData = z.infer<typeof stored>;
export function blank(model = ""): Chat {
  return {
    id: crypto.randomUUID(),
    title: "New conversation",
    model,
    draft: "",
    updated: Date.now(),
    options: defaults,
    turns: [],
    editing: null,
  };
}
export function fresh(model = ""): Book {
  const c = blank(model);
  return { active: c.id, chats: [c] };
}
function connect() {
  return new Promise<IDBDatabase>((resolve, reject) => {
    let blocked = false;
    const req = indexedDB.open("ownio.playground", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("accounts");
    req.onerror = () => reject();
    req.onblocked = () => {
      blocked = true;
      reject();
    };
    req.onsuccess = () => {
      if (blocked) req.result.close();
      else resolve(req.result);
    };
  });
}
// A revision check in the write transaction prevents deleted history from being restored by a stale tab.
export async function transaction(
  owner: string,
  update?: (old: RecordData) => RecordData,
) {
  const db = await connect();
  try {
    return await new Promise<RecordData>((resolve, reject) => {
      const tx = db.transaction("accounts", update ? "readwrite" : "readonly"),
        store = tx.objectStore("accounts"),
        req = store.get(owner);
      let result: RecordData;
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject();
      req.onsuccess = () => {
        try {
          result =
            req.result === undefined
              ? { rev: 0, enabled: true, book: null }
              : stored.parse(req.result);
          if (update) {
            result = stored.parse(update(result));
            if (bytes(JSON.stringify(result)) > 4194304) throw Error();
            store.put(result, owner);
          }
        } catch {
          tx.abort();
        }
      };
    });
  } finally {
    db.close();
  }
}
export function useBook(owner: string, selection: string) {
  const [data, setData] = useState<Book>(),
    [saving, setSaving] = useState(false),
    [warning, warn] = useState("");
  const state = useRef<
    | {
        book: Book;
        enabled: boolean;
        rev: number;
        channel?: BroadcastChannel;
        failed: boolean;
        closed: boolean;
      }
    | undefined
  >(undefined);
  useEffect(() => {
    let disposed = false;
    const channel =
      typeof BroadcastChannel === "undefined"
        ? undefined
        : new BroadcastChannel("ownio.history");
    function load(record: RecordData, failed = false) {
      if (disposed) return;
      const b = record.enabled && record.book ? record.book : fresh(selection);
      if (selection && record.enabled && record.book) {
        const c = b.chats.find((c) => c.id === b.active)!;
        if (c.model !== selection && b.chats.length < 40) {
          const next = blank(selection);
          b.chats.unshift(next);
          b.active = next.id;
        } else if (c.model !== selection)
          warn(
            "History is full. Delete a chat and select the requested model.",
          );
      }
      state.current = {
        book: b,
        enabled: record.enabled,
        rev: record.rev,
        failed,
        channel,
        closed: false,
      };
      setData(b);
      setSaving(record.enabled);
      if (failed)
        warn(
          "Storage unavailable. This tab is memory-only. Reload to try again.",
        );
      if (channel)
        channel.onmessage = (e) => {
          const s = state.current;
          if (!s || e.data?.owner !== owner || e.data.rev <= s.rev) return;
          s.failed = true;
          s.enabled = false;
          setSaving(false);
          warn(
            "History changed in another tab. This tab is memory-only. Reload to see the latest saved chats.",
          );
        };
    }
    transaction(owner).then(
      (r) => load(r),
      () => load({ enabled: false, rev: 0, book: null }, true),
    );
    return () => {
      disposed = true;
      channel?.close();
      if (state.current) state.current.closed = true;
    };
  }, [owner, selection]);
  function change(fn: (b: Book) => Book, mode?: "keep" | "erase" | "resume") {
    const s = state.current;
    if (!s || s.closed) return;
    const next = fn(s.book);
    s.book = next;
    setData(next);
    if (mode) {
      s.enabled = mode === "resume";
      setSaving(s.enabled);
    }
    if (s.failed || (!s.enabled && !mode)) return;
    const rev = ++s.rev,
      enabled = s.enabled;
    void transaction(owner, (old) => {
      if (old.rev !== rev - 1 || s.failed) throw Error();
      return {
        rev,
        enabled,
        book: mode === "erase" ? null : mode === "keep" ? old.book : next,
      };
    }).then(
      () => {
        if (!s.closed) s.channel?.postMessage({ owner, rev });
      },
      () => {
        if (s.closed) return;
        s.failed = true;
        s.enabled = false;
        setSaving(false);
        warn(
          "Local change could not be saved. Earlier data may remain. Memory-only until reload.",
        );
      },
    );
  }
  function patch(key: string, fn: (c: Chat) => Chat) {
    change((b) => ({
      ...b,
      chats: b.chats.map((c) =>
        c.id === key ? { ...fn(c), updated: Date.now() } : c,
      ),
    }));
  }
  return { data, saving, warning, change, patch };
}
