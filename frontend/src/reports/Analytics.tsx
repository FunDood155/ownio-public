import { useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  type Filters,
  type Metrics,
  type Summary,
  number,
  duration,
  days,
  label,
  ref,
  short,
  message,
} from "./contracts";
import { accountUsage } from "../api/client";
import { useOwned } from "./transport";
import { Status } from "../features/Website";
import { ReportLink } from "./ReportLink";

export function Capacity() {
  const q = useOwned("usage", accountUsage),
    u = q.data;
  return (
    <section className="panel live-quota">
      <div className="row">
        <h2>Current capacity</h2>
        <button
          className="text-link"
          onClick={() => q.refetch()}
          disabled={q.isFetching}
        >
          Update
        </button>
      </div>
      {q.error ? (
        <p role="alert">{message(q.error)}</p>
      ) : !u ? (
        <p>Checking limits…</p>
      ) : "schema" in u ? (
        <>
          <div className="quota-grid">
            <div>
              <small>Rolling 60 seconds (shared limit)</small>
              <strong>
                {number(u.rpm_used)} / {number(u.shared_rpm)}
              </strong>
            </div>
            <div>
              <small>Standard daily requests</small>
              <strong>
                {number(u.daily_used)} /{" "}
                {u.daily_limit === null ? "Unlimited" : number(u.daily_limit)}
              </strong>
            </div>
            <div>
              <small>Standard charged tokens</small>
              <strong>
                {number(u.charged_tokens)} /{" "}
                {u.token_limit === null ? "Unlimited" : number(u.token_limit)}
              </strong>
            </div>
          </div>
          <p>
            <Status
              state={
                u.quota_eligible === undefined
                  ? "unknown"
                  : u.outstanding
                    ? u.outstanding.outcome
                    : u.quota_eligible
                      ? "Within quota"
                      : "limited"
              }
            />
            {" · "}
            {u.quota_eligible === undefined
              ? "Inference eligibility, outstanding work and retry times unavailable in this response."
              : u.outstanding
                ? "Outstanding work · " + u.outstanding.model
                : "No outstanding work"}
            {u.personal_rpm !== null &&
              " · Personal-route RPM limit: " + number(u.personal_rpm)}
            {u.rpm_retry_utc && " · Retry " + short(u.rpm_retry_utc) + " UTC"}
            {u.reservation !== undefined &&
              " · " +
                number(u.reservation) +
                " tokens reserved per standard admission."}
          </p>
        </>
      ) : (
        <>
          <div className="quota-grid">
            {(["rpm", "daily", "tokens"] as const).map((key, i) => (
              <div key={key}>
                <small>
                  {
                    [
                      "Rolling 60 seconds",
                      "Daily requests",
                      "Daily charged tokens",
                    ][i]
                  }
                </small>
                <strong>
                  {number(u.used[key])} / {number(u.limits[key])}
                </strong>
                <small>{number(u.remaining[key])} remaining</small>
              </div>
            ))}
          </div>
          <p>
            Shared across API and Playground · Daily reset{" "}
            {short(u.used.reset_utc)} UTC.{" "}
            {u.rpm_retry_utc &&
              "Rolling window retry " + short(u.rpm_retry_utc) + " UTC. "}
            Each admission reserves {number(u.reservation)} tokens. Rejected
            rows do not consume quota. Current usage includes admitted requests
            across all filters.
          </p>
          <p>
            {u.outstanding
              ? label(u.outstanding.outcome) +
                " · " +
                u.outstanding.model +
                " · " +
                number(u.outstanding.charged) +
                " tokens held"
              : "No outstanding work"}{" "}
            ·{" "}
            {u.quota_eligible
              ? "Quota available"
              : "Quota or work limit reached"}
          </p>
        </>
      )}
    </section>
  );
}
function Breakdown({
  title,
  rows,
  cut,
}: {
  title: string;
  rows: [string, Metrics, Filters][];
  cut: string;
}) {
  const [limit, show] = useState(8);
  return (
    <section className="panel breakdown">
      <h2>{title}</h2>
      <table>
        <thead>
          <tr>
            <th>History</th>
            <th>Requests</th>
            <th>Charged tokens</th>
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, limit).map(([name, r, f], i) => (
            <tr key={i}>
              <td>
                <ReportLink filters={f} cut={cut}>
                  {name}
                </ReportLink>
              </td>
              <td>{number(r.requests)}</td>
              <td>{number(r.charged)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > limit && (
        <button className="text-link" onClick={() => show(limit + 25)}>
          Show more
        </button>
      )}
    </section>
  );
}
export default function Analytics({
  a,
  f,
  names,
}: {
  a: Summary;
  f: Filters;
  names: Map<string, string>;
}) {
  const t = a.totals,
    series = days(a);
  const pending = a.outcomes.reduce(
    (s, r) => s + (["queued", "running"].includes(r.outcome) ? r.requests : 0),
    0,
  );
  return (
    <>
      <section className="metrics report-metrics">
        {[
          [
            "Recorded requests",
            number(t.requests),
            number(pending) +
              " pending · " +
              number(t.requests - pending) +
              " terminal",
          ],
          [
            "Measured tokens",
            number(t.total_tokens),
            number(t.measured_samples) +
              " of " +
              number(t.requests) +
              " measured",
          ],
          ["Charged tokens", number(t.charged), "Includes outstanding holds"],
          [
            "Gateway wall · avg",
            t.avg_wall_s == null ? "—" : duration(t.avg_wall_s) + " s",
            number(t.wall_samples) + " samples",
          ],
        ].map(([name, value, hint]) => (
          <div key={name}>
            <small>{name}</small>
            <strong
              title={
                name === "Gateway wall · avg" && t.avg_wall_s != null
                  ? String(t.avg_wall_s) + " s"
                  : undefined
              }
            >
              {value}
            </strong>
            <small>{hint}</small>
          </div>
        ))}
      </section>
      <div className="timing-strip">
        <span>
          Input tokens <b>{number(t.prompt_tokens)}</b>
        </span>
        <span>
          Output tokens <b>{number(t.completion_tokens)}</b>
        </span>
        <span>
          Inference · avg{" "}
          <b
            title={
              t.avg_inference_s == null
                ? "Unavailable"
                : String(t.avg_inference_s) + " s"
            }
          >
            {t.avg_inference_s === null
              ? "—"
              : duration(t.avg_inference_s) + " s"}
          </b>{" "}
          ({number(t.inference_samples)} samples)
        </span>
      </div>
      <details className="measurement-notes">
        <summary>Measurement coverage and charges</summary>
        <p>
          — means unavailable. Input and output can have different coverage.
          Only paired measurements contribute to total tokens. Dispatched work
          without final measurements may retain a conservative charge.
        </p>
      </details>
      {t.requests === 0 ? (
        <div className="panel no-data">
          <h2>No recorded activity</h2>
          <p>
            Try a wider range or reset the filters. Early refusals may have no
            stored record.
          </p>
        </div>
      ) : (
        <>
          <section className="panel report-chart">
            <div className="row">
              <h2>Daily requests</h2>
              <small>Recorded by admission · UTC</small>
            </div>
            <div aria-hidden="true" style={{ height: 196, minWidth: 0 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart
                  data={series}
                  margin={{ top: 18, right: 12, bottom: 0, left: 0 }}
                >
                  <CartesianGrid
                    vertical={false}
                    stroke="var(--line)"
                    strokeDasharray="3 4"
                  />
                  <XAxis
                    dataKey="date"
                    tickFormatter={(v) => v.slice(5)}
                    minTickGap={25}
                    tickLine={false}
                    axisLine={false}
                    tick={{ fill: "var(--muted)", fontSize: 12 }}
                  />
                  <YAxis
                    allowDecimals={false}
                    width={42}
                    axisLine={false}
                    tickLine={false}
                    tick={{ fill: "var(--muted)", fontSize: 12 }}
                  />
                  <Tooltip
                    cursor={{ fill: "var(--soft)" }}
                    contentStyle={{
                      background: "var(--panel)",
                      borderColor: "var(--line)",
                      borderRadius: 8,
                    }}
                  />
                  <Bar
                    dataKey="requests"
                    name="Requests"
                    fill="var(--accent)"
                    radius={[4, 4, 0, 0]}
                    maxBarSize={48}
                    isAnimationActive={false}
                  />
                </BarChart>
              </ResponsiveContainer>
            </div>
            <details>
              <summary>Daily values and history</summary>
              {series.map((r) => (
                <div className="row" key={r.date}>
                  {r.requests === null ? (
                    r.date
                  ) : (
                    <ReportLink
                      filters={{
                        ...f,
                        period: "custom",
                        start: r.date,
                        end: r.date,
                      }}
                      cut={a.as_of}
                    >
                      {r.date}
                    </ReportLink>
                  )}
                  <span>
                    {r.requests === null
                      ? "Outside coverage"
                      : number(r.requests) + " requests"}
                  </span>
                </div>
              ))}
            </details>
          </section>
          <div className="report-grid">
            <Breakdown
              cut={a.as_of}
              title="Models"
              rows={a.models.map((r) => [r.model, r, { ...f, model: r.model }])}
            />
            <Breakdown
              cut={a.as_of}
              title="API keys"
              rows={a.keys.map((r) =>
                r.key_id
                  ? [
                      names.get(r.key_id) ?? ref(r.key_id),
                      r,
                      { ...f, key_id: r.key_id },
                    ]
                  : ["No key · Playground", r, { ...f, source: "playground" }],
              )}
            />
            <Breakdown
              cut={a.as_of}
              title="Sources"
              rows={a.sources.map((r) => [
                label(r.source),
                r,
                { ...f, source: r.source },
              ])}
            />
            <Breakdown
              cut={a.as_of}
              title="Outcomes"
              rows={a.outcomes.map((r) => [
                label(r.outcome),
                r,
                { ...f, outcome: r.outcome },
              ])}
            />
          </div>
        </>
      )}
    </>
  );
}
