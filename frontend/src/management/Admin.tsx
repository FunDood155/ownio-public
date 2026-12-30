import { useEffect, useRef, useState, type ReactNode } from "react";
import { z } from "zod";
import { useParams, Link, useSearchParams } from "react-router-dom";
import * as Dialog from "@radix-ui/react-dialog";
import { useSession } from "../app/session";
import { ok } from "../api/client";
import { Button } from "../components/ui/Button";
import { Field, PasswordPair, passwordError } from "../components/Forms";
import {
  adminPages,
  adminVisible,
  administrator,
  can,
  owner,
  permissions,
  accounts,
  applications,
  quotaUsage,
  enrollments,
  inventory,
  configurations,
  rows,
  accepted,
  display,
  type Permission,
  type Row,
  type LiveServer,
} from "./contracts";
import {
  useAction,
  useManaged,
  QueryState,
  FleetActivity,
  Confirm,
  Pager,
  Denied,
  LiveGate,
  LiveStatus,
} from "./ui";
import { useLive } from "./live";
import { ConfigurationForm, Restrictions } from "./Contributor";
import {
  Exact,
  Fact,
  human,
  ManagedState,
  parameterCount,
  shortRef,
  utcStamp,
} from "./presentation";
import {
  AdminTable,
  Ref,
  Details,
  PanelHead,
  SummaryFact,
  NumberValue,
  TimeValue,
  auditLabel,
  rowFields,
} from "./adminPresentation";

type Account = z.infer<typeof accounts>[number];
type Application = z.infer<typeof applications>[number];
type Config = z.infer<typeof configurations>[number];
type Enrollment = z.infer<typeof enrollments>[number];
const validId = (id: string) => z.uuid().safeParse(id).success;
const pageTitle = (path: string) =>
  path === "quotas"
    ? "Quota exceptions"
    : path === "infrastructure"
      ? "Shared infrastructure"
      : (adminPages.find((p) => p.path === path)?.label ?? "Administration");
