import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type z } from "zod";
import { send, me, Problem, ok } from "../api/client";
import { useSession, securityIdentity } from "../app/session";
import {
  issued,
  keys,
  keyCapacity,
  report,
  state,
  issue,
  type KeyRow,
} from "./contracts";

export type Action =
  { kind: "Create" } | { kind: "Rename" | "Revoke" | "Usage"; row: KeyRow };
export function useKeys(
  action: Action | null,
  close: () => void,
  openChecklist: boolean,
) {
  const { user, expire, refreshIdentity, masked } = useSession(),
    cache = useQueryClient();
  const root = ["personal", user.id],
    prefix = [...root, "credentials"];
  const [offset, page] = useState(0),
    [notice, tell] = useState(""),
    [busy, setBusy] = useState(false),
    [reference, reveal] = useState("");
  const pending = useRef<AbortController | null>(null),
    secret = useRef("");
  const suspended = useRef(masked);
  useLayoutEffect(() => {
    suspended.current = masked;
  }, [masked]);
  async function verify(signal: AbortSignal) {
    const current = await send("me", me, {}, signal);
    signal.throwIfAborted();
    if (securityIdentity(current) !== securityIdentity(user)) {
      refreshIdentity();
      throw new Problem(409, "Account changed.");
    }
  }
  function read<T>(
    op: string,
    schema: z.ZodType<T>,
    body: object = {},
    enabled = true,
  ) {
    return {
      queryKey: [...prefix, op, body],
      enabled: enabled && !masked,
      staleTime: 0,
      gcTime: 0,
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        const data = await send(op, schema, body, signal);
        await verify(signal);
        return data;
      },
    };
  }
  // Offset pagination can shift when another tab creates a newer key.
  // Confirm the first record is stable before displaying an older page.
  const first = useRef<string | undefined>(undefined);
  const inventory = read("keys", keys, { offset });
  const list = useQuery({
      ...inventory,
      queryFn: async ({ signal }) => {
        const rows = await inventory.queryFn({ signal });
        if (offset === 0) first.current = rows[0]?.id;
        else {
          const latest = await send("keys", keys, { offset: 0 }, signal);
          await verify(signal);
          if (latest[0]?.id !== first.current) {
            page(0);
            tell("Inventory changed. Showing the newest keys.");
            throw new Problem(409, "Inventory changed.");
          }
        }
        return rows;
      },
    }),
    slots = useQuery(read("usage", keyCapacity));
  const selected = action?.kind === "Usage" ? action.row.id : null;
  const summary = useQuery(
    read(
      "analytics",
      report,
      { period: "7d", source: "api", key_id: selected },
      !!selected,
    ),
  );
  const progress = useQuery(
    read(
      "analytics",
      report,
      { period: "7d", source: "api", outcome: "completed" },
      openChecklist,
    ),
  );
  const unauthorized = [list, slots, summary, progress].some(
    (q) => q.error instanceof Problem && q.error.status === 401,
  );
  useEffect(() => {
    if (unauthorized) expire();
  }, [unauthorized, expire]);
  useLayoutEffect(() => {
    function clear() {
      pending.current?.abort();
      secret.current = "";
    }
    window.addEventListener("pagehide", clear);
    return () => {
      clear();
      window.removeEventListener("pagehide", clear);
    };
  }, []);
  const rows = list.isError ? undefined : list.data,
    capacity = slots.isError ? undefined : slots.data;
  const expiry = Math.min(
    ...(rows ?? [])
      .filter((k) => k.expires && state(k) === "Active")
      .map((k) => Date.parse(k.expires!)),
  );
  useEffect(() => {
    if (masked) {
      void cache.cancelQueries({
        queryKey: ["personal", user.id, "credentials"],
      });
      return;
    }
    const timer = setTimeout(
      () => {
        void cache.invalidateQueries({
          queryKey: ["personal", user.id, "credentials"],
        });
      },
      Math.max(10, Math.min(60000, expiry - Date.now() + 5)),
    );
    return () => clearTimeout(timer);
  }, [cache, user.id, masked, expiry, list.dataUpdatedAt]);
  function refresh() {
    page(0);
    void cache.invalidateQueries({ queryKey: root });
  }
  function dismiss() {
    if (pending.current) return;
    secret.current = "";
    reveal("");
    close();
  }
  async function submit(label: string, days: string) {
    if (
      !action ||
      action.kind === "Usage" ||
      pending.current ||
      secret.current ||
      masked
    )
      return;
    const controller = (pending.current = new AbortController()),
      signal = controller.signal;
    setBusy(true);
    tell("");
    let sent = false;
    try {
      await verify(signal);
      if (suspended.current)
        throw new Problem(0, "Session check pending. No change sent.");
      sent = true;
      if (action.kind === "Create") {
        const result = await send(
          "key-create",
          issued,
          days ? { label, days: Number(days) } : { label },
          signal,
        );
        await verify(signal);
        secret.current = result.secret;
        reveal(result.id.replaceAll("-", "").slice(0, 12));
      } else {
        const rename = action.kind === "Rename";
        await send(
          rename ? "key-rename" : "key-revoke",
          ok,
          { id: action.row.id, ...(rename && { label }) },
          signal,
        );
        await verify(signal);
        tell(
          rename
            ? "Key renamed."
            : "Key revoked. New requests with this key will fail.",
        );
        close();
      }
    } catch (e) {
      if (signal.aborted) return;
      if (e instanceof Problem && e.status === 401) {
        expire();
        return;
      }
      tell(
        sent
          ? issue(e, action.kind === "Create")
          : "Could not verify your account. No change sent. Refresh and try again.",
      );
      close();
    } finally {
      if (!signal.aborted) {
        pending.current = null;
        setBusy(false);
        refresh();
      }
    }
  }
  return {
    rows,
    capacity,
    list,
    slots,
    summary,
    progress,
    notice,
    busy,
    reference,
    secret,
    offset,
    page,
    refresh,
    dismiss,
    submit,
    masked,
  };
}
