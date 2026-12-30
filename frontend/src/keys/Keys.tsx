import { ReportLink } from "../reports/ReportLink";
import { useState, useRef, useLayoutEffect, type ReactNode } from "react";
import { Link } from "react-router-dom";
import {
  BookOpen,
  Plus,
  RefreshCw,
  KeyRound,
  ChevronDown,
  CheckCircle2,
  Circle,
  Copy,
  ShieldCheck,
} from "lucide-react";
import { Button } from "../components/ui/Button";
import { ThemeButton } from "../layouts/Shell";
import { time, Status } from "../features/Website";
import { issue, state, validate } from "./contracts";
import { useKeys, type Action } from "./useKeys";
import { useFlag } from "./preferences";
type Model = ReturnType<typeof useKeys>;
function date(s: string) {
  return new Date(s).toISOString().slice(0, 10) + " · " + time(s);
}
function Usage({ summary: q }: Pick<Model, "summary">) {
  if (q.error)
    return (
      <p role="alert">
        {issue(q.error)} <Button onClick={() => q.refetch()}>Retry</Button>
      </p>
    );
  if (!q.data) return <p role="status">Checking activity…</p>;
  const { start, as_of, partial, totals: t, outcomes } = q.data;
  return (
    <>
      <p>
        API only · Last 7 UTC days
        <br />
        {date(start)} through {date(as_of)}
      </p>
      {partial && <small>Partial period since account creation.</small>}
      <dl>
        {[
          ["Recorded requests", t.requests],
          ["Measured tokens", t.total_tokens ?? "Unknown"],
          ["Measured requests", t.measured_samples],
          ["Charged tokens", t.charged ?? "—"],
          ...outcomes.map((x) => [x.outcome, x.requests]),
        ].map(([name, n]) => (
          <div key={name} className="row">
            <dt>{name}</dt>
            <dd>{n}</dd>
          </div>
        ))}
      </dl>
      <p>
        {!t.requests && "No recorded requests. "}Rejected rows don’t count
        against quota. Unfinished work can include reservations. Missing
        measurements are excluded.
      </p>
    </>
  );
}
function Save({ model: m, stored }: { model: Model; stored: () => void }) {
  const [shown, show] = useState(false),
    [feedback, say] = useState("");
  const value = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const node = value.current!;
    function hide() {
      node.textContent = "";
    }
    node.textContent = shown ? m.secret.current : "•••• •••• •••• ••••";
    window.addEventListener("pagehide", hide);
    return () => {
      hide();
      window.removeEventListener("pagehide", hide);
    };
  }, [shown, m.secret]);
  return (
    <>
      <p>
        Issued · reference <code>{m.reference}</code>. Save this secret now.
        Closing or leaving discards it permanently. If lost, revoke this key and
        create a new one.
      </p>
      <code className="key-value" tabIndex={0} ref={value} />
      <div className="tools">
        <Button variant="outline" onClick={() => show(!shown)}>
          {shown ? "Hide" : "Reveal"}
        </Button>
        <Button
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(m.secret.current);
              say("Copied to clipboard.");
            } catch {
              say("Copy failed. Reveal and select the secret manually.");
            }
          }}
        >
          <Copy />
          Copy secret
        </Button>
      </div>
      <small role="status">{feedback}</small>
      <p>
        You control your OS clipboard. Clear any clipboard history yourself.
      </p>
      {(m.list.error || m.slots.error) && (
        <p role="alert">
          Key issued. Inventory refresh failed. Save the secret before
          refreshing.
        </p>
      )}
      <Button
        onClick={() => {
          stored();
          m.dismiss();
        }}
      >
        I stored it securely
      </Button>
      <Button variant="ghost" onClick={m.dismiss}>
        Close without saving
      </Button>
    </>
  );
}
function Modal({
  action: a,
  model: m,
  stored,
}: {
  action: Action;
  model: Model;
  stored: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    if (m.reference && !m.masked) dialog.current?.querySelector("h2")?.focus();
  }, [m.reference, m.masked]);
  const row = a.kind === "Create" ? null : a.row,
    revoke = a.kind === "Revoke";
  const [label, name] = useState(row?.label ?? ""),
    [days, setDays] = useState(""),
    [error, warn] = useState("");
  useLayoutEffect(() => {
    const node = dialog.current!;
    if (!m.masked) {
      node.showModal();
      if (revoke) node.querySelector("button")?.focus();
    }
    return () => node.close();
  }, [m.masked, revoke]);
  const usage = a.kind === "Usage";
  return (
    <dialog
      className="key-dialog"
      ref={dialog}
      aria-labelledby="operation"
      onCancel={(e) => {
        e.preventDefault();
        m.dismiss();
      }}
    >
      <h2 id="operation" tabIndex={-1}>
        {m.reference
          ? "Save your secret once"
          : usage
            ? "Key usage"
            : a.kind + " key"}
      </h2>
      {row && (
        <p>
          <strong>{row.label}</strong> · <code>{row.key_ref}</code>
          <br />
          Created {date(row.created)}
        </p>
      )}
      {m.reference ? (
        !m.masked && <Save model={m} stored={stored} />
      ) : usage ? (
        <>
          <Usage summary={m.summary} />
          {row && (
            <ReportLink
              analytics
              filters={{ period: "7d", key_id: row.id, source: "api" }}
            >
              Open key analytics
            </ReportLink>
          )}
          <Button onClick={m.dismiss}>Close</Button>
        </>
      ) : (
        <form
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            const message = revoke ? "" : validate(label, days);
            warn(message);
            if (!message) void m.submit(label, days);
          }}
        >
          {revoke ? (
            <p>
              Revocation is permanent. Services using this key will lose access.
              Running work may still complete or incur charges. Usage history
              stays available.
            </p>
          ) : (
            <>
              <div className="field">
                <label htmlFor="label">Key name</label>
                <input
                  id="label"
                  value={label}
                  onChange={(e) => name(e.target.value)}
                  placeholder="e.g. Staging worker"
                  aria-describedby="key-help"
                />
                <small id="key-help">
                  1–48 English letters, numbers, spaces, dots, underscores or
                  hyphens. Never use a secret as a name.
                </small>
              </div>
              {row ? (
                <p>Past activity will show the new name.</p>
              ) : (
                <div className="field">
                  <label htmlFor="days">Lifetime in days (optional)</label>
                  <input
                    id="days"
                    inputMode="numeric"
                    placeholder="No expiry"
                    value={days}
                    onChange={(e) => setDays(e.target.value)}
                  />
                  <small>
                    1–365 days. Leave blank to keep access until revoked. The
                    secret appears only once.
                  </small>
                </div>
              )}
            </>
          )}
          {error && <p role="alert">{error}</p>}
          <div className="tools">
            <Button
              type="button"
              variant="outline"
              disabled={m.busy}
              onClick={m.dismiss}
            >
              Cancel
            </Button>
            <Button
              className={revoke ? "risk" : ""}
              disabled={m.busy || (!row && !m.capacity?.remaining.keys)}
            >
              {m.busy ? "Working…" : a.kind + " key"}
            </Button>
          </div>
        </form>
      )}
    </dialog>
  );
}
function Step({ done, children }: { done: boolean; children: ReactNode }) {
  return (
    <li>
      {done ? (
        <CheckCircle2 aria-label="Complete" />
      ) : (
        <Circle aria-label="Pending" />
      )}
      <span>{children}</span>
    </li>
  );
}
export default function Keys() {
  const [action, open] = useState<Action | null>(null),
    trigger = useRef<HTMLElement | null>(null);
  const [expanded, toggle] = useFlag("expanded"),
    [saved, store] = useFlag("stored"),
    [reviewed] = useFlag("review"),
    [checked, check] = useFlag("verified");
  const m = useKeys(
    action,
    () => {
      open(null);
      requestAnimationFrame(() => {
        const el = trigger.current;
        (el?.isConnected ? el : document.getElementById("key-title"))?.focus();
      });
    },
    expanded,
  );
  const { rows, capacity: q, progress } = m;
  const [filter, setFilter] = useState("All");
  const visibleRows = rows?.filter(
    (k) => filter === "All" || state(k) === filter,
  );
  const full = q?.remaining.keys === 0;
  function launch(a: Action) {
    trigger.current = document.activeElement as HTMLElement;
    open(a);
  }
  const create = (
    <Button disabled={!q || full} onClick={() => launch({ kind: "Create" })}>
      <Plus />
      Create key
    </Button>
  );
  const completed = progress.isError
    ? undefined
    : progress.data?.totals.requests;
  return (
    <div className="credentials">
      <div className="page-head row">
        <h1 id="key-title" tabIndex={-1}>
          API keys
        </h1>
        <div className="desktop">
          <ThemeButton />
        </div>
      </div>
      <p className="intro">
        Personal credentials for server-side clients. All keys and Playground
        share your quota, queue and outstanding work limit.
      </p>
      <div className="key-setup panel">
        <div className="row">
          <Button
            variant="ghost"
            aria-expanded={expanded}
            onClick={() => toggle(!expanded)}
          >
            <ChevronDown />
            First integration
          </Button>
          <Link className="tools" to="/console/docs">
            <BookOpen />
            Integration guide
          </Link>
        </div>
        {expanded && (
          <ol>
            <Step done={!!q?.used.keys}>
              Create a personal key ·{" "}
              {q ? q.used.keys + " active" : "Checking capacity"}
            </Step>
            <Step done={saved}>
              <label>
                <input
                  type="checkbox"
                  checked={saved}
                  onChange={() => store(!saved)}
                />{" "}
                I stored my key securely
              </label>
            </Step>
            <Step done={reviewed}>
              <Link className="text-link" to="/console/docs">
                Review the guide
              </Link>{" "}
              · {reviewed ? "Self-confirmed" : "Confirm in the guide"}
            </Step>
            <Step done={!!completed}>
              Complete an API request ·{" "}
              {completed === undefined
                ? progress.isError
                  ? "Evidence unavailable"
                  : "Checking…"
                : completed + " successful in the last 7 UTC days"}{" "}
              {progress.data?.partial && "(partial)"}
            </Step>
            <Step done={checked}>
              <label>
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => check(!checked)}
                />{" "}
                I verified consumption in{" "}
                <Link className="text-link" to="/console/">
                  Overview
                </Link>{" "}
                or key usage
              </label>
            </Step>
          </ol>
        )}
      </div>
      <div className="row key-head">
        <h2>
          {q
            ? q.used.keys + " / " + q.limits.keys + " active"
            : "Active slots unknown"}
        </h2>
        <div className="tools">
          <Button aria-label="Refresh keys" variant="icon" onClick={m.refresh}>
            <RefreshCw />
          </Button>
          {create}
        </div>
      </div>
      {full && (
        <p role="status" className="warning">
          No slots available. Wait for expiry or identify an unused key before
          revoking it. Check dependent services first.
        </p>
      )}
      {m.notice && (
        <p role="status" className="key-notice">
          {m.notice}
        </p>
      )}
      {[m.list, m.slots].map(
        (v, i) =>
          v.error && (
            <p key={i} role="alert">
              {i ? "Capacity" : "Inventory"} unavailable. {issue(v.error)}{" "}
              <Button variant="ghost" onClick={m.refresh}>
                Retry
              </Button>
            </p>
          ),
      )}
      <div className="key-filter tools">
        <label htmlFor="key-filter">Status</label>
        <select
          id="key-filter"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        >
          {["All", "Active", "Revoked", "Expired"].map((value) => (
            <option key={value}>{value}</option>
          ))}
        </select>
        {filter !== "All" && (
          <small>{visibleRows?.length ?? "—"} matching on this page</small>
        )}
      </div>
      {m.list.isPending ? (
        <p role="status">Loading keys…</p>
      ) : (
        rows &&
        (!rows.length ? (
          <section className="key-empty panel">
            <KeyRound />
            <h2>{m.offset ? "End of inventory" : "No personal keys yet"}</h2>
            {!m.offset && (
              <>
                <p>
                  Create a key for your first integration or try a model without
                  one.
                </p>
                <Button asChild variant="outline">
                  <Link to="/console/playground">Open Playground</Link>
                </Button>
              </>
            )}
          </section>
        ) : (
          <>
            <div className="key-list">
              <div className="key-line headings">
                <span>Name / public reference</span>
                <span>Status</span>
                <span>Expires</span>
                <span>Last admission</span>
                <span>Actions</span>
              </div>
              {visibleRows?.map((k) => (
                <article className="key-line" key={k.id}>
                  <div>
                    <strong>{k.label}</strong>
                    <code>{k.key_ref}</code>
                    <small>Created {date(k.created)}</small>
                  </div>
                  <Status state={state(k)} />
                  <div>
                    <small className="key-caption">Expires</small>
                    {k.expires ? date(k.expires) : "No expiry"}
                  </div>
                  <div>
                    <small className="key-caption">Last admission</small>
                    {k.last_inference_at
                      ? date(k.last_inference_at)
                      : "No record"}
                  </div>
                  <div className="tools">
                    {(["Usage", "Rename", "Revoke"] as const).map((kind) =>
                      kind === "Revoke" && state(k) !== "Active" ? null : (
                        <Button
                          key={kind}
                          variant="ghost"
                          onClick={() => launch({ kind, row: k })}
                        >
                          {kind}
                        </Button>
                      ),
                    )}
                  </div>
                </article>
              ))}
              {visibleRows?.length === 0 && (
                <p className="key-filter-empty">
                  No matching keys on this page. Change status or navigate
                  inventory.
                </p>
              )}
            </div>
            <p className="key-note">
              References identify keys and contain no secret. A missing
              admission time can mean older activity was not recorded.
            </p>
          </>
        ))
      )}
      <div className="tools">
        {m.offset > 0 && (
          <Button variant="outline" onClick={() => m.page(m.offset - 50)}>
            Newer
          </Button>
        )}
        {rows?.length === 50 && m.offset < 100000 && (
          <Button variant="outline" onClick={() => m.page(m.offset + 50)}>
            Older
          </Button>
        )}
      </div>
      <div className="rotation">
        <ShieldCheck />
        <p>
          <strong>Rotate a key</strong>
          <br />
          Create a replacement, update the consuming service securely, verify a
          successful request, then revoke the old key. Lost secrets cannot be
          recovered.
        </p>
      </div>
      {action && <Modal action={action} model={m} stored={() => store(true)} />}
    </div>
  );
}
