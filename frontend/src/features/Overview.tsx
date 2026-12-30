import { ReportLink } from "../reports/ReportLink";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AreaChart,
  Area,
  CartesianGrid,
  XAxis,
  YAxis,
  Tooltip,
  ResponsiveContainer,
} from "recharts";
import {
  Activity,
  ArrowUpRight,
  Box,
  Coins,
  KeyRound,
  RefreshCw,
} from "lucide-react";
import type { z } from "zod";
import {
  analytics,
  catalog,
  me,
  Problem,
  recent,
  send,
  accountUsage,
} from "../api/client";
import { useSession, securityIdentity } from "../app/session";
import { Button } from "../components/ui/Button";
import { ThemeButton } from "../layouts/Shell";
import { refreshDelay, Status, time, useExpired } from "./Website";

const num = (n: number) => n.toLocaleString("en-US");
export function week(data: z.infer<typeof analytics>) {
  const first = Date.parse(data.start);
  return Array.from({ length: 7 }, (_, i) => {
    const t = first + i * 86400000;
    const day = new Date(t).toISOString().slice(0, 10);
    const missing =
      data.partial &&
      (!data.account_created ||
        t + 86400000 <= Date.parse(data.account_created));
    return {
      day,
      label: new Date(t).toLocaleDateString("en-US", {
        month: "short",
        day: "numeric",
        timeZone: "UTC",
      }),
      requests:
        data.days.find((d) => d.day === day)?.requests ?? (missing ? null : 0),
    };
  });
}
function Trend({ data }: { data: z.infer<typeof analytics> }) {
  const rows = week(data);
  return (
    <>
      <div className="trend-head">
        <strong>{num(data.totals.requests)}</strong>{" "}
        {data.totals.requests === 1 ? "request" : "requests"} <span>·</span>{" "}
        {data.totals.total_tokens === null
          ? "No token measurements"
          : num(data.totals.total_tokens) + " measured tokens"}{" "}
      </div>
      {data.totals.requests ? (
        <div className="chart">
          <ResponsiveContainer width="100%" height="100%" minWidth={1}>
            <AreaChart
              data={rows}
              margin={{ left: 0, right: 25, top: 12, bottom: 0 }}
            >
              <CartesianGrid
                vertical={false}
                stroke="var(--line)"
                strokeDasharray="3 5"
              />
              <XAxis
                tick={{ fill: "var(--muted)", fontSize: 12 }}
                minTickGap={15}
                tickMargin={8}
                axisLine={false}
                tickLine={false}
                dataKey="label"
              />
              <YAxis
                tick={{ fill: "var(--muted)", fontSize: 12 }}
                allowDecimals={false}
                width={40}
                axisLine={false}
                tickLine={false}
              />
              <Tooltip
                contentStyle={{
                  background: "var(--panel)",
                  border: "1px solid var(--border)",
                  borderRadius: 8,
                }}
              />
              <Area
                type="linear"
                dataKey="requests"
                isAnimationActive={false}
                fill="var(--accent)"
                fillOpacity={0.09}
                stroke="var(--accent)"
                strokeWidth={2}
                dot={{ r: 3, fill: "var(--accent)" }}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <p className="empty">
          No requests yet. Your daily activity will appear here.
        </p>
      )}
      {data.partial && (
        <small>
          {data.account_created
            ? "Partial period · account created during this window."
            : "Partial period · account creation date unavailable."}
        </small>
      )}
      <details>
        <summary>Daily values (UTC)</summary>
        {rows.map((r) => (
          <div key={r.day} className="row">
            <time>{r.day}</time>
            {r.requests ?? "Outside coverage"}
          </div>
        ))}
        <small>
          Includes recorded rejections. {data.totals.measured_samples}{" "}
          {data.totals.measured_samples === 1 ? "request" : "requests"} with
          token measurements.
        </small>
      </details>
    </>
  );
}
function usePanel<T>(op: string, schema: z.ZodType<T>, period?: string) {
  const { user, expire, refreshIdentity } = useSession();
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["personal", user.id, op],
    queryFn: async ({ signal }) => {
      const result = await send(op, schema, period ? { period } : {}, signal);
      // Validate the cookie identity again before publishing any private result.
      signal.throwIfAborted();
      const current = await client.fetchQuery({
        queryKey: ["personal", user.id, "identity"],
        queryFn: ({ signal }) => send("me", me, {}, signal),
        staleTime: 0,
      });
      signal.throwIfAborted();
      if (securityIdentity(current) !== securityIdentity(user)) {
        refreshIdentity();
        throw new Problem(409, "Account changed.");
      }
      return result;
    },
    refetchInterval: (q) =>
      q.state.error instanceof Problem && q.state.error.wait
        ? false
        : refreshDelay(q.state.error ? q.state.errorUpdateCount : 0),
  });
  useEffect(() => {
    if (query.error instanceof Problem && query.error.status === 401) expire();
  }, [expire, query.error]);
  const [done, finish] = useState(0);
  const wait = query.error instanceof Problem ? query.error.wait : 0;
  const cooling = wait > 0 && done !== query.errorUpdatedAt;
  useEffect(() => {
    if (!cooling) return;
    const t = setTimeout(() => finish(query.errorUpdatedAt), wait * 1000);
    return () => clearTimeout(t);
  }, [cooling, wait, query.errorUpdatedAt]);
  const message = query.isError ? (
    <p role="alert">
      {query.data ? "Out of date. " : ""}
      {query.error.message}{" "}
      <button
        className="text-link"
        onClick={() => query.refetch()}
        disabled={query.isFetching || cooling}
      >
        {cooling ? "Please wait" : "Retry"}
      </button>
    </p>
  ) : query.isPending ? (
    <p role="status">Loading…</p>
  ) : null;
  return {
    data: query.data,
    message,
    updated: query.dataUpdatedAt,
    busy: query.isFetching || cooling,
    error: query.isError,
  };
}
function Meter({
  label,
  used,
  limit,
  left,
}: {
  label: string;
  used: number;
  limit: number;
  left: number;
}) {
  return (
    <div className="meter">
      <div className="row">
        {label}
        <span>
          {num(used)} / {num(limit)}
        </span>
      </div>
      {limit > 0 && (
        <progress
          aria-label={label}
          value={Math.min(used, limit)}
          max={limit}
        />
      )}
      <small>{num(left)} remaining</small>
    </div>
  );
}
export default function Overview() {
  const { user } = useSession(),
    cache = useQueryClient();
  const models = usePanel("catalog", catalog),
    quota = usePanel("usage", accountUsage),
    trend = usePanel("analytics", analytics, "7d"),
    list = usePanel("requests", recent, "7d");
  const v3 = quota.data && "schema" in quota.data ? quota.data : undefined,
    q = quota.data && !("schema" in quota.data) ? quota.data : undefined,
    m = models.data,
    rows = list.data?.items.slice(0, 5);
  const [busy, set] = useState(false);
  const available = m?.models.filter((x) => x.state === "available").length;
  const expired = useExpired(
    Math.min(models.updated, m ? Date.parse(m.as_of) : Infinity),
  );
  const unknown =
    !m ||
    models.error ||
    expired ||
    ["unknown", "stale", "unavailable"].includes(m.state);
  const state = !m || models.error ? "unknown" : expired ? "stale" : m.state;
  return (
    <div className="developer-overview">
      <div className="row page-head">
        <h1>Overview</h1>
        <div className="tools">
          <Button
            variant="outline"
            disabled={busy || [models, quota, trend, list].some((p) => p.busy)}
            onClick={async () => {
              set(true);
              await cache.refetchQueries({
                queryKey: ["personal", user.id],
                type: "active",
              });
              set(false);
            }}
          >
            <RefreshCw />
            Refresh
          </Button>
          <div className="desktop">
            <ThemeButton />
          </div>
        </div>
      </div>
      <div className="intro row">
        <span className="truncate">Welcome, {user.display_name}</span>
        <small>All times UTC</small>
      </div>
      <Link className="open-play" to="/console/playground">
        Open Playground <ArrowUpRight size={16} />
      </Link>
      <section className="metrics">
        <div>
          <span className="tools">
            <Box />
            Available models
          </span>
          <strong>
            {unknown ? "—" : available}{" "}
            <small>/ {models.error ? "—" : (m?.models.length ?? "—")}</small>
          </strong>
          <Link className="tools" to="/console/models">
            <Status state={state} />
            <ArrowUpRight />
          </Link>
          {!models.error && m && <small>Checked {time(m.as_of)}</small>}
          {models.message}
        </div>
        {(
          [
            ["daily", "Daily requests", Activity],
            ["tokens", "Charged tokens", Coins],
            ["keys", "Active API keys", KeyRound],
          ] as const
        ).map(([k, title, Icon]) => (
          <div key={k}>
            <span className="tools">
              <Icon />
              {k === "keys" ? (
                <Link className="text-link" to="/console/keys">
                  {title}
                </Link>
              ) : (
                title
              )}
            </span>
            <strong>
              {q
                ? num(q.used[k])
                : v3
                  ? num(
                      k === "daily"
                        ? v3.daily_used
                        : k === "tokens"
                          ? v3.charged_tokens
                          : v3.used.keys,
                    )
                  : "—"}
            </strong>
            <small>
              {q
                ? num(q.remaining[k]) + " of " + num(q.limits[k]) + " remaining"
                : v3
                  ? k === "keys"
                    ? num(v3.remaining.keys) +
                      " of " +
                      num(v3.key_limit) +
                      " remaining"
                    : (k === "daily" ? v3.daily_limit : v3.token_limit) === null
                      ? "No daily limit"
                      : "Standard-route limit: " +
                        num((k === "daily" ? v3.daily_limit : v3.token_limit)!)
                  : "Waiting for usage"}
            </small>
          </div>
        ))}
      </section>
      {quota.message}
      <div className="duo">
        <section className="panel">
          <div className="row">
            <h2>Request activity</h2>
            <div className="tools section-actions">
              <small>Last 7 days</small>
              <ReportLink analytics>Analytics</ReportLink>
            </div>
          </div>
          {trend.message}
          {trend.data && <Trend data={trend.data} />}
        </section>
        <section className="panel capacity">
          <h2>Account capacity</h2>
          {v3 && (
            <>
              <p>
                <Status
                  state={
                    quota.error || v3.quota_eligible === undefined
                      ? "unknown"
                      : v3.outstanding
                        ? v3.outstanding.outcome
                        : v3.quota_eligible
                          ? "Within quota"
                          : "limited"
                  }
                />
                {quota.error || v3.quota_eligible === undefined
                  ? " · Inference eligibility unavailable in this response."
                  : v3.outstanding
                    ? " · Outstanding work " + v3.outstanding.model
                    : " · Shared route"}
              </p>
              <Meter
                label="Rolling 60 seconds · shared limit"
                used={v3.rpm_used}
                limit={v3.shared_rpm}
                left={Math.max(0, v3.shared_rpm - v3.rpm_used)}
              />
              {v3.personal_rpm !== null && (
                <small>Personal-route RPM limit: {num(v3.personal_rpm)}</small>
              )}
              {v3.rpm_retry_utc && (
                <small>Rolling retry {time(v3.rpm_retry_utc)}</small>
              )}
              {v3.reservation !== undefined && (
                <small>
                  {num(v3.reservation)} tokens reserved per standard admission.
                  Rejected attempts don’t use quota.
                </small>
              )}
            </>
          )}
          {q && (
            <>
              <p>
                <Status
                  state={
                    quota.error
                      ? "unknown"
                      : q.outstanding
                        ? q.outstanding.outcome
                        : q.quota_eligible
                          ? "Within quota"
                          : "limited"
                  }
                />
                {!quota.error &&
                  q.outstanding &&
                  " · " +
                    num(q.outstanding.charged) +
                    " tokens reserved · " +
                    q.outstanding.model}
                {quota.error && " · Eligibility unknown"}
                {!quota.error &&
                  !q.outstanding &&
                  !q.quota_eligible &&
                  " · Quota currently insufficient"}
              </p>
              {(["rpm", "daily", "tokens"] as const).map((k, i) => (
                <Meter
                  key={k}
                  label={
                    ["Rolling minute", "Daily requests", "Daily tokens"][i]
                  }
                  used={q.used[k]}
                  limit={q.limits[k]}
                  left={q.remaining[k]}
                />
              ))}
              <small>
                Daily reset {time(q.used.reset_utc)} · {num(q.reservation)}{" "}
                tokens reserved per request. Rejected attempts don’t use quota.
                {q.rpm_retry_utc &&
                  " Retry after " +
                    new Date(q.rpm_retry_utc).toISOString().slice(11, 19) +
                    " UTC."}
              </small>
            </>
          )}
        </section>
      </div>
      <section className="panel recent">
        <div className="row">
          <h2>Recent requests</h2>
          <div className="tools section-actions">
            <small>Last 7 days</small>
            <ReportLink>View history</ReportLink>
          </div>
        </div>
        {list.message}
        {rows &&
          (rows.length ? (
            <>
              <div className="request headings">
                <span>Time (UTC)</span>
                <span>Model</span>
                <span>Source</span>
                <span>Status</span>
                <span>Measured tokens</span>
              </div>
              {rows.map((r) => (
                <div key={r.id} className="request">
                  <time>
                    {new Date(r.admitted)
                      .toISOString()
                      .slice(5, 16)
                      .replace("T", " · ")}
                  </time>
                  <code>
                    <ReportLink request={r.id} admitted={r.admitted}>
                      {r.model}
                    </ReportLink>
                  </code>
                  <span>{r.source === "api" ? "API" : "Playground"}</span>
                  <Status state={r.outcome} />
                  <span>
                    {r.total_tokens === null ? "—" : num(r.total_tokens)}
                    <span className="mobile"> tokens</span>
                  </span>
                </div>
              ))}
            </>
          ) : (
            <p className="empty">No recorded requests in this period.</p>
          ))}
        {list.data?.partial && (
          <small>
            Coverage may be partial; account creation date may be unavailable.
          </small>
        )}
      </section>
    </div>
  );
}
