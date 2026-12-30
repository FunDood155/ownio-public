import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import * as Dialog from "@radix-ui/react-dialog";
import { cloudMode, privateOrigin } from "../cloud-mode";
import { useSession, announce } from "../app/session";
import { send, ok, Problem } from "../api/client";
import { Button } from "../components/ui/Button";
import { Field, useSubmission } from "../components/Forms";
import {
  contributor,
  recovery,
  display,
  accepted,
  myApplication,
  notificationPage,
} from "./contracts";
import { useLive } from "./live";
import {
  Confirm,
  LiveGate,
  LiveStatus,
  useAction,
  QueryState,
  useManaged,
} from "./ui";
import { Exact, ManagedState, human, utcStamp } from "./presentation";

export function Contribution() {
  const { user } = useSession(),
    a = useAction();
  const q = useManaged("my-application", myApplication);
  const names = {
    none: "No application",
    pending: "Pending",
    approved: "Approved",
    rejected: "Rejected",
  };
  return (
    <section className="settings">
      <h1>Become a contributor</h1>
      <div className="panel">
        <p>
          {contributor(user)
            ? "Your account is eligible to enroll its own hardware. Each machine requires separate approval."
            : "Apply to contribute a machine. Approval is required before enrollment. Private servers serve your own eligible requests only."}
        </p>
        <LiveGate>
          <QueryState query={q}>
            {q.data && (
              <>
                <p role="status">Application status: {names[q.data.status]}</p>
                {q.data.updated && <p>Updated: {q.data.updated}</p>}
                {q.data.status === "pending" && (
                  <p>Your application is awaiting review.</p>
                )}
                {q.data.status === "rejected" && (
                  <p>You may submit a new application.</p>
                )}
                {contributor(user) ? (
                  cloudMode ? (
                    <a href={privateOrigin + "/console/servers"}>
                      My servers (private Tailnet)
                    </a>
                  ) : (
                    <Link to="/console/servers">My servers</Link>
                  )
                ) : (
                  (q.data.status === "none" ||
                    q.data.status === "rejected") && (
                    <Confirm
                      label="Submit contributor application"
                      description="Request contributor access from the owner or an authorized reviewer. No machine is enrolled by this action."
                      disabled={a.locked}
                      action={() =>
                        void a.call(
                          "apply",
                          ok,
                          {},
                          undefined,
                          "Application submitted. Reviewers must approve access before hardware management becomes available.",
                        )
                      }
                    />
                  )
                )}
              </>
            )}
          </QueryState>
          {a.status}
        </LiveGate>
      </div>
    </section>
  );
}
export function DeleteAccount() {
  const { user, expire, masked } = useSession(),
    navigate = useNavigate(),
    task = useSubmission();
  const [open, setOpen] = useState(false),
    [intent, setIntent] = useState(false);
  useEffect(() => {
    if (masked) {
      setOpen(false);
      setIntent(false);
    }
  }, [masked]);
  if (user.role === "owner") return null;
  return (
    <section>
      <h2>Delete account</h2>
      <p>
        Deletion revokes normal access and API keys, fences contributor work,
        and schedules linked platform data for deletion after 15 days (360
        hours). Local model files are not deleted. During the recovery period,
        sign in to restore your account; old credentials will not be revived.
      </p>
      <Dialog.Root
        open={open && !masked}
        onOpenChange={(v) => {
          setOpen(v);
          setIntent(false);
        }}
      >
        <Dialog.Trigger asChild>
          <Button variant="outline">Delete account</Button>
        </Dialog.Trigger>
        <Dialog.Portal>
          <Dialog.Overlay className="veil" />
          <Dialog.Content className="sheet management-dialog">
            <Dialog.Title>Confirm account deletion</Dialog.Title>
            <Dialog.Description>
              Normal access ends immediately. You can restore your account
              during the 360-hour recovery window. This does not delete local
              model files.
            </Dialog.Description>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget;
                const current = String(new FormData(form).get("current") ?? "");
                form.reset();
                if (!intent) return;
                void task.run(async (signal) => {
                  await send("delete", ok, { current }, signal);
                  announce();
                  expire();
                  navigate("/login", { replace: true });
                });
              }}
            >
              <Field
                type="password"
                name="current"
                label="Current password"
                autoComplete="current-password"
              />
              <label className="tools">
                <input
                  type="checkbox"
                  checked={intent}
                  onChange={(e) => setIntent(e.target.checked)}
                />{" "}
                I intend to delete my account
              </label>
              {task.notice}
              <Button disabled={!intent || task.locked}>
                Confirm deletion
              </Button>
            </form>
            <Dialog.Close asChild>
              <Button variant="outline">Cancel</Button>
            </Dialog.Close>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </section>
  );
}
export function Recovery() {
  const navigate = useNavigate(),
    task = useSubmission();
  const [deadline, set] = useState<string>(),
    [issue, fail] = useState("");
  useEffect(() => {
    const c = new AbortController();
    void send("recovery-status", recovery, {}, c.signal)
      .then((v) => set(v.deadline))
      .catch((e) => {
        if (!c.signal.aborted)
          fail(
            e instanceof Problem ? e.message : "Recovery session unavailable.",
          );
      });
    return () => c.abort();
  }, []);
  function run(op: string) {
    void task.run(async (signal) => {
      await send(op, ok, {}, signal);
      announce();
      navigate("/login", { replace: true });
    });
  }
  return (
    <section className="auth">
      <h1>Account recovery</h1>
      {deadline ? (
        <>
          <p>
            Normal account access is disabled. Recovery deadline:{" "}
            {new Date(deadline).toLocaleString()} (local time).
          </p>
          <p>
            Restore your prior eligible account status and setup. Previously
            revoked sessions and API keys remain revoked.
          </p>
          <Confirm
            label="Restore account"
            description="Restore the account before the verified deadline. Sign in again afterward."
            disabled={task.locked}
            action={() => run("recover")}
          />
          <Button
            variant="outline"
            disabled={task.locked}
            onClick={() => run("logout")}
          >
            Sign out
          </Button>
        </>
      ) : (
        <p role="status">{issue || "Checking recovery status…"}</p>
      )}
      {task.notice}
      <Link to="/login">Return to sign in</Link>
    </section>
  );
}
// Only map audit event names confirmed by the existing v3_event contract.
const notificationLabels: Record<string, string> = {
  "model.approve": "Model approved",
  "model.reject": "Model rejected",
  "model.revoke": "Model revoked",
  "server.approve": "Machine approved",
  "server.reject": "Machine rejected",
  "server.revoke": "Machine revoked",
  "account.approve": "Account approved",
  "account.reject": "Account rejected",
  "account.suspend": "Account suspended",
  "account.restore": "Account restored",
  "account.delete": "Account deletion",
  "account.recover": "Account recovery",
  "admin.change": "Administrator change",
  "contributor.change": "Contributor change",
  "runtime.manage": "Runtime management",
  "runtime.critical": "Critical runtime incident",
  "runtime.recovery": "Runtime recovery",
  "maintenance.change": "Maintenance change",
  "emergency.control": "Emergency control",
  "quota.change": "Quota change",
  "quota.threshold": "Quota threshold",
};
export function Notifications() {
  return (
    <section className="management contributor-console notifications-console">
      <header className="page-head management-head">
        <h1>Notifications</h1>
        <LiveStatus compact />
      </header>
      <LiveGate>
        <NotificationList />
      </LiveGate>
    </section>
  );
}
function NotificationList() {
  const { data } = useLive(),
    a = useAction(),
    [pages, setPages] = useState<string[]>([]);
  const cursor = pages.at(-1);
  const older = useManaged(
    "notification-page",
    notificationPage,
    cursor ? { cursor } : {},
    !!cursor,
    2000,
  );
  const notices = cursor
    ? older.isError || older.isFetching
      ? []
      : (older.data?.items ?? [])
    : (data?.notifications ?? []);
  const last = data?.notifications.at(-1);
  const next = cursor
    ? older.isError || older.isFetching
      ? null
      : older.data?.next
    : data?.notifications.length === 100 && last
      ? String(last.created_at) + "|" + String(last.id)
      : null;
  const verifiedEmpty =
    !notices.length &&
    (!cursor || (!!older.data && !older.isError && !older.isFetching));
  return (
    <>
      <p className="scope-note">
        Retained notices · 30 days. Reading a notice does not resolve an
        incident.
      </p>
      {data?.incidents.length ? (
        <article className="panel incident-panel">
          <h2>Unresolved recovery incidents</h2>
          {data.incidents.map((i) => (
            <div className="incident-row" key={String(i.id)}>
              <div className="management-section-head">
                <strong>
                  {data.fleet.find((s) => s.id === i.server_id)?.label ??
                    "Affected machine"}
                </strong>
                <ManagedState value={i.state} />
              </div>
              <p>
                {human(i.outcome)} · Detected {utcStamp(i.detected_at)}
              </p>
              <p>
                Restore runtime health locally, then request verification.
                Reading or dismissing does not resolve an incident.
              </p>
              {i.suppression_reason != null && (
                <p>Suppression: {display(i.suppression_reason)}</p>
              )}
              <details>
                <summary>Incident details</summary>
                <Exact value={i.id} label="incident ID" />
                <Exact value={i.server_id} label="machine ID" />
              </details>
              {["critical", "suppressed"].includes(String(i.state)) && (
                <Confirm
                  label="Verify manual recovery"
                  target={String(i.id)}
                  description={`Ask the connected managed Connector to verify actual runtime and inventory health for incident ${i.id}. This does not start Ollama.`}
                  disabled={
                    a.locked ||
                    !data.fleet.find((s) => s.id === i.server_id)?.connected
                  }
                  action={() =>
                    void a.call("incident-resolve", accepted, {
                      id: i.id,
                      confirmed: true,
                    })
                  }
                />
              )}
            </div>
          ))}
        </article>
      ) : (
        <p className="scope-note">No unresolved recovery incidents reported.</p>
      )}
      <h2 className="management-section-title">Retained notices</h2>
      {cursor && (
        <QueryState query={older}>
          {older.isFetching && <p role="status">Checking retained notices…</p>}
        </QueryState>
      )}
      {verifiedEmpty && (
        <div className="panel empty-management">
          No notifications in the current view.
        </div>
      )}
      {notices.length > 0 && (
        <div className="panel notice-list">
          {notices.map((n) => (
            <article className="notice-row" key={String(n.id)}>
              <div>
                <strong>
                  {Object.hasOwn(notificationLabels, String(n.event_type))
                    ? notificationLabels[String(n.event_type)]
                    : display(n.event_type)}
                </strong>
                <small>{utcStamp(n.created_at)}</small>
                <details>
                  <summary>Notice details</summary>
                  <p>Event: {display(n.event_type)}</p>
                  <Exact value={n.id} label="notification ID" />
                  <small>Exact time: {display(n.created_at)}</small>
                  {n.incident_id != null && (
                    <Exact value={n.incident_id} label="incident ID" />
                  )}
                </details>
              </div>
              <ManagedState value={n.read_at ? "Read" : "Unread"} />
              {!n.read_at && (
                <Button
                  variant="outline"
                  disabled={a.locked}
                  onClick={() =>
                    void a.call(
                      "notification-read",
                      ok,
                      { id: n.id },
                      undefined,
                      "Marked as read. This does not resolve an incident.",
                    )
                  }
                >
                  Mark as read
                </Button>
              )}
            </article>
          ))}
        </div>
      )}
      {(cursor || next) && (
        <div className="management-section-head notification-pagination">
          <Button
            variant="outline"
            disabled={!cursor}
            onClick={() => setPages((old) => old.slice(0, -1))}
          >
            Newer
          </Button>
          <Button
            variant="outline"
            disabled={!next || older.isFetching}
            onClick={() => next && setPages((old) => [...old, next])}
          >
            Older
          </Button>
        </div>
      )}
      {a.status}
    </>
  );
}
export function CriticalIncident() {
  const { data } = useLive(),
    [dismissed, setDismissed] = useState<string[]>([]);
  const issue = data?.incidents.find(
    (i) => i.state === "critical" && !dismissed.includes(String(i.id)),
  );
  if (!issue) return null;
  return (
    <Dialog.Root
      open
      onOpenChange={(v) => {
        if (!v) setDismissed((old) => [...old, String(issue.id)]);
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="veil" />
        <Dialog.Content className="sheet management-dialog">
          <Dialog.Title>Critical Ollama recovery failure</Dialog.Title>
          <Dialog.Description>
            {data?.fleet.find((s) => s.id === issue.server_id)?.label ??
              "Your machine"}
            : {display(issue.outcome)}. Check the machine locally, restore the
            managed runtime and Connector, then request manual health
            verification in Notifications. Dismissal does not resolve the
            incident.
          </Dialog.Description>
          <Dialog.Close asChild>
            <Button>Dismiss for this session</Button>
          </Dialog.Close>
          <Dialog.Close asChild>
            <Button asChild variant="outline">
              <Link to="/console/notifications">View incident</Link>
            </Button>
          </Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
