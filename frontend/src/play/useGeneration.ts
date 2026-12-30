import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSession } from "../app/session";
import { Problem, send, usage } from "../api/client";
import { z } from "zod";
import { useInventory } from "../features/Models";
import { refreshDelay } from "../features/Website";
import {
  makeBody,
  effectiveSettings,
  readDetail,
  validate,
  verify,
  type Detail,
} from "./contracts";
import { generate } from "./transport";
import type { Chat } from "./history";

const sharedCapacity = usage.extend({
  personal_rpm: z.number().nullable().optional(),
  limits: usage.shape.limits.extend({
    daily: usage.shape.limits.shape.daily.nullable(),
    tokens: usage.shape.limits.shape.tokens.nullable(),
  }),
  remaining: usage.shape.remaining.extend({
    daily: usage.shape.remaining.shape.daily.nullable(),
    tokens: usage.shape.remaining.shape.tokens.nullable(),
  }),
});

type Phase = "Checking" | "Waiting" | "Receiving" | "Streaming" | "Settling";
type Attempt = {
  chat: string;
  model: string;
  phase?: Phase;
  partial?: string;
  thinking?: string;
  message?: string;
  reference?: string;
  detail?: Detail;
  retry?: boolean;
};
function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}
export function useGeneration(
  chat: Chat,
  patch: (key: string, fn: (c: Chat) => Chat) => void,
  server?: string,
  routeAvailable = true,
) {
  const {
      user: { id: owner },
      expire,
      masked,
    } = useSession(),
    client = useQueryClient();
  const inventory = useInventory(owner, expire, server);
  const capacity = useQuery({
    queryKey: ["personal", owner, "capacity"],
    staleTime: 0,
    refetchOnWindowFocus: false,
    queryFn: async ({ signal }) => {
      const data = await send("usage", sharedCapacity, {}, signal);
      await verify(owner, signal);
      return data;
    },
    refetchInterval: (q) =>
      refreshDelay(q.state.error ? q.state.errorUpdateCount : 0),
  });
  const [attempt, set] = useState<Attempt>(),
    [cooling, cool] = useState(0);
  const lock = useRef<AbortController | null>(null),
    lifetime = useRef<AbortController | null>(null);
  const suspended = useRef(masked);
  useLayoutEffect(() => {
    suspended.current = masked;
  }, [masked]);
  useEffect(() => {
    const session = (lifetime.current = new AbortController());
    return () => {
      session.abort();
      lock.current?.abort();
    };
  }, [owner]);
  useEffect(() => {
    if (capacity.error instanceof Problem && capacity.error.status === 401)
      expire();
  }, [capacity.error, expire]);
  useEffect(() => {
    if (!cooling) return;
    const t = setTimeout(() => cool(cooling - 1), 1000);
    return () => clearTimeout(t);
  }, [cooling]);
  const prefix = chat.turns.slice(0, chat.editing ?? chat.turns.length);
  const model = chat.model;
  const settings = effectiveSettings(chat.options, inventory.data, model);
  const build = (text: string) => makeBody(model, prefix, text, settings);
  const validation = validate(
    build(chat.draft || "x"),
    inventory.isError ? undefined : inventory.data,
    settings,
  );
  function routeQuota(q: typeof capacity.data) {
    if (!server || !q) return q;
    if (q.personal_rpm == null) return { ...q, quota_eligible: false };
    const rpm = Math.max(0, q.personal_rpm - q.used.rpm);
    return {
      ...q,
      quota_eligible: rpm > 0,
      limits: { ...q.limits, rpm: q.personal_rpm, daily: null, tokens: null },
      remaining: { ...q.remaining, rpm, daily: null, tokens: null },
      rpm_retry_utc: null,
    };
  }
  const quota = capacity.isError ? undefined : routeQuota(capacity.data);
  const blocked = !routeAvailable
    ? "Selected personal destination is unavailable; choose an eligible destination explicitly."
    : quota?.outstanding
      ? "Account already has " +
        (quota.outstanding.source ?? "other") +
        " work " +
        quota.outstanding.outcome +
        "."
      : quota && !quota.quota_eligible
        ? "Insufficient account capacity. Check limits and reset times."
        : "";
  async function execute(
    reconcile = false,
    replacement?: { prompt: string; index: number },
  ) {
    const session = lifetime.current?.signal;
    if (
      suspended.current ||
      !session ||
      session.aborted ||
      lock.current ||
      (!reconcile && cooling > 0) ||
      (!reconcile && !replacement && (cooling || !chat.draft.trim()))
    )
      return;
    const active = (lock.current = new AbortController()),
      signal = active.signal,
      start = performance.now();
    const prompt = replacement?.prompt ?? chat.draft,
      prior = replacement ? chat.turns.slice(0, replacement.index) : prefix;
    const body = makeBody(model, prior, prompt, settings),
      key = chat.id;
    let ref = reconcile ? chat.pending?.request : undefined,
      submitted = false,
      success = false;
    let a: Attempt = {
      chat: key,
      model: reconcile ? (chat.pending?.model ?? model) : model,
    };
    function update(fields: Partial<Attempt>) {
      if (!session!.aborted) {
        a = { ...a, ...fields };
        set(a);
      }
    }
    const edit = (fn: (c: Chat) => Chat) => {
      if (!session!.aborted) patch(key, fn);
    };
    const denied = (e: unknown) => {
      if (e instanceof Problem && e.status === 401) {
        expire();
        return true;
      }
      return false;
    };
    try {
      if (!reconcile) {
        update({ phase: "Checking" });
        const [models, usageResult] = await Promise.all([
          inventory.refetch({ cancelRefetch: false }),
          capacity.refetch({ cancelRefetch: false }),
        ]);
        signal.throwIfAborted();
        if (models.error || usageResult.error || !usageResult.data)
          throw new Problem(
            0,
            "Could not check capacity or inventory. Refresh and retry.",
          );
        const issue = validate(body, models.data, settings);
        if (issue) throw new Problem(400, issue);
        if (
          !routeAvailable ||
          usageResult.data.outstanding ||
          !routeQuota(usageResult.data)?.quota_eligible
        )
          throw new Problem(
            429,
            "Account busy or out of quota. Check capacity.",
          );
        await verify(owner, signal);
        signal.throwIfAborted();
        if (suspended.current)
          throw new Problem(
            0,
            "Session verification pending. No request sent; retry when verified.",
          );
        submitted = true;
        edit((c) => ({ ...c, pending: { model } }));
        update({ phase: "Waiting" });
        const answer = await generate(
          body,
          signal,
          start,
          {
            header: (request) => {
              if (signal.aborted) return;
              ref = request;
              edit((c) => ({ ...c, pending: { model, request } }));
              update({ phase: "Receiving", reference: request });
            },
            piece: (partial, thinking) => {
              if (!signal.aborted)
                update({ phase: "Streaming", partial, thinking });
            },
          },
          server,
        );
        await verify(owner, signal);
        signal.throwIfAborted();
        success = true;
        edit((c) => ({
          ...c,
          title:
            c.title === "New conversation"
              ? prompt.trim().slice(0, 54)
              : c.title,
          draft: "",
          editing: null,
          turns: [...prior, { prompt, answer }],
        }));
        update({ partial: undefined, thinking: undefined });
      }
    } catch (e) {
      if (session.aborted || denied(e)) {
        submitted = false;
        return;
      }
      if (e instanceof Problem && e.wait) cool(e.wait);
      update({
        message: signal.aborted
          ? "Stopped locally. Delivery incomplete."
          : e instanceof Problem
            ? e.message
            : "Delivery interrupted. Check usage before retrying.",
        thinking: undefined,
        retry: true,
      });
    } finally {
      if (!session.aborted && (submitted || reconcile)) {
        update({ phase: "Settling", reference: ref });
        let settled = false,
          last: Detail | undefined;
        for (const ms of [0, 500, 1500, 3000]) {
          if (session.aborted) break;
          if (!ms && !ref) await pause(300, session);
          if (ms) await pause(ms, session);
          if (session.aborted) break;
          try {
            const [q, d] = await Promise.all([
              capacity.refetch({ cancelRefetch: false }),
              ref ? readDetail(ref, owner, session) : undefined,
            ]);
            if (d && d.model === a.model) last = d;
            if (
              !q.error &&
              q.data &&
              !q.data.outstanding &&
              (!ref || (last && !["queued", "running"].includes(last.outcome)))
            ) {
              settled = true;
              break;
            }
          } catch (e) {
            if (denied(e) || (e instanceof Problem && e.status === 404)) break;
          }
        }
        if (!session.aborted) {
          if (settled) edit((c) => ({ ...c, pending: undefined }));
          const result =
            last && settled
              ? (a.message ? "Server record · " : "Request ") +
                last.outcome +
                " · " +
                (last.charged ?? "Unknown") +
                " charged tokens · " +
                last.provenance +
                "."
              : !ref && settled
                ? "No outstanding work reported. No request ID to verify."
                : "Settlement unconfirmed. Refresh usage before another attempt.";
          update({
            detail: last,
            message: [a.message, result].filter(Boolean).join(" "),
            phase: undefined,
            retry: !success && !!chat.draft,
          });
          for (const op of ["usage", "analytics", "requests"])
            void client.invalidateQueries({
              queryKey: ["personal", owner, op],
            });
        }
      } else update({ phase: undefined });
      lock.current = null;
    }
  }
  return {
    inventory,
    capacity,
    quota,
    validation,
    blocked,
    cooling,
    attempt: attempt?.chat === chat.id ? attempt : undefined,
    active: !!attempt?.phase,
    execute,
    stop: () => lock.current?.abort(),
    reset: () => set(undefined),
  };
}
