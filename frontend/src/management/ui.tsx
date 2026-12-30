import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
} from "recharts";
import * as Dialog from "@radix-ui/react-dialog";
import type { z } from "zod";
import { useSession, securityIdentity } from "../app/session";
import { Problem, send, me } from "../api/client";
import { Button } from "../components/ui/Button";
import { useSubmission } from "../components/Forms";
import { display, rows as activityRows, type Row } from "./contracts";
import { useLive } from "./live";
import { Exact, human, shortRef } from "./presentation";
import { Status } from "../features/Website";
import { duration } from "../reports/contracts";

export function Denied() {
  return (
    <section className="panel">
      <h1>Access denied</h1>
      <p>Your current account does not have permission for this page.</p>
    </section>
  );
}
export function useManaged<T>(
  op: string,
  schema: z.ZodType<T>,
  body: object = {},
  enabled = true,
  revalidateMs?: number,
) {
  const { user, expire, masked } = useSession(),
    feed = useLive();
  const result = useQuery({
    queryKey: ["management", user.id, op, body],
    enabled: enabled && !masked && feed.status === "live",
    refetchInterval: revalidateMs,
    refetchIntervalInBackground: false,
    queryFn: async ({ signal }) => {
      const data = await send(op, schema, body, signal);
      const actual = await send("me", me, {}, signal);
      if (securityIdentity(actual) !== securityIdentity(user))
        throw new Problem(401, "Session or permissions changed.");
      return data;
    },
  });
  useEffect(() => {
    if (result.error instanceof Problem) {
      if (result.error.status === 401) expire();
    }
  }, [result.error, expire]);
  return result;
}
export function QueryState({
  query,
  children,
}: {
  query: { isPending: boolean; isError: boolean; error: unknown };
  children: ReactNode;
}) {
  if (query.isError)
    return (
      <p role="alert">
        {query.error instanceof Error
          ? query.error.message
          : "Data unavailable."}
      </p>
    );
  if (query.isPending) return <p role="status">Loading authorized records…</p>;
  return <>{children}</>;
}
export function DataTable({
  rows,
  columns,
  empty = "No records in this view.",
}: {
  rows: Row[];
  columns: readonly [string, string][];
  empty?: string;
}) {
  if (!rows.length) return <p>{empty}</p>;
  return (
    <div className="management-table">
      <table>
        <thead>
          <tr>
            {columns.map(([key, label]) => (
              <th key={key} scope="col">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={String(r.id ?? r.account ?? i) + i}>
              {columns.map(([key]) => (
                <td key={key}>{display(r[key])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function LiveGate({ children }: { children: ReactNode }) {
  const feed = useLive();
  return feed.status !== "live" ? (
    <p role="status">
      Live data unavailable. Reconnecting and checking access; previous data has
      been cleared.
    </p>
  ) : (
    <>{children}</>
  );
}
export function LiveStatus({ compact = false }: { compact?: boolean } = {}) {
  const feed = useLive();
  if (compact)
    return (
      <div className="live-indicator" role="status">
        <Status
          state={
            feed.status === "live"
              ? "Online"
              : feed.status === "connecting"
                ? "Checking"
                : "Unknown"
          }
        />{" "}
        <small>
          {feed.status === "live"
            ? "Live snapshots"
            : feed.status === "connecting"
              ? "Checking access"
              : "Reconnecting"}
        </small>
      </div>
    );
  return (
    <p role="status" className="muted">
      {feed.status === "live"
        ? "Live · authenticated snapshots"
        : "Live data unavailable · reconnecting"}
    </p>
  );
}
export function useAction() {
  const task = useSubmission(),
    cache = useQueryClient(),
    { user, expire, masked } = useSession();
  const feed = useLive();
  const authority = useRef({
    masked,
    feed: feed.status,
    identity: securityIdentity(user),
  });
  authority.current = {
    masked,
    feed: feed.status,
    identity: securityIdentity(user),
  };
  const [message, setMessage] = useState("");
  async function run<T>(
    op: string,
    schema: z.ZodType<T>,
    body: object,
    after?: (v: T) => void,
    message = "Request accepted. Check current status for the result.",
  ) {
    if (authority.current.masked || authority.current.feed !== "live") return;
    const identity = securityIdentity(user);
    await task.run(async (signal) => {
      setMessage("");
      try {
        const v = await send(op, schema, body, signal);
        signal.throwIfAborted();
        // A one-time credential or operation result must never survive a lost or changed session.
        const actual = await send("me", me, {}, signal);
        signal.throwIfAborted();
        if (securityIdentity(actual) !== identity) {
          expire();
          return;
        }
        if (
          authority.current.masked ||
          authority.current.feed !== "live" ||
          authority.current.identity !== identity
        )
          return;
        after?.(v);
        setMessage(message);
      } catch (e) {
        if (e instanceof Problem && e.status === 401) expire();
        throw e;
      } finally {
        void cache.invalidateQueries({ queryKey: ["management", user.id] });
        void cache.invalidateQueries({ queryKey: ["personal", user.id] });
      }
    });
  }
  return {
    ...task,
    call: run,
    status: (
      <>
        {task.notice}
        {message && <p role="status">{message}</p>}
      </>
    ),
  };
}
export function Confirm({
  label,
  description,
  disabled = false,
  action,
  children,
  target,
}: {
  label: string;
  description: string;
  disabled?: boolean;
  action: () => void;
  children?: ReactNode;
  target?: string;
}) {
  // Capture the exact action context, not just a mutable display label.
  const signature = JSON.stringify([label, description, target]);
  const [opened, setOpened] = useState<string>();
  const open = !disabled && opened === signature;
  useEffect(() => {
    if (!open && opened !== undefined) setOpened(undefined);
  }, [open, opened]);
  const setOpen = (value: boolean) =>
    setOpened(value && !disabled ? signature : undefined);
  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger asChild>
        <Button variant="outline" disabled={disabled}>
          {label}
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content className="sheet management-dialog">
          <Dialog.Title>{label}</Dialog.Title>
          <Dialog.Description>{description}</Dialog.Description>
          {children}
          <div className="tools">
            <Dialog.Close asChild>
              <Button variant="outline">Cancel</Button>
            </Dialog.Close>
            <Button
              disabled={!open || disabled}
              onClick={() => {
                if (!open || disabled) return;
                setOpen(false);
                action();
              }}
            >
              Confirm
            </Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
export function Pager({
  offset,
  set,
  length,
}: {
  offset: number;
  set: (n: number) => void;
  length: number;
}) {
  return (
    <div className="tools">
      <Button
        variant="outline"
        disabled={!offset}
        onClick={() => set(Math.max(0, offset - 50))}
      >
        Previous
      </Button>
      <span>Page {offset / 50 + 1}</span>
      <Button
        variant="outline"
        disabled={length < 50}
        onClick={() => set(offset + 50)}
      >
        Next
      </Button>
    </div>
  );
}

export function Activity({
  rows,
  own = false,
}: {
  rows: Row[];
  own?: boolean;
}) {
  const days = new Map<string, { day: string; requests: number }>();
  for (const row of rows)
    if (typeof row.day === "string" && typeof row.requests === "number") {
      const prev = days.get(row.day);
      days.set(row.day, {
        day: row.day,
        requests: (prev?.requests ?? 0) + row.requests,
      });
    }
  const points = [...days.values()].sort((a, b) => a.day.localeCompare(b.day));
  return (
    <>
      {points.length > 0 && (
        <div
          className="management-chart"
          aria-label="Recorded requests by UTC day"
        >
          <ResponsiveContainer width="100%" height={200}>
            <BarChart data={points}>
              <CartesianGrid stroke="var(--line)" vertical={false} />
              <XAxis
                dataKey="day"
                stroke="var(--muted)"
                tickFormatter={(d) => String(d).slice(5)}
              />
              <YAxis allowDecimals={false} stroke="var(--muted)" />
              <Tooltip
                contentStyle={{
                  background: "var(--panel)",
                  color: "var(--text)",
                  border: "1px solid var(--line)",
                }}
              />
              <Bar
                dataKey="requests"
                name="Recorded requests"
                fill="var(--muted)"
              />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
      {own ? (
        <OwnActivityTable rows={rows} />
      ) : (
        <DataTable
          rows={rows}
          columns={[
            ["day", "UTC day"],
            ["server_id", "Server"],
            ["requests", "Requests"],
            ["completed", "Completed"],
            ["failed", "Failed"],
          ]}
          empty="No recorded aggregate rows in the current projection."
        />
      )}
    </>
  );
}

function OwnActivityTable({
  rows,
  measurements = false,
}: {
  rows: Row[];
  measurements?: boolean;
}) {
  if (!rows.length)
    return <p>No recorded aggregate rows in the current projection.</p>;
  const columns = measurements
    ? [
        ["measured_tokens", "Measured tokens"],
        ["measured_samples", "Measured samples"],
        ["charged", "Charged tokens"],
        ["avg_wall_s", "Wall · s"],
        ["wall_samples", "Wall samples"],
        ["avg_inference_s", "Inference · s"],
        ["inference_samples", "Inference samples"],
      ]
    : [
        ["requests", "Requests"],
        ["completed", "Completed"],
        ["failed", "Failed"],
      ];
  return (
    <div className="management-table activity-table">
      <table>
        <thead>
          <tr>
            <th scope="col">UTC day</th>
            {columns.map(([key, label]) => (
              <th scope="col" key={key}>
                {label}
              </th>
            ))}
            <th scope="col">Details</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={String(r.day) + String(r.server_id) + i}>
              <td>{display(r.day)}</td>
              {columns.map(([key]) => (
                <td key={key} title={display(r[key])}>
                  {key.startsWith("avg_") && typeof r[key] === "number"
                    ? duration(r[key])
                    : typeof r[key] === "number"
                      ? r[key].toLocaleString("en-US")
                      : display(r[key])}
                </td>
              ))}
              <td>
                <details>
                  <summary title={display(r.server_id)}>
                    {typeof r.server_id === "string"
                      ? shortRef(r.server_id)
                      : "Details"}
                  </summary>
                  <Exact label="server ID" value={r.server_id} />
                  {measurements && (
                    <p>
                      Exact wall: {display(r.avg_wall_s)} s · Exact inference:{" "}
                      {display(r.avg_inference_s)} s
                    </p>
                  )}
                </details>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function FleetActivity({
  view,
  server,
}: {
  view: "own" | "shared" | "private";
  server?: string;
}) {
  const [period, setPeriod] = useState(7);
  const [source, setSource] = useState("");
  const [outcome, setOutcome] = useState("");
  const [model, setModel] = useState("");
  const [appliedModel, setAppliedModel] = useState("");
  const now = new Date();
  const end = now.toISOString().slice(0, 10);
  const start = new Date(now.getTime() - (period - 1) * 86400000)
    .toISOString()
    .slice(0, 10);
  const q = useManaged(
    "fleet-activity",
    activityRows,
    {
      view,
      start,
      end,
      ...(server ? { server } : {}),
      ...(source ? { source } : {}),
      ...(outcome ? { outcome } : {}),
      ...(appliedModel ? { model: appliedModel } : {}),
    },
    true,
    15000,
  );
  return (
    <>
      <div className={view !== "private" ? "activity-filters" : "tools"}>
        <label>
          UTC period{" "}
          <select
            value={period}
            onChange={(e) => setPeriod(Number(e.target.value))}
          >
            {[7, 30, 90, 365].map((n) => (
              <option key={n} value={n}>
                Last {n} days
              </option>
            ))}
          </select>
        </label>
        {view !== "private" && (
          <>
            <label>
              Source{" "}
              <select
                value={source}
                onChange={(e) => setSource(e.target.value)}
              >
                <option value="">All sources</option>
                <option value="api">API</option>
                <option value="playground">Playground</option>
              </select>
            </label>
            <label>
              Outcome{" "}
              <select
                value={outcome}
                onChange={(e) => setOutcome(e.target.value)}
              >
                <option value="">All outcomes</option>
                {[
                  "completed",
                  "failed",
                  "cancelled",
                  "queued",
                  "running",
                  "rejected",
                ].map((v) => (
                  <option key={v} value={v}>
                    {human(v)}
                  </option>
                ))}
              </select>
            </label>
            <form
              className="exact-model-filter"
              onSubmit={(e) => {
                e.preventDefault();
                setAppliedModel(model.trim());
              }}
            >
              <label>
                Exact model{" "}
                <input
                  value={model}
                  maxLength={128}
                  onChange={(e) => setModel(e.target.value)}
                />
              </label>
              <Button variant="outline">Apply model</Button>
            </form>
          </>
        )}
      </div>
      {view !== "private" && (
        <p className="scope-note">
          Applied model: {appliedModel || "All models"} · {start} through {end}{" "}
          UTC{model.trim() !== appliedModel ? " · Model changes pending" : ""}
        </p>
      )}
      <QueryState query={q}>
        {q.isFetching ? (
          <p role="status">Refreshing scoped activity…</p>
        ) : (
          q.data && (
            <>
              <Activity rows={q.data} own />
              {view !== "private" && (
                <>
                  <h3>Tokens and latency</h3>
                  <OwnActivityTable rows={q.data} measurements />
                </>
              )}
            </>
          )
        )}
      </QueryState>
    </>
  );
}
