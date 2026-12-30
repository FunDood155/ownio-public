import { useLayoutEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { Download, RefreshCw } from "lucide-react";
import { Button } from "../components/ui/Button";
import { useSession } from "../app/session";
import { ThemeButton } from "../layouts/Shell";
import { Status } from "../features/Website";
import { catalog, Problem } from "../api/client";
import {
  aggregate,
  initial,
  normalize,
  outcomes,
  page,
  number,
  duration,
  short,
  utc,
  ref,
  message,
  label,
  type WindowInfo,
  type Filters,
  type Page,
} from "./contracts";
import { useDirectory, useOwned, csv } from "./transport";
import { ReportLink, take } from "./ReportLink";
import Analytics, { Capacity } from "./Analytics";
import Detail from "./Detail";

function Export({ f, w }: { f: Filters; w: WindowInfo }) {
  const { user, expire, masked } = useSession(),
    controller = useRef<AbortController | null>(null);
  const [busy, lock] = useState(false),
    [status, tell] = useState("");
  useLayoutEffect(() => {
    const stop = () => controller.current?.abort();
    window.addEventListener("pagehide", stop);
    document.addEventListener("visibilitychange", stop);
    return () => {
      stop();
      window.removeEventListener("pagehide", stop);
      document.removeEventListener("visibilitychange", stop);
    };
  }, []);
  useLayoutEffect(() => {
    if (masked) controller.current?.abort();
  }, [masked]);
  async function download() {
    if (controller.current || masked) return;
    const c = (controller.current = new AbortController());
    lock(true);
    tell("");
    try {
      const rows = await csv(user.id, f, w, c.signal);
      tell(
        "Download requested · " +
          number(rows) +
          " rows · " +
          (w.partial ? "Partial" : "Full") +
          " account coverage",
      );
    } catch (e) {
      if (c.signal.aborted) return;
      if (e instanceof Problem && e.status === 401) expire();
      else
        tell(
          e instanceof Problem
            ? message(e)
            : "Download interrupted or invalid. Refresh the report before trying again.",
        );
    } finally {
      controller.current = null;
      lock(false);
    }
  }
  return (
    <div className="export-block">
      <Button
        variant="outline"
        onClick={download}
        disabled={busy || masked}
        aria-describedby="export-privacy"
      >
        <Download />
        {busy ? "Preparing…" : "Export CSV"}
      </Button>
      {status && <p role="status">{status}</p>}
    </div>
  );
}
type Marker = { cursor?: string; cut?: string; last?: string };
function History({
  data,
  index,
  next,
  previous,
  open,
}: {
  data: Page;
  index: number;
  next?: () => void;
  previous?: () => void;
  open: (id: string, admitted: string) => void;
}) {
  const rows = data.items.slice(index * 10, index * 10 + 10);
  return (
    <>
      <div className="history-list">
        <div className="history-row headings">
          {[
            "Admission · UTC",
            "Model",
            "Source",
            "Outcome",
            "Tokens",
            "Wall · s",
          ].map((x) => (
            <span key={x}>{x}</span>
          ))}
        </div>
        {rows.map((r) => (
          <button
            className="history-row"
            key={r.id}
            onClick={() => open(r.id, r.admitted)}
          >
            <time>{short(r.admitted)}</time>
            <code>{r.model}</code>
            <span>
              {label(r.source)}
              {r.key_ref && <small>{r.key_ref}</small>}
            </span>
            <Status state={r.outcome} />
            <span>
              <small>Measured tokens </small>
              {number(r.total_tokens)}
            </span>
            <span
              title={
                r.timings.wall_s == null
                  ? "Unavailable"
                  : String(r.timings.wall_s) + " s"
              }
            >
              <small>Wall · s </small>
              {duration(r.timings.wall_s)}
            </span>
          </button>
        ))}
        {!data.items.length && (
          <p className="no-data">
            No matching requests. Reset filters or choose another UTC period.
            Only retained metadata is available.
          </p>
        )}
      </div>
      <div className="row">
        <Button variant="outline" disabled={!previous} onClick={previous}>
          Newer
        </Button>
        <small>{rows.length} shown · select a row for details</small>
        <Button variant="outline" disabled={!next} onClick={next}>
          Older
        </Button>
      </div>
    </>
  );
}
export default function Reports({ history }: { history: boolean }) {
  const { user } = useSession(),
    location = useLocation();
  const [jump] = useState(() => take(user.id, location.state));
  const [applied, set] = useState<Filters>(jump?.filters ?? initial),
    [draft, edit] = useState(applied),
    [detail, open] = useState<{ id: string; admitted?: string } | undefined>(
      jump?.request ? { id: jump.request, admitted: jump.admitted } : undefined,
    );
  const [slice, setSlice] = useState(0);
  const [stack, move] = useState<Marker[]>([{ cut: jump?.cut }]),
    [epoch, bump] = useState(0),
    [problem, warn] = useState("");
  const mark = stack.at(-1)!;
  const f = applied;
  const dir = useDirectory(),
    inventory = useOwned("catalog", catalog);
  const names = dir.data ?? new Map<string, string>();
  const request = { ...f, ...(mark.cut && { as_of: mark.cut }) };
  const summary = useOwned("analytics", aggregate, request, !history);
  const list = useOwned(
    "requests",
    page,
    { ...request, ...(mark.cursor && { cursor: mark.cursor }) },
    history,
  );
  const current = history ? list : summary;
  const w = current.isFetching ? undefined : current.data;
  const inconsistent =
    w &&
    ((mark.cut && w.as_of !== mark.cut) ||
      (history &&
        list.data &&
        ((list.data.next && stack.some((m) => m.cursor === list.data?.next)) ||
          list.data.items.some((r) => r.id === mark.last))));
  const models = new Set([
    ...(inventory.data?.models ?? []).map((m) => m.id),
    ...(summary.data?.models ?? []).map((m) => m.model),
    ...(list.data?.items ?? []).map((r) => r.model),
  ]);
  if (f.model) models.add(f.model);
  const choices = new Map(names);
  for (const k of [
    ...(summary.data?.keys ?? []),
    ...(list.data?.items ?? []),
    f,
  ])
    if (k.key_id && !choices.has(k.key_id))
      choices.set(k.key_id, ref(k.key_id));
  function apply(next: Filters) {
    try {
      const valid = normalize(next, undefined, history ? 90 : 367);
      warn("");
      open(undefined);
      edit(valid);
      set(valid);
      move([{}]);
      setSlice(0);
      bump((n) => n + 1);
      if (
        JSON.stringify(f) === JSON.stringify(valid) &&
        !mark.cut &&
        !mark.cursor
      )
        void current.refetch();
      void dir.refetch();
      void inventory.refetch();
    } catch (e) {
      warn((e as Error).message);
    }
  }
  function select(
    name: keyof Filters,
    values: [string, string][],
    all?: string,
  ) {
    return (
      <select
        value={draft[name] ?? ""}
        onChange={(e) => {
          const v = e.target.value,
            next = { ...draft };
          if (!v) delete next[name];
          else Object.assign(next, { [name]: v });
          warn("");
          if (name === "source" && v === "playground" && next.key_id) {
            delete next.key_id;
            warn("Key cleared because Playground uses your session.");
          }
          if (name === "key_id" && v && next.source === "playground") {
            next.source = "api";
            warn("Source changed to API for this key.");
          }
          edit(next);
        }}
      >
        {all && <option value="">{all}</option>}
        {values.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    );
  }
  const dirty = JSON.stringify(draft) !== JSON.stringify(f);
  const scope = [
    {
      today: "Today",
      "7d": "Last 7 days",
      "30d": "Last 30 days",
      "90d": "Last 90 days",
      custom: f.start + " through " + f.end,
    }[f.period],
    f.model,
    f.key_id ? (names.get(f.key_id) ?? ref(f.key_id)) : undefined,
    f.source && label(f.source),
    f.outcome && label(f.outcome),
  ].filter(Boolean);
  const activeFilters = [f.model, f.key_id, f.source, f.outcome].filter(
    Boolean,
  ).length;
  const ready = !!w && !current.error && !inconsistent;
  const retained =
    ready && Date.parse(w.start) >= Date.parse(w.retention_floor);
  const canExport = retained && !dirty && !current.isFetching;
  function older() {
    const data = list.data;
    if (!data) return;
    if ((slice + 1) * 10 < data.items.length) setSlice(slice + 1);
    else if (data.next) {
      move([
        ...stack.slice(-49).map((m) => ({ ...m, cut: data.as_of })),
        { cursor: data.next, cut: data.as_of, last: data.items.at(-1)?.id },
      ]);
      setSlice(0);
    }
  }
  function newer() {
    if (slice > 0) setSlice(slice - 1);
    else if (stack.length > 1) {
      move(stack.slice(0, -1));
      // A preceding server page with a cursor always contains 50 rows.
      setSlice(4);
    }
  }
  return (
    <div className="reports">
      <div className="row page-head">
        <h1>{history ? "Request history" : "Analytics"}</h1>
        <div className="tools">
          <Button
            variant="outline"
            disabled={current.isFetching}
            onClick={() => apply(f)}
          >
            <RefreshCw />
            Refresh
          </Button>
          {ready && (history || retained) && (
            <ReportLink analytics={history} filters={f} cut={w.as_of}>
              {history ? "View analytics" : "View history"}
            </ReportLink>
          )}
          {canExport && <Export key={epoch + ":" + stack.length} f={f} w={w} />}
          <div className="desktop">
            <ThemeButton />
          </div>
        </div>
      </div>
      <p className="intro">
        {history
          ? "Inspect your request metadata. Prompts and responses are excluded."
          : "Explore your personal usage across API keys and Playground. Daily summaries can include archived requests; detail and CSV cover retained requests only (90 days)."}
      </p>
      <form
        className="report-filters"
        onSubmit={(e) => {
          e.preventDefault();
          apply(draft);
        }}
      >
        <label>
          Period · UTC
          {select("period", [
            ["today", "Today"],
            ["7d", "Last 7 days"],
            ["30d", "Last 30 days"],
            ["90d", "Last 90 days"],
            ["custom", "Custom"],
          ])}
        </label>
        {draft.period === "custom" &&
          (["start", "end"] as const).map((k) => (
            <label key={k}>
              {k === "start" ? "From" : "Through"}
              <input
                type="date"
                value={draft[k] ?? ""}
                onChange={(e) => edit({ ...draft, [k]: e.target.value })}
              />
            </label>
          ))}
        <details className="advanced-filters">
          <summary>
            Filters {activeFilters > 0 && "(" + activeFilters + " applied)"}
          </summary>
          <div className="advanced-fields">
            <label>
              Model
              {select(
                "model",
                [...models].map((m) => [m, m]),
                "All models",
              )}
            </label>
            <label>Key{select("key_id", [...choices], "All keys")}</label>
            <label>
              Source
              {select(
                "source",
                [
                  ["api", "API"],
                  ["playground", "Playground"],
                ],
                "All sources",
              )}
            </label>
            <label>
              Outcome
              {select(
                "outcome",
                outcomes.options.map((o) => [o, label(o)]),
                "All outcomes",
              )}
            </label>
          </div>
        </details>
        <div className="tools report-filter-actions">
          <Button>Apply</Button>
          <Button type="button" variant="ghost" onClick={() => apply(initial)}>
            Reset
          </Button>
        </div>
      </form>
      {problem && <p role="alert">{problem}</p>}
      {dirty && (
        <p role="status">
          Changes pending. Apply to update the results and enable export.
        </p>
      )}
      {(dir.error || inventory.error) && (
        <p role="status">
          Some filter choices are unavailable. Refresh to retry.
        </p>
      )}
      <div className="report-scope">
        <div>
          <strong>Applied · {scope.join(" / ")}</strong>
          {canExport && (
            <small id="export-privacy" className="export-privacy">
              CSV: all matching retained metadata (up to 10,000), one snapshot.
              Downloads remain after logout.
            </small>
          )}
          {ready && !retained && !history && (
            <p className="partial">
              Archived summaries included. Narrow to retained dates for history
              and CSV.
            </p>
          )}
          {ready && w.partial && (
            <p className="partial">
              {w.account_created
                ? "Partial period · account created " +
                  short(w.account_created) +
                  " UTC"
                : "Account creation date unavailable. Coverage may be partial."}
            </p>
          )}
          {ready && (
            <details>
              <summary>Coverage and cutoff</summary>
              <p>
                UTC admissions [{utc(w.start)}, {utc(w.end_exclusive)}).
                Refreshed {short(new Date(current.dataUpdatedAt).toISOString())}{" "}
                UTC. Cutoff {utc(w.as_of)} UTC. Detailed retention starts{" "}
                {utc(w.retention_floor)} UTC. The cutoff lasts 15 minutes. Older
                daily summaries are not individual requests. Later admissions
                are excluded. Outcomes, charges and current key names may
                change.
              </p>
            </details>
          )}
        </div>
      </div>
      {current.error || inconsistent ? (
        <div className="panel no-data" role="alert">
          <p>
            {inconsistent
              ? "Inconsistent page. Refresh to restart."
              : message(current.error)}
          </p>
          <Button onClick={() => apply(f)}>Restart report</Button>
        </div>
      ) : current.isFetching ? (
        <p role="status">Loading report…</p>
      ) : history && list.data ? (
        <History
          data={list.data}
          open={(id, admitted) => open({ id, admitted })}
          index={slice}
          previous={slice > 0 || stack.length > 1 ? newer : undefined}
          next={
            (slice + 1) * 10 < list.data.items.length || list.data.next
              ? older
              : undefined
          }
        />
      ) : summary.data ? (
        <Analytics key={epoch} a={summary.data} f={f} names={names} />
      ) : null}
      {!history && <Capacity key={"limits-" + epoch} />}
      {detail && (
        <Detail
          id={detail.id}
          admitted={detail.admitted}
          close={() => open(undefined)}
        />
      )}
    </div>
  );
}
