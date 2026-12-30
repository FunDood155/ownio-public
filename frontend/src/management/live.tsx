import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { accountPost, Problem, send, me } from "../api/client";
import { useSession, securityIdentity } from "../app/session";
import { live, type Live } from "./contracts";

type Feed = {
  data?: Live;
  status: "connecting" | "live" | "stale";
  received?: number;
  identity?: string;
};
const Context = createContext<Feed>({ status: "connecting" });
export const useLive = () => useContext(Context);
// Parse only the existing bounded snapshot/replacement protocol. Unknown fields
// cannot be retained through Zod projection. Reset/termination invalidates all.
export function applyFrame(
  current: Live | undefined,
  event: string,
  data: string,
  account: string,
): Live {
  if (event !== "snapshot" && event !== "update")
    throw Error("Resync required");
  if (event === "update" && !current) throw Error("Missing snapshot");
  const payload: unknown = JSON.parse(data);
  if (!payload || typeof payload !== "object" || Array.isArray(payload))
    throw Error("Invalid feed");
  const next = live.parse(
    event === "snapshot" ? payload : { ...current, ...payload },
  );
  if (next.account !== account) throw Error("Wrong account");
  return next;
}
export function LiveProvider({ children }: { children: ReactNode }) {
  const { user, masked, expire, refreshIdentity } = useSession();
  const cache = useQueryClient();
  const [feed, setFeed] = useState<Feed>({ status: "connecting" });
  const identity = securityIdentity(user);
  useEffect(() => {
    if (masked) return;
    const lifetime = new AbortController();
    let connection: AbortController | undefined,
      retry: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    function clear() {
      cache.removeQueries({ queryKey: ["management", user.id] });
      setFeed({ status: "stale" });
    }
    async function connect() {
      if (lifetime.signal.aborted) return;
      connection = new AbortController();
      const signal = AbortSignal.any([lifetime.signal, connection.signal]);
      let watchdog: ReturnType<typeof setTimeout> | undefined;
      const arm = () => {
        clearTimeout(watchdog);
        watchdog = setTimeout(() => connection?.abort(), 12000);
      };
      let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
      try {
        arm();
        const response = await accountPost("events", {}, signal);
        if (response.status === 401) {
          clear();
          expire();
          return;
        }
        if (
          !response.ok ||
          !response.headers.get("Content-Type")?.includes("text/event-stream")
        )
          throw Error("Feed unavailable");
        reader = response.body?.getReader();
        if (!reader) throw Error("No feed");
        const decoder = new TextDecoder("utf-8", { fatal: true });
        let buffer = "",
          current: Live | undefined;
        while (!signal.aborted) {
          const chunk = await reader.read();
          if (chunk.done) break;
          arm();
          buffer += decoder.decode(chunk.value, { stream: true });
          if (buffer.length > 1024 * 1024) throw Error("Feed too large");
          let split: number;
          while ((split = buffer.indexOf("\n\n")) >= 0) {
            const frame = buffer.slice(0, split);
            buffer = buffer.slice(split + 2);
            if (frame.startsWith(":")) continue;
            const event = frame
              .split("\n")
              .find((l) => l.startsWith("event: "))
              ?.slice(7);
            const data = frame
              .split("\n")
              .filter((l) => l.startsWith("data: "))
              .map((l) => l.slice(6))
              .join("\n");
            const next = applyFrame(current, event ?? "", data, user.id);
            const scope = (value: Live) =>
              JSON.stringify(
                value.fleet
                  .map((s) => [s.id, s.own, s.sharing_mode])
                  .sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
              );
            if (current && scope(current) !== scope(next)) clear();
            current = next;
            signal.throwIfAborted();
            failures = 0;
            // Durable lists are independently scoped. A replacement may remove
            // rights, hardware or inventory; discard old selected data.
            if (event === "update" || event === "snapshot") {
              void cache.invalidateQueries({
                queryKey: ["management", user.id],
              });
              const actual = await send("me", me, {}, signal);
              const key = securityIdentity(actual);
              signal.throwIfAborted();
              if (key !== identity) {
                clear();
                refreshIdentity();
                return;
              }
            }
            setFeed({
              status: "live",
              data: current,
              received: Date.now(),
              identity,
            });
          }
        }
      } catch {
        /* clear first, then verify identity before reconnect */
      } finally {
        clearTimeout(watchdog);
        void reader?.cancel().catch(() => {});
      }
      if (lifetime.signal.aborted) return;
      clear();
      try {
        const actual = await send("me", me, {}, lifetime.signal);
        const key = securityIdentity(actual);
        if (key !== identity) {
          refreshIdentity();
          return;
        }
      } catch (e) {
        if (e instanceof Problem && e.status === 401) {
          expire();
          return;
        }
      }
      if (!lifetime.signal.aborted)
        retry = setTimeout(
          () => void connect(),
          Math.min(15000, 1000 * 2 ** Math.min(failures++, 4)),
        );
    }
    void connect();
    return () => {
      lifetime.abort();
      connection?.abort();
      clearTimeout(retry);
      cache.removeQueries({ queryKey: ["management", user.id] });
      setFeed({ status: "stale" });
    };
  }, [identity, user.id, masked, cache, expire, refreshIdentity]);
  return (
    <Context.Provider
      value={
        masked
          ? { status: "stale" }
          : feed.status === "connecting"
            ? feed
            : feed.identity !== identity || feed.data?.account !== user.id
              ? { status: "stale" }
              : feed
      }
    >
      {children}
    </Context.Provider>
  );
}