const queryReady = (q: {
  isFetching: boolean;
  isError: boolean;
  isPending: boolean;
}) => !q.isFetching && !q.isError && !q.isPending;
function Records({
  query,
  children,
}: {
  query: {
    isFetching: boolean;
    isPending: boolean;
    isError: boolean;
    error: unknown;
  };
  children: ReactNode;
}) {
  return (
    <QueryState query={query}>
      {query.isFetching ? (
        <p role="status">Checking authorized records…</p>
      ) : (
        children
      )}
    </QueryState>
  );
}
export function Administration() {
  const { user } = useSession(),
    { page } = useParams();
  const visible = adminPages.filter((p) => adminVisible(user, p));
  if (!administrator(user) || !visible.length) return <Denied />;
  if (page && !visible.some((p) => p.path === page)) return <Denied />;
  return (
    <section className="management admin-console" key={page ?? "dashboard"}>
      <header className="admin-heading">
        <h1>{page ? pageTitle(page) : "Administration"}</h1>
        <LiveStatus compact />
      </header>
      <LiveGate>
        {!page ? (
          <Dashboard />
        ) : page === "users" ? (
          <Users />
        ) : page === "contributors" ? (
          <Applications />
        ) : page === "administrators" ? (
          <Administrators />
        ) : page === "enrollments" ? (
          <Enrollments />
        ) : page === "catalog" ? (
          <Catalog />
        ) : page === "quotas" ? (
          <Quotas />
        ) : page === "platform" ? (
          <Platform />
        ) : page === "audit" ? (
          <Audit />
        ) : (
          <LivePage page={page} />
        )}
      </LiveGate>
    </section>
  );
}
function Dashboard() {
  const { user } = useSession(),
    { data } = useLive();
  const viewAccounts = can(user, "accounts.view"),
    viewApps = can(user, "contributors.view"),
    viewFleet = can(user, "servers.view_shared");
  const aq = useManaged("accounts", accounts, { offset: 0 }, viewAccounts);
  const cq = useManaged("applications", applications, { offset: 0 }, viewApps);
  const fleet = viewFleet
    ? data?.fleet.filter((s) => s.sharing_mode === "shared")
    : undefined;
  const audits = can(user, "audit.view") ? data?.audit : null;
  const requests = can(user, "requests.view_global")
    ? data?.global_requests
    : null;
  const recent = can(user, "analytics.view")
    ? data?.analytics?.filter((r) => r.projection === "shared")
    : undefined;
  const pending = aq.data?.filter((u) => u.status === "pending") ?? [];
  const apps = cq.data?.filter((u) => u.status === "pending") ?? [];
  const attention = (fleet ?? []).filter(
    (s) =>
      s.connected === false ||
      s.approval_state === "pending" ||
      (s.provisioning_state && s.provisioning_state !== "ready"),
  );
  const authPages = adminPages.filter((p) => adminVisible(user, p));
  const summaryCount =
    viewAccounts || viewApps || viewFleet || can(user, "analytics.view");
  return (
    <>
      {summaryCount && (
        <div className="admin-summary-strip">
          {viewAccounts && (
            <SummaryFact
              label="Accounts · current page"
              note="First page, not total users"
            >
              <Records query={aq}>{aq.data?.length ?? 0}</Records>
            </SummaryFact>
          )}
          {viewAccounts && (
            <SummaryFact
              label="Pending registrations"
              note="On first authorized account page"
            >
              <Records query={aq}>{pending.length}</Records>
            </SummaryFact>
          )}
          {viewApps && (
            <SummaryFact
              label="Pending contributor applications"
              note="On first authorized application page"
            >
              <Records query={cq}>{apps.length}</Records>
            </SummaryFact>
          )}
          {viewFleet && (
            <SummaryFact
              label="Shared fleet"
              note={
                fleet
                  ? `${fleet.filter((s) => s.connected === true).length} online · ${fleet.filter((s) => s.connected === false).length} offline · ${fleet.filter((s) => s.connected === undefined).length} not monitored`
                  : "Snapshot unavailable"
              }
            >
              {fleet?.length ?? "Unavailable"}
            </SummaryFact>
          )}
          {!viewAccounts && !viewApps && can(user, "analytics.view") && (
            <SummaryFact
              label="Shared activity"
              note="Current authorized 7-day snapshot rows"
            >
              {recent ? recent.length + " rows" : "Unavailable"}
            </SummaryFact>
          )}
        </div>
      )}
      <div className="admin-dashboard-grid">
        {(viewAccounts || viewApps) && (
          <article className="panel">
            <PanelHead
              title="Review queue"
              link={
                viewAccounts
                  ? ["/admin/users", "Users"]
                  : ["/admin/contributors", "Contributors"]
              }
            />
            {viewAccounts && (
              <Records query={aq}>
                <h3>Pending registrations · current page</h3>
                {pending.length ? (
                  <ul className="admin-preview">
                    {pending.slice(0, 4).map((r) => (
                      <li key={r.id}>
                        <span>{r.username}</span>
                        <ManagedState value={r.status} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>No pending registrations on this page.</p>
                )}
              </Records>
            )}
            {viewApps && (
              <Records query={cq}>
                <h3>
                  Contributor applications{" "}
                  <Link to="/admin/contributors">Review</Link>
                </h3>
                {apps.length ? (
                  <ul className="admin-preview">
                    {apps.slice(0, 4).map((r) => (
                      <li key={r.account}>
                        <span>{r.username}</span>
                        <ManagedState value={r.status} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>No pending applications on this page.</p>
                )}
              </Records>
            )}
          </article>
        )}
        {viewFleet && (
          <article className="panel">
            <PanelHead
              title="Infrastructure attention"
              link={["/admin/infrastructure", "Shared fleet"]}
            />
            {fleet ? (
              attention.length ? (
                <ul className="admin-preview">
                  {attention.slice(0, 5).map((s) => (
                    <li key={s.id}>
                      <span>{s.label}</span>
                      <ManagedState
                        value={
                          s.connected === false
                            ? "Offline"
                            : (s.provisioning_state ?? s.approval_state)
                        }
                      />
                    </li>
                  ))}
                </ul>
              ) : (
                <p>
                  No offline or pending/provisioning machines reported in this
                  authorized Shared snapshot.
                </p>
              )
            ) : (
              <p>Fleet unavailable.</p>
            )}
          </article>
        )}
        {can(user, "requests.view_global") && (
          <article className="panel">
            <PanelHead
              title="Recent shared request metadata"
              link={["/admin/requests", "Requests"]}
            />
            {requests == null ? (
              <p>Projection unavailable.</p>
            ) : requests.length ? (
              <ul className="admin-preview">
                {requests.slice(0, 5).map((r) => (
                  <li key={String(r.id)}>
                    <span>
                      {display(r.model)}
                      <small>{utcStamp(r.admitted)}</small>
                    </span>
                    <ManagedState value={r.outcome} />
                  </li>
                ))}
              </ul>
            ) : (
              <p>No retained requests in this snapshot.</p>
            )}
          </article>
        )}
        {can(user, "audit.view") && (
          <article className="panel">
            <PanelHead
              title="Recent authorized audit"
              link={["/admin/audit", "Audit"]}
            />
            {audits == null ? (
              <p>Projection unavailable.</p>
            ) : audits.length ? (
              <ul className="admin-preview">
                {audits.slice(0, 5).map((r) => (
                  <li key={String(r.id)}>
                    <span>
                      {auditLabel(r.action)}
                      <small>{utcStamp(r.at)}</small>
                    </span>
                    <ManagedState value={r.result} />
                  </li>
                ))}
              </ul>
            ) : (
              <p>No retained audit entries in this snapshot.</p>
            )}
          </article>
        )}
        {owner(user) && data && (
          <article className="panel">
            <PanelHead
              title="Platform health"
              link={["/admin/platform", "Platform controls"]}
            />
            <div className="admin-facts">
              <Fact label="Operating mode">
                <ManagedState value={data.maintenance.operating_mode} />
              </Fact>
              <Fact label="Registration">
                <ManagedState
                  value={data.maintenance.registration ? "Open" : "Closed"}
                />
              </Fact>
              <Fact label="Scheduling">
                <ManagedState
                  value={data.maintenance.paused ? "Paused" : "Enabled"}
                />
              </Fact>
            </div>
            <p>Maintenance state is separate from emergency restrictions.</p>
          </article>
        )}
      </div>
      <article className="panel admin-authorized">
        <PanelHead title="Authorized management" />
        <p>
          Use these sections for scoped review and explicit actions. Lists and
          counts are available only with the corresponding view permission.
        </p>
        <div className="admin-link-list">
          {authPages
            .filter(
              (p) =>
                ![
                  "users",
                  "contributors",
                  "infrastructure",
                  "audit",
                  "requests",
                  "platform",
                ].includes(p.path) ||
                (p.path === "users" && !viewAccounts) ||
                (p.path === "contributors" && !viewApps) ||
                (p.path === "infrastructure" && !viewFleet),
            )
            .filter((p) => p.path !== "quotas" || (!viewAccounts && !viewApps))
            .map((p) => (
              <Link key={p.path} to={"/admin/" + p.path}>
                {pageTitle(p.path)}
              </Link>
            ))}
        </div>
        {!summaryCount &&
          !can(user, "audit.view") &&
          !can(user, "requests.view_global") && (
            <p>
              Your grants may permit known-ID actions without listing access.
            </p>
          )}
      </article>
    </>
  );
}
function accountEligible(
  u: Account,
  actor: ReturnType<typeof useSession>["user"],
) {
  return (
    u.id !== actor.id &&
    u.role !== "owner" &&
    (owner(actor) || !u.is_admin) &&
    u.status !== "deleting"
  );
}
function AccountName({ u }: { u: Account }) {
  return (
    <div className="admin-name">
      <strong>{u.display_name || u.username}</strong>
      <small>{u.username}</small>
    </div>
  );
}
function AccountCapabilities({ u }: { u: Account }) {
  return (
    <div className="admin-capabilities">
      {u.role === "owner" ? <span>Owner</span> : <span>{human(u.role)}</span>}
      {u.is_admin && <span>Admin</span>}
      {u.is_contributor && <span>Contributor</span>}
    </div>
  );
}
function AccountActions({
  u,
  disabled,
  reset,
  action,
}: {
  u: Account;
  disabled: boolean;
  reset: () => void;
  action: ReturnType<typeof useAction>;
}) {
  const { user } = useSession();
  if (!accountEligible(u, user)) return <small>Protected account</small>;
  const target = `${u.username} (${u.id})`;
  return (
    <div className="admin-actions">
      {u.status === "pending" &&
        can(user, "accounts.review") &&
        ["active", "rejected"].map((status) => (
          <Confirm
            key={status}
            label={status === "active" ? "Approve" : "Reject"}
            description={`${status === "active" ? "Approve" : "Reject"} registration for ${target}.`}
            target={JSON.stringify([u.id, u.status, status])}
            disabled={disabled || action.locked}
            action={() => void action.call("review", ok, { id: u.id, status })}
          />
        ))}
      {["active", "suspended"].includes(u.status) &&
        can(user, "accounts.suspend") && (
          <Confirm
            label={u.status === "active" ? "Suspend" : "Restore"}
            description={`Change access for ${target}. Suspension revokes sessions and keys and fences hardware.`}
            target={JSON.stringify([u.id, u.status])}
            disabled={disabled || action.locked}
            action={() =>
              void action.call("review", ok, {
                id: u.id,
                status: u.status === "active" ? "suspended" : "active",
              })
            }
          />
        )}
      {can(user, "accounts.reset") && (
        <Button
          type="button"
          variant="outline"
          disabled={disabled || action.locked}
          onClick={reset}
        >
          Reset credentials
        </Button>
      )}
      {(can(user, "quotas.view") || can(user, "quotas.modify")) && (
        <Link to={"/admin/quotas?account=" + encodeURIComponent(u.id)}>
          Quota exceptions
        </Link>
      )}
    </div>
  );
}
function ResetDialog({
  id,
  label,
  close,
  notify,
}: {
  id: string;
  label: string;
  close: () => void;
  notify: (value: string) => void;
}) {
  const a = useAction();
  const form = useRef<HTMLFormElement>(null);
  const [error, setError] = useState(""),
    [review, setReview] = useState(false),
    [done, setDone] = useState(false);
  function wipe() {
    form.current?.reset();
    setReview(false);
    setError("");
  }
  function verify() {
    const d = new FormData(form.current!);
    return [String(d.get("password")), String(d.get("confirmation"))] as const;
  }
  return (
    <Dialog.Root
      open
      onOpenChange={(v) => {
        if (!v && !a.busy) {
          wipe();
          close();
        }
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content
          className="sheet management-dialog admin-reset-dialog"
          onEscapeKeyDown={(e) => {
            if (a.busy) e.preventDefault();
          }}
          onPointerDownOutside={(e) => e.preventDefault()}
        >
          <Dialog.Title>Reset credentials</Dialog.Title>
          <Dialog.Description>
            Target: {label} ({id}). Existing sessions and API keys will be
            revoked by the server. Owner recovery is offline only.
          </Dialog.Description>
          <form
            ref={form}
            hidden={review || done}
            onSubmit={(e) => {
              e.preventDefault();
              const pair = verify(),
                err = passwordError(...pair);
              setError(err);
              if (!err) setReview(true);
            }}
          >
            <PasswordPair />
            {error && <p role="alert">{error}</p>}
            <Button disabled={a.locked}>Review reset</Button>
          </form>
          {review && !done && (
            <>
              <p role="status">
                Confirm the exact credential reset. The supplied password is not
                displayed.
              </p>
              <div className="tools">
                <Button
                  variant="outline"
                  disabled={a.locked}
                  onClick={() => {
                    wipe();
                  }}
                >
                  Back and clear
                </Button>
                <Button
                  disabled={a.locked}
                  onClick={() => {
                    const pair = verify(),
                      err = passwordError(...pair);
                    if (err) {
                      setError(err);
                      setReview(false);
                      return;
                    }
                    wipe();
                    setDone(true);
                    notify(
                      "Credential reset submitted; verify the result before retrying.",
                    );
                    void a.call(
                      "reset",
                      ok,
                      { id, password: pair[0], confirmation: pair[1] },
                      () =>
                        notify(
                          "Credential reset accepted. Existing sessions and keys are revoked by the server.",
                        ),
                      "Credential reset accepted. Existing sessions and keys are revoked by the server.",
                    );
                  }}
                >
                  Confirm reset
                </Button>
              </div>
            </>
          )}
          {a.status}
          {done && (
            <p>
              The supplied password has been cleared. Verify the result before
              any retry.
            </p>
          )}
          <Button
            variant="outline"
            disabled={a.busy}
            onClick={() => {
              wipe();
              close();
            }}
          >
            Close
          </Button>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
function Users() {
  const { user } = useSession(),
    a = useAction(),
    [offset, setOffset] = useState(0),
    [filter, setFilter] = useState(""),
    [target, setTarget] = useState(""),
    [resetNotice, setResetNotice] = useState("");
  const view = can(user, "accounts.view"),
    q = useManaged("accounts", accounts, { offset }, view);
  const selected = queryReady(q)
    ? q.data?.find((u) => u.id === target && accountEligible(u, user))
    : undefined;
  useEffect(() => {
    if (target && !selected) setTarget("");
  }, [target, selected]);
  return (
    <>
      {view ? (
        <article className="panel">
          <PanelHead title="Accounts">
            {(can(user, "quotas.view") || can(user, "quotas.modify")) && (
              <Link to="/admin/quotas">Quota exceptions</Link>
            )}
          </PanelHead>
          <label className="admin-filter">
            Filter current page
            <input
              type="search"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="Name, username or status"
            />
          </label>
          <Records query={q}>
            <AdminTable
              rows={(q.data ?? []).filter((u) =>
                `${u.username} ${u.display_name} ${u.status} ${u.role}`
                  .toLowerCase()
                  .includes(filter.toLowerCase()),
              )}
              rowKey={(u) => u.id}
              columns={[
                { label: "Account", render: (u) => <AccountName u={u} /> },
                {
                  label: "Capabilities",
                  render: (u) => <AccountCapabilities u={u} />,
                },
                {
                  label: "Status",
                  render: (u) => <ManagedState value={u.status} />,
                },
                { label: "Reference", render: (u) => <Ref value={u.id} /> },
                {
                  label: "Details & actions",
                  render: (u) => (
                    <Details
                      fields={[
                        ["Account ID", u.id, true],
                        ["Username", u.username],
                        ["Display name", u.display_name],
                        ["Role", u.role],
                        ["Status", u.status],
                        ["Admin capability", u.is_admin],
                        ["Contributor capability", u.is_contributor],
                        ["Grants", u.permissions.join(", ") || "None"],
                      ]}
                    >
                      <AccountActions
                        u={u}
                        action={a}
                        disabled={!queryReady(q)}
                        reset={() => {
                          setResetNotice("");
                          setTarget(u.id);
                        }}
                      />
                    </Details>
                  ),
                },
              ]}
            />
          </Records>
          <Pager
            offset={offset}
            set={(n) => {
              setTarget("");
              setOffset(n);
            }}
            length={queryReady(q) ? (q.data?.length ?? 0) : 0}
          />
        </article>
      ) : (
        <TargetReview />
      )}
      {selected && can(user, "accounts.reset") && (
        <ResetDialog
          key={selected.id}
          id={selected.id}
          label={selected.username}
          close={() => setTarget("")}
          notify={setResetNotice}
        />
      )}
      {resetNotice && <p role="status">{resetNotice}</p>}
      {a.status}
    </>
  );
}
function TargetReview() {
  const { user } = useSession(),
    a = useAction(),
    [id, set] = useState(""),
    [reset, setReset] = useState(false),
    [resetNotice, setResetNotice] = useState("");
  const ready = validId(id) && id !== user.id;
  return (
    <article className="panel admin-form-panel">
      <PanelHead title="Known account ID" />
      <p>
        Account listing is not granted. Use an independently authorized exact
        ID; the server verifies the current target and required permission.
      </p>
      <Field
        label="Account ID"
        name="review-id"
        value={id}
        disabled={a.locked || reset}
        onChange={(e) => set(e.target.value)}
      />
      <div className="admin-actions">
        {(can(user, "accounts.review") || can(user, "accounts.suspend")) && (
          <Confirm
            label="Approve or restore"
            description={`Approve or restore ${id}. The server checks the exact current status and necessary permission.`}
            target={id}
            disabled={!ready || a.locked}
            action={() => void a.call("review", ok, { id, status: "active" })}
          />
        )}
        {can(user, "accounts.review") && (
          <Confirm
            label="Reject"
            description={`Reject pending registration ${id}.`}
            target={id}
            disabled={!ready || a.locked}
            action={() => void a.call("review", ok, { id, status: "rejected" })}
          />
        )}
        {can(user, "accounts.suspend") && (
          <Confirm
            label="Suspend"
            description={`Suspend eligible account ${id}, revoke access and fence hardware.`}
            target={id}
            disabled={!ready || a.locked}
            action={() =>
              void a.call("review", ok, { id, status: "suspended" })
            }
          />
        )}
        {can(user, "accounts.reset") && (
          <Button
            variant="outline"
            disabled={!ready || a.locked}
            onClick={() => {
              setResetNotice("");
              setReset(true);
            }}
          >
            Reset credentials
          </Button>
        )}
      </div>
      {reset && ready && can(user, "accounts.reset") && (
        <ResetDialog
          key={id}
          id={id}
          label="Known account"
          close={() => setReset(false)}
          notify={setResetNotice}
        />
      )}
      {resetNotice && <p role="status">{resetNotice}</p>}
      {a.status}
    </article>
  );
}
function Applications() {
  const { user } = useSession(),
    a = useAction(),
    [offset, setOffset] = useState(0),
    [id, setId] = useState("");
  const view = can(user, "contributors.view"),
    q = useManaged("applications", applications, { offset }, view);
  function actions(target: string, state?: Application["status"]) {
    return (
      <div className="admin-actions">
        {(["approve", "reject", "revoke"] as const)
          .filter(
            (d) =>
              can(
                user,
                d === "revoke" ? "contributors.revoke" : "contributors.review",
              ) &&
              (!view ||
                (d === "revoke" ? state === "approved" : state === "pending")),
          )
          .map((decision) => (
            <Confirm
              key={decision}
              label={
                decision === "approve"
                  ? "Approve"
                  : decision === "reject"
                    ? "Reject"
                    : "Revoke"
              }
              description={`${human(decision)} contributor capability for exact account ${target}. Revocation fences machines; account and Admin access remain independent. The server checks actual account eligibility.`}
              target={JSON.stringify([target, state, decision])}
              disabled={
                !validId(target) ||
                target === user.id ||
                a.locked ||
                (view && !queryReady(q))
              }
              action={() =>
                void a.call("contribution", ok, {
                  id: target,
                  approve: decision === "approve",
                  decision,
                })
              }
            />
          ))}
      </div>
    );
  }
  return (
    <>
      {view ? (
        <article className="panel">
          <PanelHead title="Contributor applications" />
          <p>
            Application state is not account status. The server independently
            verifies capability and current account eligibility.
          </p>
          <Records query={q}>
            <AdminTable
              rows={q.data ?? []}
              rowKey={(r) => r.account}
              empty="No contributor applications on this page."
              columns={[
                {
                  label: "Username",
                  render: (r) => <strong>{r.username}</strong>,
                },
                {
                  label: "Application",
                  render: (r) => <ManagedState value={r.status} />,
                },
                {
                  label: "Updated · UTC",
                  render: (r) => <TimeValue value={r.updated} />,
                },
                { label: "Account", render: (r) => <Ref value={r.account} /> },
                {
                  label: "Details & actions",
                  render: (r) => (
                    <Details
                      fields={[
                        ["Account ID", r.account, true],
                        ["Application", r.status],
                        ["Exact updated", r.updated],
                      ]}
                    >
                      {actions(r.account, r.status)}
                    </Details>
                  ),
                },
              ]}
            />
          </Records>
          <Pager
            offset={offset}
            set={setOffset}
            length={queryReady(q) ? (q.data?.length ?? 0) : 0}
          />
        </article>
      ) : (
        <article className="panel admin-form-panel">
          <PanelHead title="Known contributor account" />
          <p>
            Application listing is not granted. Supply a separately authorized
            exact account ID.
          </p>
          <Field
            label="Target account ID"
            name="contributor-id"
            value={id}
            onChange={(e) => setId(e.target.value)}
          />
          {actions(id)}
        </article>
      )}
      {a.status}
    </>
  );
}

function Administrators() {
  const { user } = useSession(),
    a = useAction(),
    [offset, setOffset] = useState(0),
    [filter, setFilter] = useState(""),
    [id, setId] = useState(""),
    [enabled, setEnabled] = useState(false),
    [grants, setGrants] = useState<Permission[]>([]),
    [original, setOriginal] = useState("");
  const q = useManaged("accounts", accounts, { offset });
  const eligible = (q.data ?? []).filter(
    (u) => u.id !== user.id && u.role !== "owner" && u.status === "active",
  );
  const signature = (u: Account) =>
    JSON.stringify([
      u.id,
      u.status,
      u.role,
      u.is_admin,
      [...u.permissions].sort(),
    ]);
  const selected = eligible.find((u) => u.id === id);
  const verified =
    !!selected && queryReady(q) && signature(selected) === original;
  const actual = enabled ? [...grants].sort() : [];
  const changed =
    verified &&
    (enabled !== selected.is_admin ||
      JSON.stringify(actual) !==
        JSON.stringify([...selected.permissions].sort()));
  function choose(target: string) {
    const u = eligible.find((r) => r.id === target);
    setId(u?.id ?? "");
    setOriginal(u ? signature(u) : "");
    setEnabled(u?.is_admin ?? false);
    setGrants(
      (u?.permissions ?? []).filter((p): p is Permission =>
        Object.hasOwn(permissions, p),
      ),
    );
  }
  const matches = eligible.filter((u) =>
    `${u.username} ${u.display_name}`
      .toLowerCase()
      .includes(filter.toLowerCase()),
  );
  const editors = Object.entries(permissions) as [Permission, string][];
  const groups = [
    ["Accounts", "accounts."],
    ["Contributors", "contributors."],
    ["Infrastructure", "servers."],
    ["Quotas", "quotas."],
    ["Reporting", "analytics.", "requests.", "audit."],
  ];
  return (
    <>
      <article className="panel">
        <PanelHead title="Delegated administrators · current page" />
        <Records query={q}>
          <AdminTable
            rows={eligible.filter((u) => u.is_admin)}
            rowKey={(u) => u.id}
            empty="No delegated Admin accounts on this page."
            columns={[
              { label: "Account", render: (u) => <AccountName u={u} /> },
              {
                label: "Capabilities",
                render: (u) => <AccountCapabilities u={u} />,
              },
              { label: "Grants", render: (u) => u.permissions.length },
              { label: "Reference", render: (u) => <Ref value={u.id} /> },
              {
                label: "Manage",
                render: (u) => (
                  <Button
                    variant="outline"
                    disabled={a.locked}
                    onClick={() => choose(u.id)}
                  >
                    Edit permissions
                  </Button>
                ),
              },
            ]}
          />
        </Records>
        <Pager
          offset={offset}
          set={(n) => {
            choose("");
            setOffset(n);
          }}
          length={queryReady(q) ? (q.data?.length ?? 0) : 0}
        />
      </article>
      <article className="panel">
        <PanelHead title="Select eligible account" />
        <p>
          Changing Admin capability or grants revokes that account's sessions
          and API credentials. Contributor capability is independent.
        </p>
        <Records query={q}>
          <div className="admin-form-grid">
            <label>
              Search current page
              <input
                type="search"
                value={filter}
                disabled={a.locked}
                onChange={(e) => setFilter(e.target.value)}
              />
            </label>
            <label>
              Eligible account
              <select
                aria-label="Eligible account"
                value={selected?.id ?? ""}
                disabled={a.locked}
                onChange={(e) => choose(e.target.value)}
              >
                <option value="">Select account</option>
                {[
                  ...matches,
                  ...(selected && !matches.includes(selected)
                    ? [selected]
                    : []),
                ].map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.username} · {shortRef(u.id)}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </Records>
        {id && !verified && (
          <p role="status">
            Selected account is not currently verified or changed. Select it
            again before editing.
          </p>
        )}
        {verified && (
          <div className="admin-permission-editor">
            <div className="admin-panel-head">
              <h3>{selected.username}</h3>
              <Ref value={id} />
            </div>
            <Exact label="Account ID" value={id} />
            <AccountCapabilities u={selected} />
            <label className="permission-check">
              <input
                type="checkbox"
                checked={enabled}
                disabled={a.locked}
                onChange={(e) => setEnabled(e.target.checked)}
              />
              Admin capability
            </label>
            <div className="admin-permission-grid">
              {groups.map(([name, ...prefix]) => (
                <fieldset key={name}>
                  <legend>{name}</legend>
                  {editors
                    .filter(([p]) => prefix.some((x) => p.startsWith(x)))
                    .map(([p, label]) => (
                      <label className="permission-check" key={p}>
                        <input
                          type="checkbox"
                          disabled={!enabled || a.locked}
                          checked={enabled && grants.includes(p)}
                          onChange={(e) =>
                            setGrants((old) =>
                              e.target.checked
                                ? [...old, p]
                                : old.filter((v) => v !== p),
                            )
                          }
                        />
                        <span>
                          {label}
                          <small>{p}</small>
                        </span>
                      </label>
                    ))}
                </fieldset>
              ))}
            </div>
            <div className="admin-facts">
              <Fact label="New grant set">{actual.join(", ") || "None"}</Fact>
              <Fact label="Additions">
                {actual
                  .filter((p) => !selected.permissions.includes(p))
                  .join(", ") || "None"}
              </Fact>
              <Fact label="Removals">
                {selected.permissions
                  .filter((p) => !actual.includes(p as Permission))
                  .join(", ") || "None"}
              </Fact>
            </div>
            <Confirm
              label="Save Admin permissions"
              description={`Apply Admin ${enabled ? "enabled" : "disabled"} to ${selected.username} (${id}). Exact grants: ${actual.join(", ") || "None"}. Sessions and API keys will be invalidated; Contributor capability is unchanged.`}
              target={JSON.stringify([id, enabled, actual, original])}
              disabled={!changed || a.locked}
              action={() =>
                void a.call(
                  "admin",
                  ok,
                  { id, enabled, permissions: actual },
                  () => choose(""),
                )
              }
            />
          </div>
        )}
        {a.status}
      </article>
    </>
  );
}
function Enrollments() {
  const q = useManaged("enrollment-status", enrollments),
    a = useAction();
  const table = (items: Enrollment[], empty: string) => (
    <AdminTable
      rows={items}
      rowKey={(e) => e.id}
      empty={empty}
      columns={[
        {
          label: "Machine",
          render: (e) => (
            <div className="admin-name">
              <strong>{e.label}</strong>
              <small>
                Enrollment <Ref value={e.id} />
              </small>
            </div>
          ),
        },
        { label: "State", render: (e) => <ManagedState value={e.state} /> },
        { label: "Requester", render: (e) => <Ref value={e.account} /> },
        {
          label: "Expires · UTC",
          render: (e) => <TimeValue value={e.expires_at} />,
        },
        {
          label: "Details & review",
          render: (e) => (
            <Details
              fields={[
                ["Enrollment ID", e.id, true],
                ["Requester account ID", e.account, true],
                ["Server ID", e.server_id, true],
                ["Issued", e.issued_at],
                ["Exact expiry", e.expires_at],
                ["Consumed", e.consumed_at],
                ["Reviewed", e.reviewed_at],
                ["Hardware", e.hardware],
                ["Intended models", e.intended_models],
              ]}
            >
              {e.state === "registered" && (
                <div className="admin-actions">
                  {[true, false].map((approve) => (
                    <Confirm
                      key={String(approve)}
                      label={approve ? "Approve machine" : "Reject machine"}
                      description={`${approve ? "Approve" : "Reject"} this individual enrollment for ${e.label} (${e.id}), not the entire account.`}
                      target={JSON.stringify([e.id, e.state, approve])}
                      disabled={a.locked || !queryReady(q)}
                      action={() =>
                        void a.call("enroll-review", ok, { id: e.id, approve })
                      }
                    />
                  ))}
                </div>
              )}
            </Details>
          ),
        },
      ]}
    />
  );
  return (
    <Records query={q}>
      <article className="panel">
        <PanelHead title="Pending hardware review" />
        {table(
          (q.data ?? []).filter((e) => e.state === "registered"),
          "No registered machines awaiting review.",
        )}
      </article>
      <article className="panel">
        <PanelHead title="Other enrollment records" />
        {table(
          (q.data ?? []).filter((e) => e.state !== "registered"),
          "No other enrollment records.",
        )}
      </article>
      {a.status}
    </Records>
  );
}
function ConfigDetail({ c }: { c: Config }) {
  return (
    <Details
      label="Configuration details"
      fields={[
        ["Configuration ID", c.id, true],
        ["Model ID", c.model_id],
        ["Runtime tag", c.runtime_tag],
        ["Artifact digest", c.artifact_digest, true],
        ["Model version", c.model_version],
        ["Quantization", c.quantization],
        ["Exact parameters", c.parameter_count],
        ["Thinking", c.supports_thinking],
        ["Capabilities", c.capabilities.join(", ")],
        ["Context", c.context_limit],
        ["Output", c.output_limit],
        ["License", c.license_identifier],
        ["License reference", c.license_reference],
        ["Publication eligible", c.publication_eligible],
        ["Approval state", c.approval_state],
      ]}
    />
  );
}
function matchesSubmission(c: Config, r: Row) {
  const p = r.configuration;
  if (!p || typeof p !== "object" || Array.isArray(p)) return false;
  const v = p as Row;
  const keys = [
    "artifact_digest",
    "runtime_tag",
    "model_version",
    "quantization",
    "context_limit",
    "output_limit",
    "supports_thinking",
    "parameter_count",
    "license_identifier",
    "license_reference",
  ] as const;
  return (
    keys.every((k) => Object.hasOwn(v, k) && v[k] === c[k]) &&
    Array.isArray(v.capabilities) &&
    c.capabilities.every((cap) => (v.capabilities as unknown[]).includes(cap))
  );
}
function Catalog() {
  const q = useManaged("configurations", configurations),
    reviews = useManaged("model-reviews", rows),
    a = useAction(),
    [filter, setFilter] = useState(""),
    [selections, set] = useState<Record<string, string>>({});
  const global = q.data?.filter((c) => c.private_owner === null) ?? [],
    matching = global.filter((c) =>
      `${c.model_id} ${c.runtime_tag} ${c.approval_state}`
        .toLowerCase()
        .includes(filter.toLowerCase()),
    );
  const approved = global.filter((c) => c.approval_state === "approved");
  return (
    <>
      <ConfigurationForm personal={false} />
      <div className="admin-panel-head">
        <h2>Global configurations</h2>
        <label className="admin-filter">
          Search configurations
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </label>
      </div>
      <Records query={q}>
        {!matching.length ? (
          <p className="admin-empty">No matching global configurations.</p>
        ) : (
          <div className="admin-config-grid">
            {matching.map((c) => (
              <article className="panel admin-config-card" key={c.id}>
                <div className="configuration-heading">
                  <h3>{c.model_id}</h3>
                  <ManagedState value={c.approval_state} />
                </div>
                <small>{shortRef(c.id)}</small>
                <div className="admin-facts">
                  <Fact label="Capabilities">
                    {c.capabilities.join(", ") || "None reported"}
                  </Fact>
                  <Fact label="Quantization">{display(c.quantization)}</Fact>
                  <Fact label="Parameters">
                    {parameterCount(c.parameter_count)}
                  </Fact>
                  <Fact label="License">{display(c.license_identifier)}</Fact>
                  <Fact label="Context / output">
                    {display(c.context_limit)} / {display(c.output_limit)}
                  </Fact>
                  <Fact label="Publication eligible">
                    {display(c.publication_eligible)}
                  </Fact>
                </div>
                <ConfigDetail c={c} />
                <div className="admin-actions">
                  {(c.approval_state === "pending"
                    ? ["approved", "rejected"]
                    : c.approval_state === "approved"
                      ? ["revoked"]
                      : []
                  ).map((decision) => (
                    <Confirm
                      key={decision}
                      label={
                        decision === "approved"
                          ? "Approve"
                          : decision === "rejected"
                            ? "Reject"
                            : "Revoke"
                      }
                      description={`Set exact global configuration ${c.model_id} (${c.id}), runtime ${c.runtime_tag}, digest ${c.artifact_digest}, to ${decision}. Server independently enforces eligibility.`}
                      target={JSON.stringify([
                        c.id,
                        c.artifact_digest,
                        c.approval_state,
                        decision,
                      ])}
                      disabled={a.locked || !queryReady(q)}
                      action={() =>
                        void a.call("model-review", ok, { id: c.id, decision })
                      }
                    />
                  ))}
                </div>
              </article>
            ))}
          </div>
        )}
      </Records>
      <article className="panel">
        <PanelHead title="Shared publication requests" />
        <Records query={reviews}>
          {!reviews.data?.length ? (
            <p className="admin-empty">No shared publication requests.</p>
          ) : (
            reviews.data.map((r) => {
              const rid = String(r.id),
                candidates = approved.filter((c) => matchesSubmission(c, r)),
                selected = queryReady(q)
                  ? candidates.find((c) => c.id === selections[rid])
                  : undefined;
              return (
                <div className="admin-publication" key={rid}>
                  <div className="admin-panel-head">
                    <h3>
                      Submitted configuration{" "}
                      <Ref value={r.private_configuration} />
                    </h3>
                    <ManagedState value={r.state} />
                  </div>
                  <Details
                    fields={[
                      ["Request ID", r.id, true],
                      [
                        "Private configuration ID",
                        r.private_configuration,
                        true,
                      ],
                      ["Requester", r.account, true],
                      ["Global configuration ID", r.global_configuration, true],
                      ["Exact submitted configuration", r.configuration],
                      ["State", r.state],
                      ["Created", r.created_at],
                      ["Reviewed", r.reviewed_at],
                    ]}
                  />
                  {r.state === "pending" && (
                    <>
                      <label>
                        Matching approved global configuration
                        <select
                          value={selected?.id ?? ""}
                          disabled={!queryReady(q) || a.locked}
                          onChange={(e) =>
                            set((old) => ({ ...old, [rid]: e.target.value }))
                          }
                        >
                          <option value="">Select exact global record</option>
                          {candidates.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.model_id} · {c.runtime_tag} · {shortRef(c.id)}{" "}
                              · {shortRef(c.artifact_digest)}
                            </option>
                          ))}
                        </select>
                      </label>
                      {!candidates.length && (
                        <p>
                          No verified matching approved configuration is
                          available.
                        </p>
                      )}
                      {selected && <ConfigDetail c={selected} />}
                      <div className="admin-actions">
                        <Confirm
                          label="Approve publication"
                          description={`Approve request ${rid}, private configuration ${display(r.private_configuration)}, linking exact global configuration ${selected?.id ?? "none"} and digest ${selected?.artifact_digest ?? "none"}. Central validates artifact and configuration equivalence; no installation or enablement.`}
                          target={JSON.stringify([
                            rid,
                            r.private_configuration,
                            r.state,
                            selected?.id,
                            selected?.artifact_digest,
                          ])}
                          disabled={
                            !selected || !queryReady(reviews) || a.locked
                          }
                          action={() =>
                            selected &&
                            void a.call("model-decision", ok, {
                              id: r.id,
                              global_id: selected.id,
                            })
                          }
                        />
                        <Confirm
                          label="Reject publication"
                          description={`Reject exact request ${rid}, private configuration ${display(r.private_configuration)}; configuration remains private.`}
                          target={JSON.stringify([
                            rid,
                            r.state,
                            r.private_configuration,
                          ])}
                          disabled={a.locked || !queryReady(reviews)}
                          action={() =>
                            void a.call("model-decision", ok, {
                              id: r.id,
                              global_id: null,
                            })
                          }
                        />
                      </div>
                    </>
                  )}
                </div>
              );
            })
          )}
        </Records>
      </article>
      {a.status}
    </>
  );
}
function Quotas() {
  const { user } = useSession(),
    a = useAction(),
    [params] = useSearchParams(),
    initial = params.get("account") ?? "",
    [id, setId] = useState(validId(initial) ? initial : ""),
    [target, setTarget] = useState(""),
    [edit, setEdit] = useState(false);
  const fields = [
    ["rpm", "RPM limit", 60],
    ["daily", "Daily requests", 10000],
    ["tokens", "Daily tokens", 10000000],
    ["keys", "Active keys", 20],
  ] as const;
  const [draft, setDraft] = useState<Record<string, string>>({
    rpm: "",
    daily: "",
    tokens: "",
    keys: "",
  });
  const view = can(user, "quotas.view"),
    modify = can(user, "quotas.modify"),
    valid = validId(id) && (id !== user.id || owner(user));
  const quota = useManaged(
    "quota-target",
    rows,
    { id: target },
    !!target && target === id && view,
  );
  const usage = useManaged(
    "quota-usage",
    quotaUsage,
    { id: target },
    !!target && target === id && view,
  );
  const body = Object.fromEntries(
    fields.map(([k]) => [k, draft[k] ? Number(draft[k]) : null]),
  );
  const validDraft = fields.every(
    ([k, , max]) =>
      body[k] === null ||
      (Number.isInteger(body[k]) &&
        Number(body[k]) >= 1 &&
        Number(body[k]) <= max),
  );
  const limit = (v: unknown) =>
    v === null ? "No finite limit reported" : display(v);
  return (
    <>
      <article className="panel admin-form-panel">
        <PanelHead title="Account quota exceptions" />
        <p>
          Exceptional per-account overrides. Existing defaults and enforcement
          are unchanged. Enter an independently authorized account ID.
        </p>
        <Field
          name="quota-id"
          label="Account ID"
          value={id}
          disabled={a.locked}
          onChange={(e) => {
            setId(e.target.value);
            setTarget("");
            setEdit(false);
            setDraft({ rpm: "", daily: "", tokens: "", keys: "" });
          }}
        />
        {view && (
          <Button disabled={!valid || a.locked} onClick={() => setTarget(id)}>
            View quota and usage
          </Button>
        )}
        {modify && (
          <Button
            variant="outline"
            disabled={!valid || a.locked}
            onClick={() => setEdit((v) => !v)}
          >
            {edit ? "Close override editor" : "Advanced: replace overrides"}
          </Button>
        )}
      </article>
      {view && target && target === id && (
        <article className="panel">
          <PanelHead title="Actual usage · UTC" />
          <Exact label="Account ID" value={target} />
          <Records query={usage}>
            {usage.data && usage.data.account === target ? (
              <>
                <p>
                  Day starting {usage.data.utc_day}. Rolling RPM includes exempt
                  requests.
                </p>
                <div className="admin-summary-strip">
                  <SummaryFact
                    label="RPM used"
                    note={`Shared: ${usage.data.shared_rpm} · Personal: ${limit(usage.data.personal_rpm)}`}
                  >
                    {usage.data.rpm_used}
                  </SummaryFact>
                  <SummaryFact
                    label="Standard daily"
                    note={`Limit: ${limit(usage.data.daily_limit)}`}
                  >
                    {usage.data.daily_used}
                  </SummaryFact>
                  <SummaryFact
                    label="Standard charged"
                    note={`Token limit: ${limit(usage.data.token_limit)}`}
                  >
                    {usage.data.charged_tokens}
                  </SummaryFact>
                  <SummaryFact
                    label="Active keys"
                    note={`Limit: ${usage.data.key_limit}`}
                  >
                    {usage.data.keys_used}
                  </SummaryFact>
                </div>
                <div className="admin-facts">
                  <Fact label="Standard measured tokens">
                    {display(usage.data.measured_tokens)}
                  </Fact>
                  <Fact label="Measured samples">
                    {usage.data.measured_samples}
                  </Fact>
                  <Fact label="Exempt requests">
                    {usage.data.exempt_requests}
                  </Fact>
                  <Fact label="Exempt charged tokens">
                    {usage.data.exempt_charged_tokens}
                  </Fact>
                  <Fact label="Exempt measured tokens">
                    {display(usage.data.exempt_measured_tokens)}
                  </Fact>
                  <Fact label="Exempt measured samples">
                    {usage.data.exempt_measured_samples}
                  </Fact>
                </div>
                <p>
                  {usage.data.owner_exempt
                    ? "Owner daily/token exemption."
                    : usage.data.personal_exempt
                      ? "Personal hardware daily/token exemption."
                      : "Ordinary Shared quotas apply."}{" "}
                  Missing measurements remain unavailable; charged tokens
                  include reservations and conservative charges.
                </p>
              </>
            ) : (
              <p>Quota usage unavailable for exact target.</p>
            )}
          </Records>
          <h3>Stored overrides</h3>
          <Records query={quota}>
            <AdminTable
              rows={quota.data ?? []}
              rowKey={(r) => String(r.account ?? target)}
              empty="No stored override; defaults apply."
              columns={fields.map(([k, label]) => ({
                label,
                render: (r: Row) => (r[k] == null ? "Default" : display(r[k])),
              }))}
            />
          </Records>
        </article>
      )}
      {modify && edit && valid && (
        <article className="panel admin-form-panel">
          <PanelHead title="Replacement overrides" />
          <Exact label="Target account ID" value={id} />
          <p>
            Supply a complete replacement. Blank restores the default, not
            unlimited.
          </p>
          <div className="admin-form-grid">
            {fields.map(([k, label, max]) => (
              <Field
                key={k}
                name={k}
                label={label}
                type="number"
                min={1}
                max={max}
                step={1}
                required={false}
                disabled={a.locked}
                value={draft[k]}
                onChange={(e) =>
                  setDraft((old) => ({ ...old, [k]: e.target.value }))
                }
              />
            ))}
          </div>
          <Confirm
            label="Replace overrides"
            description={`Replace all quota overrides for ${id}: ${fields.map(([k, label]) => label + ": " + (body[k] ?? "Default")).join("; ")}. Blank means restore default.`}
            target={JSON.stringify([id, body])}
            disabled={!validDraft || a.locked}
            action={() => void a.call("quota", ok, { id, ...body })}
          />
        </article>
      )}
      {a.status}
    </>
  );
}

function Audit() {
  const { data } = useLive(),
    [anchors, setAnchors] = useState<number[]>([]),
    before = anchors.at(-1),
    q = useManaged(
      "audit",
      rows,
      before === undefined ? {} : { before_id: before },
      before !== undefined,
    );
  const list = before === undefined ? data?.audit : q.data;
  const last = list?.at(-1)?.id;
  const next =
    typeof last === "number" && Number.isSafeInteger(last) && last > 0
      ? last
      : typeof last === "string" &&
          /^\d+$/.test(last) &&
          Number.isSafeInteger(Number(last))
        ? Number(last)
        : undefined;
  const table =
    list == null ? (
      <p role="status">Audit projection unavailable.</p>
    ) : (
      <AdminTable
        rows={list}
        rowKey={(r) => String(r.id)}
        empty="No retained audit records in this view."
        columns={[
          { label: "Time · UTC", render: (r) => <TimeValue value={r.at} /> },
          {
            label: "Action",
            render: (r) => (
              <span title={display(r.action)}>{auditLabel(r.action)}</span>
            ),
          },
          {
            label: "Outcome",
            render: (r) => <ManagedState value={r.result} />,
          },
          {
            label: "Actor / target",
            render: (r) => (
              <div className="admin-name">
                <Ref value={r.actor} />
                <small>
                  {display(r.target_kind)} · <Ref value={r.target_uuid} />
                </small>
              </div>
            ),
          },
          {
            label: "Stage / visibility",
            render: (r) => (
              <div className="admin-name">
                {human(r.event_stage)}
                <small>{human(r.visibility)}</small>
              </div>
            ),
          },
          {
            label: "Details",
            render: (r) => (
              <Details
                fields={rowFields(r, [
                  "id",
                  "at",
                  "actor",
                  "action",
                  "target_kind",
                  "target_uuid",
                  "visibility",
                  "result",
                  "event_stage",
                ])}
              />
            ),
          },
        ]}
      />
    );
  return (
    <article className="panel">
      <PanelHead title="Scoped audit history" />
      <p>
        {before === undefined
          ? "Latest authenticated feed (up to 100 retained entries)."
          : "Older retained entries before the selected event ID."}{" "}
        Audit metadata only.
      </p>
      {before === undefined ? table : <Records query={q}>{table}</Records>}
      <div className="admin-pagination">
        <Button
          variant="outline"
          disabled={before === undefined}
          onClick={() => setAnchors([])}
        >
          Latest live
        </Button>
        <Button
          variant="outline"
          disabled={before === undefined}
          onClick={() => setAnchors((old) => old.slice(0, -1))}
        >
          Newer
        </Button>
        <Button
          variant="outline"
          disabled={!next || (before !== undefined && !queryReady(q))}
          onClick={() => next && setAnchors((old) => [...old, next])}
        >
          Older
        </Button>
      </div>
    </article>
  );
}
function SharedTarget() {
  const { user } = useSession(),
    a = useAction(),
    [id, set] = useState(""),
    [target, load] = useState("");
  const q = useManaged(
    "inventory",
    inventory,
    { server: target },
    !!target && id === target && can(user, "servers.monitor_shared"),
  );
  return (
    <article className="panel admin-form-panel">
      <PanelHead title="Known shared server" />
      <p>
        Shared fleet listing is not granted. Use a separately known server ID;
        the server verifies Shared scope and permission.
      </p>
      <Field
        name="shared-target"
        label="Server ID"
        value={id}
        disabled={a.locked}
        onChange={(e) => {
          set(e.target.value);
          load("");
        }}
      />
      {can(user, "servers.monitor_shared") && (
        <>
          <Button
            variant="outline"
            disabled={!validId(id) || a.locked}
            onClick={() => load(id)}
          >
            Inspect permitted inventory
          </Button>
          {target && target === id && (
            <Records query={q}>
              <AdminTable
                rows={q.data ?? []}
                rowKey={(r) => String(r.configuration_id ?? r.runtime_tag)}
                columns={[
                  {
                    label: "Approved model",
                    render: (r) => display(r.model_id ?? r.runtime_tag),
                  },
                  { label: "Connected", render: (r) => display(r.connected) },
                  { label: "Reachable", render: (r) => display(r.reachable) },
                  { label: "Ready", render: (r) => display(r.ready) },
                  { label: "Loaded", render: (r) => display(r.loaded) },
                  {
                    label: "Details",
                    render: (r) => (
                      <Details
                        fields={[
                          ["Configuration ID", r.configuration_id, true],
                          ["Runtime tag", r.runtime_tag],
                          ["Installed", r.installed],
                          ["Loaded", r.loaded],
                          ["Ready", r.ready],
                        ]}
                      />
                    ),
                  },
                ]}
              />
            </Records>
          )}
        </>
      )}
      {can(user, "servers.control_shared") && (
        <SharedControls
          id={id}
          label="Known shared server"
          disabled={!validId(id)}
          action={a}
        />
      )}
      {a.status}
    </article>
  );
}
function SharedControls({
  id,
  label,
  state,
  disabled = false,
  action: a,
}: {
  id: string;
  label: string;
  state?: string;
  disabled?: boolean;
  action: ReturnType<typeof useAction>;
}) {
  return (
    <div className="admin-actions">
      {["draining", "disabled", "enabled"].map((desired) => (
        <Confirm
          key={desired}
          label={
            desired === "draining"
              ? "Drain shared"
              : desired === "disabled"
                ? "Disable shared"
                : "Restore shared"
          }
          description={
            desired === "enabled"
              ? `Restore Shared participation for ${label} (${id}) only with current local consent, reconciliation and fresh readiness. Independent maintenance and restrictions remain in force.`
              : `Fence Shared participation for ${label} (${id}). Does not stop Ollama.`
          }
          target={JSON.stringify([id, state, desired])}
          disabled={disabled || a.locked || state === "revoked"}
          action={() =>
            void a.call("shared-control", ok, { server: id, desired })
          }
        />
      ))}
    </div>
  );
}
const globalPage = z.object({ items: rows, next: z.string().nullable() });
function GlobalRequests() {
  const { data } = useLive(),
    [cursors, setCursors] = useState<string[]>([]),
    [slice, setSlice] = useState(0),
    [head, setHead] = useState<Row[]>(),
    [frozen, setFrozen] = useState<{
      cursor: string;
      items: Row[];
      next: string | null;
    }>();
  const cursor = cursors.at(-1),
    q = useManaged(
      "global-history",
      globalPage,
      cursor ? { cursor } : {},
      !!cursor,
      2000,
    );
  const list = cursor
    ? frozen?.cursor === cursor
      ? frozen.items
      : q.data?.items
    : (head ?? data?.global_requests);
  const last = list?.at(-1),
    next = cursor
      ? frozen?.cursor === cursor
        ? frozen.next
        : q.data?.next
      : list?.length === 50 && last
        ? String(last.admitted) + "|" + String(last.id)
        : null;
  const ready = !!list && (!cursor || queryReady(q));
  const pageSize = 10;
  function freeze() {
    if (!cursor && !head && list) setHead([...list]);
    if (cursor && !frozen && q.data)
      setFrozen({ cursor, items: [...q.data.items], next: q.data.next });
  }
  function older() {
    if (!ready || !list) return;
    freeze();
    if ((slice + 1) * pageSize < list.length) {
      setSlice(slice + 1);
      return;
    }
    if (next) {
      setCursors((old) => [...old, next]);
      setSlice(0);
      setFrozen(undefined);
    }
  }
  function newer() {
    if (!ready) return;
    if (slice > 0) {
      freeze();
      setSlice(slice - 1);
      return;
    }
    if (cursor) {
      setCursors((old) => old.slice(0, -1));
      setSlice(4);
      setFrozen(undefined);
    }
  }
  function latest() {
    setCursors([]);
    setSlice(0);
    setHead(undefined);
    setFrozen(undefined);
  }
  const shown = list?.slice(slice * pageSize, (slice + 1) * pageSize) ?? [];
  const table =
    list == null ? (
      <p role="status">Request metadata projection unavailable.</p>
    ) : (
      <AdminTable
        rows={shown}
        rowKey={(r) => String(r.id)}
        empty="No retained request metadata in this view."
        columns={[
          {
            label: "Admitted · UTC",
            render: (r) => <TimeValue value={r.admitted} />,
          },
          {
            label: "Model",
            render: (r) => <strong>{display(r.model)}</strong>,
          },
          {
            label: "Outcome",
            render: (r) => <ManagedState value={r.outcome} />,
          },
          {
            label: "Measured tokens",
            numeric: true,
            render: (r) => <NumberValue value={r.measured_tokens} />,
          },
          {
            label: "Charged tokens",
            numeric: true,
            render: (r) => <NumberValue value={r.charged} />,
          },
          {
            label: "Request / account",
            render: (r) => (
              <div className="admin-name">
                <Ref value={r.id} />
                <small>
                  <Ref value={r.account} />
                </small>
              </div>
            ),
          },
          { label: "Server", render: (r) => <Ref value={r.server_id} /> },
          {
            label: "Details",
            render: (r) => (
              <Details
                fields={rowFields(r, [
                  "id",
                  "account",
                  "server_id",
                  "admitted",
                  "model",
                  "outcome",
                  "charged",
                  "measured_tokens",
                  "prompt_tokens",
                  "completion_tokens",
                  "provenance",
                ])}
              />
            ),
          },
        ]}
      />
    );
  return (
    <article className="panel">
      <PanelHead title="Global request metadata" />
      <p>
        Authorized Shared routes only. Measured counts are independent of
        charged tokens; missing measurements remain unavailable.
      </p>
      <p className="scope-note">
        {head || cursor
          ? "Traversing a verified retained snapshot; select Latest live to refresh the head."
          : "Latest authenticated request snapshot (up to 50)."}{" "}
        {list &&
          list.length > 0 &&
          `Rows ${slice * pageSize + 1}–${Math.min((slice + 1) * pageSize, list.length)} of ${list.length} on this server page.`}
      </p>
      {cursor ? <Records query={q}>{table}</Records> : table}
      <div className="admin-pagination">
        <Button variant="outline" disabled={!head && !cursor} onClick={latest}>
          Latest live
        </Button>
        <Button
          variant="outline"
          disabled={!ready || (!slice && !cursor)}
          onClick={newer}
        >
          Newer requests
        </Button>
        <Button
          variant="outline"
          disabled={
            !ready ||
            (!next && (!list || (slice + 1) * pageSize >= list.length))
          }
          onClick={older}
        >
          Older requests
        </Button>
      </div>
    </article>
  );
}
function ServerCard({
  s,
  spectator = false,
  control = false,
  action: a,
}: {
  s: LiveServer;
  spectator?: boolean;
  control?: boolean;
  action: ReturnType<typeof useAction>;
}) {
  return (
    <article className="panel admin-machine-card">
      <div className="machine-heading">
        <div>
          <h3>{s.label}</h3>
          <small>
            {shortRef(s.id)} · {human(s.sharing_mode)}
          </small>
        </div>
        {!spectator && (
          <ManagedState
            value={
              s.connected === undefined
                ? "Not monitored"
                : s.connected
                  ? "Online"
                  : "Offline"
            }
          />
        )}
      </div>
      {spectator ? (
        <p>Serving models: {s.serving_models?.join(", ") || "None reported"}</p>
      ) : (
        <div className="admin-facts">
          <Fact label="Runtime">
            <ManagedState
              value={
                s.runtime_status ??
                (s.connected && s.reachable
                  ? "Reachable"
                  : s.connected === undefined
                    ? "Not monitored"
                    : "Unknown")
              }
            />
          </Fact>
          <Fact label="Assignment">
            <ManagedState
              value={
                s.assigned === true
                  ? "Busy"
                  : s.idle === true
                    ? "Idle"
                    : "Unknown"
              }
            />
          </Fact>
          <Fact label="Approval">
            <ManagedState value={s.approval_state} />
          </Fact>
          <Fact label="Provisioning">
            <ManagedState value={s.provisioning_state} />
          </Fact>
          <Fact label="Participation">
            <ManagedState value={s.state} />
          </Fact>
          <Fact label="Inventory">
            {s.inventory === undefined
              ? "Not monitored"
              : s.inventory.length + " configurations"}
          </Fact>
        </div>
      )}
      <Details
        label="Machine details"
        fields={[
          ["Machine ID", s.id, true],
          ["Hardware", s.hardware],
        ]}
      >
        {!spectator && s.inventory !== undefined && (
          <div className="admin-inventory">
            {s.inventory.length ? (
              s.inventory.map((r, i) => (
                <div key={String(r.configuration_id ?? r.runtime_tag ?? i) + i}>
                  <strong>{display(r.model_id ?? r.runtime_tag)}</strong>
                  <p>
                    Loaded: {display(r.loaded)} · Ready: {display(r.ready)} ·
                    Available: {display(r.available)}
                  </p>
                  <Exact value={r.configuration_id} label="Configuration ID" />
                </div>
              ))
            ) : (
              <p>No monitored inventory reported.</p>
            )}
          </div>
        )}
      </Details>
      {control && !spectator && (
        <SharedControls
          id={s.id}
          label={s.label}
          state={s.state}
          disabled={s.state === undefined}
          action={a}
        />
      )}
    </article>
  );
}
function LivePage({ page }: { page: string }) {
  const { data } = useLive(),
    { user } = useSession(),
    a = useAction();
  if (!data) return null;
  if (page === "requests") return <GlobalRequests />;
  if (page === "analytics")
    return (
      <article className="panel activity-panel">
        <PanelHead title="Shared activity" />
        <p>Authorized Shared routes only. UTC admission-day aggregates.</p>
        <FleetActivity view="shared" />
      </article>
    );
  const privateView = page === "private",
    viewFleet = privateView ? owner(user) : can(user, "servers.view_shared");
  const fleet = viewFleet
    ? data.fleet.filter((s) =>
        privateView
          ? !s.own && s.sharing_mode === "private"
          : s.sharing_mode === "shared",
      )
    : [];
  return (
    <>
      {privateView && (
        <p>
          Read-only private spectator. Hardware, serving models and aggregate
          activity only.
        </p>
      )}
      {!privateView && !viewFleet && <SharedTarget />}
      {viewFleet &&
        (!fleet.length ? (
          <p className="admin-empty">
            No visible {privateView ? "private" : "shared"} servers.
          </p>
        ) : privateView ? (
          <div className="admin-spectator-grid">
            {fleet.map((s) => (
              <section key={s.id} className="admin-spectator">
                <ServerCard s={s} spectator action={a} />
                <article className="panel">
                  <PanelHead title="Private aggregate activity" />
                  <FleetActivity view="private" server={s.id} />
                </article>
              </section>
            ))}
          </div>
        ) : (
          <div className="admin-machine-grid">
            {fleet.map((s) => (
              <ServerCard
                key={s.id}
                s={s}
                control={can(user, "servers.control_shared")}
                action={a}
              />
            ))}
          </div>
        ))}
      {!privateView && owner(user) && (
        <Restrictions scope="owner_server" servers={fleet} />
      )}
      {a.status}
    </>
  );
}
function Platform() {
  const { data } = useLive(),
    a = useAction();
  if (!data) return null;
  const m = data.maintenance;
  return (
    <>
      <article className="panel">
        <PanelHead title="Maintenance and registration" />
        <div className="admin-summary-strip">
          <SummaryFact label="Mode">
            <ManagedState value={m.operating_mode} />
          </SummaryFact>
          <SummaryFact label="Registration">
            <ManagedState value={m.registration ? "Open" : "Closed"} />
          </SummaryFact>
          <SummaryFact label="Scheduling">
            <ManagedState value={m.paused ? "Paused" : "Enabled"} />
          </SummaryFact>
        </div>
        <div className="admin-routine-grid">
          <section>
            <h3>Operating mode</h3>
            <div className="admin-actions">
              {["normal", "shared_maintenance", "platform_maintenance"].map(
                (mode) => (
                  <Confirm
                    key={mode}
                    label={human(mode)}
                    description={
                      mode === "shared_maintenance"
                        ? "Pause Shared inference; eligible Personal routing can continue while Central is available."
                        : mode === "platform_maintenance"
                          ? "Pause all Ownio inference. Independent local Ollama activity is outside Ownio control."
                          : "Return maintenance mode to normal; separate restrictions remain active."
                    }
                    target={JSON.stringify([m.operating_mode, mode])}
                    disabled={a.locked || mode === m.operating_mode}
                    action={() =>
                      void a.call("maintenance", accepted, {
                        confirmed: true,
                        mode,
                      })
                    }
                  />
                ),
              )}
            </div>
          </section>
          <section>
            <h3>Registration and scheduling</h3>
            <div className="admin-actions">
              <Confirm
                label={
                  m.registration ? "Close registration" : "Open registration"
                }
                description={`Set registration availability to ${m.registration ? "closed" : "open"}.`}
                target={String(m.registration)}
                disabled={a.locked}
                action={() =>
                  void a.call("maintenance", accepted, {
                    confirmed: true,
                    registration: !m.registration,
                  })
                }
              />
              <Confirm
                label={m.paused ? "Resume scheduling" : "Pause scheduling"}
                description={`Set scheduling to ${m.paused ? "enabled" : "paused"}; independent restrictions remain active.`}
                target={String(m.paused)}
                disabled={a.locked}
                action={() =>
                  void a.call("maintenance", accepted, {
                    confirmed: true,
                    paused: !m.paused,
                  })
                }
              />
            </div>
          </section>
        </div>
        {a.status}
      </article>
      <Restrictions scope="platform" servers={[]} />
      <article className="panel">
        <PanelHead title="Owner credentials" />
        <p>
          Owner credentials are changed only through the accepted offline Owner
          recovery procedure. No browser password mutation is supported.
        </p>
      </article>
    </>
  );
}
