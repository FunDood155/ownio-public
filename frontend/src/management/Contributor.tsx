import { useEffect, useRef, useState } from "react";
import { Plus, Server } from "lucide-react";
import {
  Exact,
  Fact,
  ManagedState,
  human,
  utcStamp,
  parameterCount,
  bytes,
  shortRef,
} from "./presentation";
import { Link, useParams } from "react-router-dom";
import { useSession } from "../app/session";
import { ok } from "../api/client";
import { Button } from "../components/ui/Button";
import { Field } from "../components/Forms";
import {
  contributor,
  configurations,
  enrollments,
  inventory,
  issued,
  accepted,
  record,
  display,
  type Row,
  type LiveServer,
} from "./contracts";
import { useLive } from "./live";
import {
  useAction,
  useManaged,
  QueryState,
  Confirm,
  DataTable,
  FleetActivity,
  Denied,
  LiveGate,
  LiveStatus,
} from "./ui";
import { z } from "zod";

export function Contributor() {
  const { user } = useSession(),
    { tool } = useParams();
  if (!contributor(user)) return <Denied />;
  return (
    <section className="management contributor-console">
      <header className="page-head management-head">
        <h1>
          {{
            servers: "My servers",
            "model-management": "Model management",
            performance: "Performance",
            "server-settings": "Server settings",
          }[tool ?? ""] ?? "My servers"}
        </h1>
        <LiveStatus compact />
      </header>
      <LiveGate>
        {tool === "servers" ? (
          <Servers />
        ) : tool === "model-management" ? (
          <Models />
        ) : tool === "performance" ? (
          <Performance />
        ) : tool === "server-settings" ? (
          <ServerSettings />
        ) : (
          <Denied />
        )}
      </LiveGate>
    </section>
  );
}
const ownFleet = (fleet: LiveServer[] | undefined) =>
  fleet?.filter((s) => s.own === true) ?? [];
export function ServerSummary({
  server: s,
  spectator = false,
}: {
  server: LiveServer;
  spectator?: boolean;
}) {
  return (
    <>
      <h2>{s.label}</h2>
      <p>
        {s.sharing_mode} · {s.id}
      </p>
      <dl>
        {Object.entries(s.hardware ?? {}).map(([k, v]) => (
          <div className="row" key={k}>
            <dt>{k.replaceAll("_", " ")}</dt>
            <dd>{display(v)}</dd>
          </div>
        ))}
      </dl>
      {spectator ? (
        <p>Serving models: {s.serving_models?.join(", ") || "None reported"}</p>
      ) : (
        <>
          <p>
            Approval: {display(s.approval_state)} · Provisioning:{" "}
            {display(s.provisioning_state)} · Participation: {display(s.state)}
          </p>
          <p>
            Connector:{" "}
            {s.connected === undefined
              ? "Not monitored"
              : s.connected
                ? "Online"
                : "Offline"}{" "}
            · Runtime:{" "}
            {s.runtime_status ??
              (s.connected && s.reachable ? "Reachable" : "Unknown")}{" "}
            ·{" "}
            {s.assigned
              ? "Assigned"
              : s.idle
                ? "Idle"
                : "Readiness not confirmed"}
          </p>
          {s.connected === false && (
            <p>
              Start the Connector locally before sending runtime commands. The
              website cannot wake a machine.
            </p>
          )}
          <DataTable
            rows={s.inventory ?? []}
            columns={[
              ["model_id", "Model"],
              ["loaded", "Loaded"],
              ["ready", "Ready"],
              ["available", "Available"],
            ]}
            empty="No monitored model inventory reported."
          />
        </>
      )}
    </>
  );
}
function MachineOverview({
  server: s,
  details = true,
}: {
  server: LiveServer;
  details?: boolean;
}) {
  return (
    <>
      <div className="machine-heading">
        <div className="machine-icon">
          <Server size={19} />
        </div>
        <div>
          <h2>{s.label}</h2>
          <small>
            {human(s.sharing_mode)} · {shortRef(s.id)}
          </small>
        </div>
        <ManagedState
          value={
            s.connected === undefined
              ? "Not monitored"
              : s.connected
                ? "Online"
                : "Offline"
          }
        />
      </div>
      <div className="management-facts">
        <Fact label="Runtime">
          <ManagedState
            value={
              s.runtime_status ??
              (s.connected && s.reachable ? "Reachable" : "Unknown")
            }
          />
        </Fact>
        <Fact label="Assignment">
          <ManagedState
            value={s.assigned ? "Busy" : s.idle ? "Idle" : "Unknown"}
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
        <Fact label="Models">
          {s.inventory === undefined
            ? "Not monitored"
            : s.inventory.length + " configurations"}
        </Fact>
      </div>
      {s.connected === false && (
        <small>
          Connector offline. Start it locally; this website cannot wake a
          machine.
        </small>
      )}
      {details && (
        <details className="machine-details">
          <summary>Machine details & inventory</summary>
          <Fact label="Machine ID">
            <Exact value={s.id} label="machine ID" />
          </Fact>
          <dl className="management-detail-grid">
            {Object.entries(s.hardware ?? {}).map(([k, v]) => (
              <div key={k}>
                <dt>{human(k)}</dt>
                <dd>{display(v)}</dd>
              </div>
            ))}
          </dl>
          {!s.hardware && <p>Hardware details unavailable.</p>}
          {s.inventory === undefined ? (
            <p>Inventory not monitored.</p>
          ) : s.inventory.length === 0 ? (
            <p>No monitored model inventory reported.</p>
          ) : (
            <div className="inventory-details">
              {s.inventory.map((i, index) => (
                <div
                  key={
                    String(i.configuration_id ?? i.runtime_tag ?? index) + index
                  }
                  className="inventory-detail"
                >
                  <strong>{display(i.model_id ?? i.runtime_tag)}</strong>
                  <small>
                    {i.configuration_id
                      ? "Configuration " + shortRef(String(i.configuration_id))
                      : "Unconfigured runtime tag"}
                  </small>
                  <div className="tools wrap-tools">
                    <span>Loaded: {display(i.loaded)}</span>
                    <span>Ready: {display(i.ready)}</span>
                    <span>Available: {display(i.available)}</span>
                  </div>
                  <details>
                    <summary>Exact configuration / runtime</summary>
                    <Exact
                      label="configuration ID"
                      value={i.configuration_id}
                    />
                    {i.runtime_tag != null && (
                      <Exact label="runtime tag" value={i.runtime_tag} />
                    )}
                  </details>
                </div>
              ))}
            </div>
          )}
        </details>
      )}
    </>
  );
}
function RegistryActions({ server: s }: { server: LiveServer }) {
  const a = useAction();
  const [credential, setCredential] = useState<string>();
  const [copyStatus, setCopyStatus] = useState("");
  const [expanded, setExpanded] = useState(false);
  const visible = useRef(false);
  const disclosureEpoch = useRef(0);
  useEffect(() => {
    if (s.state === "revoked") {
      disclosureEpoch.current++;
      setCredential(undefined);
      setCopyStatus("");
    }
  }, [s.state]);
  const operations =
    s.approval_state === "approved" && s.provisioning_state !== "ready"
      ? ["provision", "reconcile"]
      : s.state !== "revoked"
        ? ["rotate", "revoke", "deregister"]
        : [];
  return (
    <details
      className="machine-actions"
      open={expanded}
      onToggle={(e) => {
        const open = e.currentTarget.open;
        visible.current = open;
        setExpanded(open);
        if (!open) {
          disclosureEpoch.current++;
          setCredential(undefined);
          setCopyStatus("");
        }
      }}
    >
      <summary>Registration actions</summary>
      <div className="tools wrap-tools">
        {operations.map((operation) => (
          <Confirm
            key={operation}
            label={human(operation)}
            target={s.id + operation}
            description={`${human(operation)} registration for ${s.label} (${s.id}). Existing assignments and credentials may be fenced; local model files are not deleted. Acceptance is not verified completion.`}
            disabled={a.locked}
            action={() => {
              const epoch = disclosureEpoch.current;
              setCredential(undefined);
              setCopyStatus("");
              void a.call(
                "registry",
                record,
                { server: s.id, operation },
                (r) => {
                  if (
                    visible.current &&
                    disclosureEpoch.current === epoch &&
                    ["rotate", "provision"].includes(operation) &&
                    typeof r.secret === "string"
                  )
                    setCredential(r.secret);
                },
              );
            }}
          />
        ))}
      </div>
      {!operations.length && <p>No registration actions available.</p>}
      {credential && (
        <div className="credential-reveal panel">
          <h3>One-time server credential</h3>
          <p>
            Use only on the enrolled machine. This credential cannot be
            retrieved again.
          </p>
          <code className="break-word">{credential}</code>
          <div className="tools wrap-tools">
            <Button
              variant="outline"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(credential);
                  setCopyStatus("Copied.");
                } catch {
                  setCopyStatus("Copy failed; select the credential manually.");
                }
              }}
            >
              Copy credential
            </Button>
            <Button
              onClick={() => {
                setCredential(undefined);
                setCopyStatus("");
              }}
            >
              Hide permanently
            </Button>
          </div>
          {copyStatus && <p role="status">{copyStatus}</p>}
        </div>
      )}
      {a.status}
    </details>
  );
}
function Servers() {
  const { user } = useSession(),
    { data } = useLive(),
    a = useAction();
  const [secret, setSecret] = useState<z.infer<typeof issued>>();
  const [enrollOpen, setEnrollOpen] = useState(false);
  const enrollVisible = useRef(false);
  const enrollmentEpoch = useRef(0);
  const [copyStatus, setCopyStatus] = useState("");
  const machines = ownFleet(data?.fleet);
  const q = useManaged("enrollment-status", enrollments);
  useEffect(() => {
    if (!secret?.expires_at) return;
    const t = setTimeout(
      () => setSecret(undefined),
      Math.max(0, Date.parse(secret.expires_at) - Date.now()),
    );
    return () => clearTimeout(t);
  }, [secret]);
  return (
    <>
      <div className="management-section-head">
        <div>
          <h2>Registered machines</h2>
          <small>{machines.length} enrolled</small>
        </div>
        <Button
          onClick={() => {
            const open = !enrollOpen;
            enrollVisible.current = open;
            setEnrollOpen(open);
            if (!open) {
              enrollmentEpoch.current++;
              setSecret(undefined);
              setCopyStatus("");
            }
          }}
          aria-expanded={enrollOpen}
          aria-controls="enrollment-form"
        >
          <Plus size={16} />{" "}
          {enrollOpen ? "Close enrollment" : "Enroll machine"}
        </Button>
      </div>
      <div className="machine-grid">
        {machines.map((s) => (
          <article className="panel machine-card" key={s.id}>
            <MachineOverview server={s} />
            <RegistryActions server={s} />
          </article>
        ))}
      </div>
      {!machines.length && (
        <div className="panel empty-management">
          No enrolled machines. Enroll a machine to begin individual approval.
        </div>
      )}
      {enrollOpen && (
        <article id="enrollment-form" className="panel enrollment-form">
          <h2>Enroll another machine</h2>
          <p>
            Every machine requires individual approval. Enrollment tokens are
            one-time credentials and expire after 15 minutes. Do not share or
            store them.
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const label = String(
                new FormData(e.currentTarget).get("label") ?? "",
              );
              const epoch = enrollmentEpoch.current;
              setSecret(undefined);
              setCopyStatus("");
              void a.call(
                "enroll-issue",
                issued,
                { label },
                (value) => {
                  if (
                    enrollVisible.current &&
                    enrollmentEpoch.current === epoch
                  )
                    setSecret(value);
                },
                "Enrollment credential issued.",
              );
            }}
          >
            <Field
              label="Machine name"
              name="label"
              maxLength={48}
              pattern="[A-Za-z0-9 ._\\-]{1,48}"
            />
            <Button disabled={a.locked}>Issue enrollment credential</Button>
          </form>
          {secret && (
            <div className="panel">
              <p>
                Enrollment {secret.id} · Expires{" "}
                {secret.expires_at
                  ? utcStamp(secret.expires_at)
                  : "See enrollment status"}
              </p>
              <code className="break-word">{secret.token}</code>
              <div className="tools">
                <Button
                  variant="outline"
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(secret.token);
                      setCopyStatus("Copied.");
                    } catch {
                      setCopyStatus(
                        "Copy failed; select the credential manually.",
                      );
                    }
                  }}
                >
                  Copy credential
                </Button>
                <Button
                  onClick={() => {
                    setSecret(undefined);
                    setCopyStatus("");
                  }}
                >
                  Hide permanently
                </Button>
              </div>
              {copyStatus && <p role="status">{copyStatus}</p>}
            </div>
          )}
          <details>
            <summary>Local setup and service guidance</summary>
            <p>
              Install the approved Connector and Ollama on your own Linux or
              Windows machine. Use the Central HTTPS/WSS URL and its verified
              certificate, not a public Ollama port. Enter the one-time
              credential locally, submit your hardware details and intended
              model tags, then wait for approval and provisioning. Follow the
              repository's Connector setup commands and service instructions; no
              native service is installed from this page.
            </p>
            <p>
              Enter the credential only at the hidden local prompt. Substitute
              real verified paths and intended tags.
            </p>
            <pre className="management-command">{`python -m connector register-machine --endpoint "wss://<central>:<port>/connector" --ca "<ca-file>" --fingerprint "<sha256>" --models <runtime-tag>`}</pre>
            <p>
              After Owner approval and provisioning, use the separately issued
              server credential at the local enrollment prompt.
            </p>
            <pre className="management-command">{`python -m connector enroll --endpoint "wss://<central>:<port>/connector" --ca "<ca-file>" --fingerprint "<sha256>" --models <approved-model-alias>
python -m connector serve-policy`}</pre>
            <p>
              Optional managed setup: use Linux systemd user service or Windows
              same-user logon task, not root/system service. Only run on your
              own enrolled machine.
            </p>
            <pre className="management-command">{`python -m connector local-setup --ollama "<absolute-executable>" --model-dir "<absolute-model-directory>" --consent
python -m connector service install --confirm
python -m connector service status
python -m connector service start --confirm
python -m connector service enable --confirm`}</pre>
            <p>
              Enable is a separate local autostart choice; the website never
              installs or starts the Connector itself.
            </p>
          </details>
        </article>
      )}
      <h2 className="management-section-title">Enrollment progress</h2>
      <QueryState query={q}>
        {q.isFetching ? (
          <p role="status">Checking enrollment records…</p>
        ) : (
          q.data && (
            <>
              {!q.data.filter((e) => e.account === user.id).length && (
                <div className="panel empty-management">
                  No enrollment records reported.
                </div>
              )}
              {q.data.filter((e) => e.account === user.id).length > 0 &&
                !q.data.some(
                  (e) =>
                    e.account === user.id &&
                    [
                      "issued",
                      "registered",
                      "approved",
                      "provisioning",
                    ].includes(e.state) &&
                    !(
                      e.state === "issued" &&
                      Date.parse(e.expires_at) < Date.now()
                    ),
                ) && <p>No pending enrollments.</p>}
              <div className="management-list">
                {q.data
                  .filter((e) => e.account === user.id)
                  .map((e) => (
                    <article key={e.id} className="panel enrollment-row">
                      <div>
                        <strong>{e.label}</strong>
                        <small>Expires {utcStamp(e.expires_at)}</small>
                        <details>
                          <summary>Enrollment ID</summary>
                          <Exact value={e.id} label="enrollment ID" />
                          <small>Issued {utcStamp(e.issued_at)}</small>
                        </details>
                      </div>
                      <ManagedState
                        value={
                          e.state === "issued" &&
                          Date.parse(e.expires_at) < Date.now()
                            ? "Expired"
                            : e.state
                        }
                      />
                      {[
                        "issued",
                        "registered",
                        "approved",
                        "provisioning",
                      ].includes(e.state) && (
                        <Confirm
                          label="Cancel enrollment"
                          target={e.id}
                          description={`Cancel enrollment ${e.id} for ${e.label} and fence associated registration.`}
                          disabled={a.locked}
                          action={() =>
                            void a.call(
                              "enroll-cancel",
                              ok,
                              { id: e.id },
                              () => {
                                setSecret(undefined);
                                setCopyStatus("");
                              },
                            )
                          }
                        />
                      )}
                    </article>
                  ))}
              </div>
            </>
          )
        )}
      </QueryState>
      {a.status}
    </>
  );
}
export function ConfigurationForm({ personal }: { personal: boolean }) {
  const a = useAction();
  return (
    <details className="panel">
      <summary>
        Register {personal ? "personal" : "global"} model configuration
      </summary>
      <p>
        Use only verified artifact metadata. Registering a configuration does
        not download, enable or publish it.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          const d = new FormData(e.currentTarget),
            v = Object.fromEntries(d),
            thinking = d.has("supports_thinking");
          void a.call("model-create", ok, {
            personal,
            alias: v.alias,
            artifact_digest: v.artifact_digest,
            runtime_tag: v.runtime_tag,
            model_version: v.model_version,
            quantization: v.quantization,
            parameter_count: Number(v.parameter_count),
            supports_thinking: thinking,
            context_limit: Number(v.context_limit),
            output_limit: Number(v.output_limit),
            license_identifier: v.license_identifier,
            license_reference: v.license_reference,
            capabilities: [
              "chat",
              ...(thinking ? ["thinking"] : []),
              ...(d.has("streaming") ? ["streaming"] : []),
            ],
          });
        }}
      >
        {[
          ["alias", "Model alias"],
          ["runtime_tag", "Exact runtime tag"],
          ["artifact_digest", "Verified sha256 digest"],
          ["model_version", "Model version"],
          ["quantization", "Quantization"],
          ["license_identifier", "License identifier"],
          ["license_reference", "HTTPS license reference"],
        ].map(([name, label]) => (
          <Field
            key={name}
            name={name}
            label={label}
            maxLength={name === "license_reference" ? 512 : 256}
          />
        ))}
        {[
          ["parameter_count", "Parameter count"],
          ["context_limit", "Context limit"],
          ["output_limit", "Output limit"],
        ].map(([name, label]) => (
          <Field key={name} name={name} label={label} type="number" min={1} />
        ))}
        <label className="tools">
          <input type="checkbox" name="supports_thinking" />
          Thinking supported
        </label>
        <label className="tools">
          <input type="checkbox" name="streaming" />
          Streaming supported
        </label>
        <Button disabled={a.locked}>Register configuration</Button>
      </form>
      {a.status}
    </details>
  );
}
function SelectServer({
  servers,
  selected,
  set,
  label = "Machine",
  distinguish = true,
}: {
  servers: LiveServer[];
  selected: string;
  set: (v: string) => void;
  label?: string;
  distinguish?: boolean;
}) {
  return (
    <label>
      {label}{" "}
      <select
        value={servers.some((s) => s.id === selected) ? selected : ""}
        onChange={(e) => set(e.target.value)}
      >
        <option value="">Select machine</option>
        {servers.map((s) => (
          <option key={s.id} value={s.id}>
            {s.label} ·{" "}
            {distinguish
              ? human(s.sharing_mode) +
                " · " +
                (servers.some(
                  (other) =>
                    other.id !== s.id &&
                    other.label === s.label &&
                    shortRef(other.id) === shortRef(s.id),
                )
                  ? s.id
                  : shortRef(s.id))
              : s.sharing_mode}
          </option>
        ))}
      </select>
    </label>
  );
}
function Models() {
  const { data } = useLive(),
    { user } = useSession(),
    a = useAction(),
    [selection, set] = useState(""),
    [search, filter] = useState("");
  const servers = ownFleet(data?.fleet),
    s = servers.find((s) => s.id === selection),
    q = useManaged("configurations", configurations),
    items = useManaged("inventory", inventory, { server: selection }, !!s);
  useEffect(() => {
    if (selection && !s) set("");
  }, [selection, s]);
  return (
    <>
      <div className="management-filterbar">
        <SelectServer servers={servers} selected={selection} set={set} />
        <label>
          Search registered configurations{" "}
          <input
            type="search"
            placeholder="Model alias or runtime tag"
            value={search}
            onChange={(e) => filter(e.target.value)}
          />
        </label>
      </div>
      {s ? (
        <p className="scope-note">
          Inventory: {s.label} · {shortRef(s.id)} ·{" "}
          {s.connected === false
            ? "Connector offline"
            : items.isFetching
              ? "Checking inventory"
              : items.isError
                ? "Inventory unavailable"
                : items.data?.length
                  ? "Verified inventory records"
                  : "No inventory reported"}
        </p>
      ) : (
        <p className="scope-note">
          Select a machine to check runtime and manage its inventory.
          Configurations are visible independently.
        </p>
      )}
      <ConfigurationForm personal />
      <QueryState query={q}>
        {q.isFetching && (
          <p role="status">Checking registered configurations…</p>
        )}
        <div className="configuration-grid">
          {q.data
            ?.filter((c) =>
              `${c.model_id} ${c.runtime_tag}`
                .toLowerCase()
                .includes(search.toLowerCase()),
            )
            .map((c) => {
              const inventoryVerified =
                !!s && !!items.data && !items.isFetching && !items.isError;
              const configurationVerified = !q.isFetching && !q.isError;
              const i = inventoryVerified
                ? items.data?.find((i) => i.configuration_id === c.id)
                : undefined;
              const online =
                !!s?.connected &&
                !!s?.reachable &&
                s.runtime_status === "running" &&
                !!s.idle;
              return (
                <article className="panel configuration-card" key={c.id}>
                  <div className="configuration-heading">
                    <h2>{c.model_id}</h2>
                    <ManagedState value={c.approval_state} />
                  </div>
                  <p className="scope-note">
                    {c.private_owner
                      ? "Personal configuration"
                      : c.approval_state === "approved"
                        ? "Approved global configuration"
                        : "Global configuration"}{" "}
                    · {shortRef(c.id)}
                  </p>
                  <dl className="management-detail-grid">
                    <div>
                      <dt>Runtime tag</dt>
                      <dd>{c.runtime_tag}</dd>
                    </div>
                    <div>
                      <dt>Quantization</dt>
                      <dd>{display(c.quantization)}</dd>
                    </div>
                    <div>
                      <dt>Parameters</dt>
                      <dd>{parameterCount(c.parameter_count)}</dd>
                    </div>
                    <div>
                      <dt>License</dt>
                      <dd>{display(c.license_identifier)}</dd>
                    </div>
                  </dl>
                  <div className="management-facts">
                    <Fact label="Installed">
                      {s ? display(i?.installed) : "Not selected"}
                    </Fact>
                    <Fact label="Loaded">
                      {s ? display(i?.loaded) : "Not selected"}
                    </Fact>
                    <Fact label="Ready">
                      {s ? display(i?.ready) : "Not selected"}
                    </Fact>
                    <Fact label="Available">
                      {s
                        ? display(
                            s.inventory?.find(
                              (v) => v.configuration_id === c.id,
                            )?.available,
                          )
                        : "Not selected"}
                    </Fact>
                    <Fact label="Personal routing preference">
                      {display(i?.personal_enabled)}
                    </Fact>
                    <Fact label="Shared preference">
                      {display(i?.share_preference)}
                    </Fact>
                  </div>
                  <details>
                    <summary>Configuration details</summary>
                    <Fact label="Exact runtime tag">
                      <Exact value={c.runtime_tag} label="runtime tag" />
                    </Fact>
                    <Fact label="Exact configuration ID">
                      <Exact value={c.id} label="configuration ID" />
                    </Fact>
                    <Fact label="Artifact digest">
                      <Exact
                        value={c.artifact_digest}
                        label="artifact digest"
                      />
                    </Fact>
                    <dl className="management-detail-grid">
                      <div>
                        <dt>Exact parameter count</dt>
                        <dd>{display(c.parameter_count)}</dd>
                      </div>
                      <div>
                        <dt>Version</dt>
                        <dd>{display(c.model_version)}</dd>
                      </div>
                      <div>
                        <dt>Context limit</dt>
                        <dd>{display(c.context_limit)}</dd>
                      </div>
                      <div>
                        <dt>Output limit</dt>
                        <dd>{display(c.output_limit)}</dd>
                      </div>
                      <div>
                        <dt>Capabilities</dt>
                        <dd>{c.capabilities.join(", ") || "None reported"}</dd>
                      </div>
                      <div>
                        <dt>Publication eligible</dt>
                        <dd>{display(c.publication_eligible)}</dd>
                      </div>
                      <div>
                        <dt>License reference</dt>
                        <dd>{display(c.license_reference)}</dd>
                      </div>
                    </dl>
                  </details>
                  {s && (
                    <details className="configuration-actions" key={s.id}>
                      <summary>Manage on {s.label}</summary>
                      <div className="tools wrap-tools">
                        <Confirm
                          label={
                            i?.personal_enabled
                              ? "Disable personal"
                              : "Enable personal"
                          }
                          description={`Change personal routing preference for ${c.model_id} (${c.id}) on ${s.label} (${s.id}) only.`}
                          target={s.id + c.id + String(i?.personal_enabled)}
                          disabled={
                            a.locked ||
                            !inventoryVerified ||
                            !configurationVerified
                          }
                          action={() =>
                            void a.call("model-policy", ok, {
                              server: s.id,
                              configuration: c.id,
                              personal: !i?.personal_enabled,
                              shared: i?.share_preference ?? false,
                            })
                          }
                        />
                        {!c.private_owner &&
                          c.approval_state === "approved" && (
                            <Confirm
                              label={
                                i?.share_preference
                                  ? "Remove shared preference"
                                  : "Enable shared preference"
                              }
                              description={`Only approved global configuration ${c.model_id} (${c.id}) on ${s.label} (${s.id}) may receive Shared preference. Effective availability depends on mode and readiness.`}
                              target={s.id + c.id + String(i?.share_preference)}
                              disabled={
                                a.locked ||
                                !inventoryVerified ||
                                !configurationVerified
                              }
                              action={() =>
                                void a.call("model-policy", ok, {
                                  server: s.id,
                                  configuration: c.id,
                                  personal: i?.personal_enabled ?? false,
                                  shared: !i?.share_preference,
                                })
                              }
                            />
                          )}{" "}
                        {i?.installed &&
                          ["load", "unload", "delete"].map((operation) => (
                            <OperationButton
                              key={operation}
                              server={s}
                              operation={"model." + operation}
                              configuration={c.id}
                              runtimeTag={c.runtime_tag}
                              digest={c.artifact_digest}
                              disabled={
                                !inventoryVerified ||
                                !configurationVerified ||
                                !online ||
                                (operation === "load" && i.loaded === true) ||
                                (operation === "unload" && i.loaded === false)
                              }
                              description={
                                operation === "delete"
                                  ? `Permanently delete local artifact ${c.runtime_tag} (${c.artifact_digest}) only after authoritative active-use checks.`
                                  : operation === "unload"
                                    ? "Unload from memory without deleting the local model files."
                                    : "Load this exact verified configuration into the runtime."
                              }
                            />
                          ))}
                      </div>
                    </details>
                  )}
                  {c.private_owner === user.id && (
                    <Confirm
                      label="Request shared approval"
                      target={c.id}
                      description={`Submit exact personal configuration ${c.model_id} (${c.id}) for independent global review. It remains personal until approved.`}
                      disabled={a.locked || !configurationVerified}
                      action={() =>
                        void a.call("model-submit", ok, { id: c.id })
                      }
                    />
                  )}
                </article>
              );
            })}
        </div>
        {!q.isFetching &&
          q.data &&
          !q.data.some((c) =>
            `${c.model_id} ${c.runtime_tag}`
              .toLowerCase()
              .includes(search.toLowerCase()),
          ) && <p>No matching registered configurations.</p>}
      </QueryState>
      {s && (
        <>
          <article className="panel">
            <h2>Unconfigured runtime inventory</h2>
            <QueryState query={items}>
              {items.isFetching ? (
                <p>Checking inventory…</p>
              ) : (
                <DataTable
                  rows={(items.data ?? []).filter((i) => !i.configuration_id)}
                  columns={[
                    ["runtime_tag", "Unconfigured installed tag"],
                    ["installed", "Installed"],
                    ["loaded", "Loaded"],
                  ]}
                  empty="No unconfigured installed runtime tags reported."
                />
              )}
            </QueryState>
          </article>
          <Download key={s.id} server={s} />
        </>
      )}
      {a.status}
      <Operations />
    </>
  );
}
const emptyOp = {
  configuration: null,
  job: null,
  runtime_tag: null,
  artifact_digest: null,
  expected_bytes: null,
};
function OperationButton({
  server,
  operation,
  configuration,
  runtimeTag,
  digest,
  job,
  disabled,
  description,
}: {
  server: LiveServer;
  operation: string;
  configuration?: string;
  runtimeTag?: string;
  digest?: string;
  job?: string;
  disabled?: boolean;
  description: string;
}) {
  const a = useAction(),
    [id, set] = useState("");
  const { data } = useLive();
  const prior = data?.operations.find((r) => r.id === id);
  const pending = data?.operations.some(
    (r) => r.server_id === server.id && !r.ended_at,
  );
  return (
    <div>
      <Confirm
        label={operation.replace(".", " ")}
        description={`${description} Target: ${server.label} (${server.id}).${configuration ? " Configuration: " + configuration : ""} Acceptance is not verified completion.`}
        target={JSON.stringify([
          server.id,
          operation,
          configuration,
          runtimeTag,
          digest,
          job,
        ])}
        disabled={
          disabled ||
          a.locked ||
          (!!id && !prior?.ended_at) ||
          (operation !== "inference.cancel" && pending)
        }
        action={() => {
          const id = crypto.randomUUID();
          set(id);
          void a.call("operation-submit", accepted, {
            ...emptyOp,
            id,
            server: server.id,
            operation,
            configuration: configuration ?? null,
            runtime_tag: runtimeTag ?? null,
            artifact_digest: digest ?? null,
            job: job ?? null,
            confirmed: true,
          });
        }}
      />
      {id && (
        <>
          <details>
            <summary>Operation {shortRef(id)}</summary>
            <Exact value={id} label="operation ID" />
            <StatusLookup id={id} />
          </details>
        </>
      )}
      {a.status}
    </div>
  );
}
function StatusLookup({ id }: { id: string }) {
  const a = useAction(),
    [status, set] = useState<Row>();
  return (
    <>
      <Button
        variant="outline"
        disabled={a.locked}
        onClick={() =>
          void a.call(
            "operation-status",
            record,
            { id },
            set,
            "Status checked. No action was replayed.",
          )
        }
      >
        Check operation status
      </Button>
      {status && (
        <p>
          {display(status.state)} · Verified {display(status.verified)} ·{" "}
          {display(status.failure_code)}
        </p>
      )}
      {a.status}
    </>
  );
}
function Download({ server }: { server: LiveServer }) {
  const a = useAction(),
    [tag, setTag] = useState(""),
    [size, setSize] = useState(""),
    [check, setCheck] = useState<Row>(),
    [id, setId] = useState("");
  const ready =
    server.connected &&
    server.reachable &&
    server.idle &&
    server.runtime_status === "running";
  return (
    <details className="panel">
      <summary>Download model</summary>
      <p>
        Check the artifact license and resource requirements. Enter a trusted
        exact runtime tag and independently verified expected download size in
        bytes. An estimate is not a hardware guarantee.
      </p>
      <Field
        label="Runtime tag"
        name="download-tag"
        disabled={a.locked || !!id}
        value={tag}
        onChange={(e) => {
          setTag(e.target.value);
          setCheck(undefined);
        }}
      />
      <Field
        label="Expected bytes"
        name="download-size"
        disabled={a.locked || !!id}
        type="number"
        min={1}
        value={size}
        onChange={(e) => {
          setSize(e.target.value);
          setCheck(undefined);
        }}
      />
      <Button
        disabled={
          !ready ||
          !tag ||
          !Number.isSafeInteger(Number(size)) ||
          Number(size) <= 0 ||
          a.locked ||
          !!id
        }
        onClick={() =>
          void a.call(
            "operation-preflight",
            record,
            { server: server.id, expected_bytes: Number(size) },
            setCheck,
            "Preflight received; confirm requirements before downloading.",
          )
        }
      >
        Check hardware requirements
      </Button>
      {check && (
        <>
          <p>
            Free disk: {display(check.disk_free)} bytes · Available memory:{" "}
            {display(check.memory_available)} bytes · Disk safe estimate:{" "}
            {display(check.disk_safe)} · Memory safe estimate:{" "}
            {display(check.memory_safe)}
          </p>
          <Confirm
            label="Confirm download"
            description={`Download ${tag} on ${server.label} (${server.id}); expected ${size} bytes. No publication or automatic assignment is implied.`}
            target={JSON.stringify([server.id, tag, size])}
            disabled={!ready || check.disk_safe !== true || a.locked || !!id}
            action={() => {
              const id = crypto.randomUUID();
              setId(id);
              void a.call("operation-submit", accepted, {
                ...emptyOp,
                id,
                server: server.id,
                operation: "model.download",
                runtime_tag: tag,
                expected_bytes: Number(size),
                confirmed: true,
              });
            }}
          />
        </>
      )}
      {id && (
        <>
          <Exact value={id} label="operation ID" />
          <StatusLookup id={id} />
        </>
      )}{" "}
      {a.status}
    </details>
  );
}
function OperationProgress({ value }: { value: unknown }) {
  if (!value || typeof value !== "object" || Array.isArray(value))
    return <p>Reported progress: {display(value)}</p>;
  const r = value as Row;
  return (
    <>
      <p>
        Reported progress: {human(r.phase)}
        {typeof r.completed_bytes === "number" &&
        typeof r.total_bytes === "number"
          ? " · " + bytes(r.completed_bytes) + " / " + bytes(r.total_bytes)
          : ""}
      </p>
      <details>
        <summary>Exact progress</summary>
        <p>{display(value)}</p>
      </details>
    </>
  );
}
function Operations() {
  const { data } = useLive(),
    a = useAction(),
    [lookup, setLookup] = useState("");
  const fleet = ownFleet(data?.fleet);
  const operations = data?.operations ?? [];
  return (
    <article className="panel operation-panel">
      <div className="management-section-head">
        <h2>Management operations</h2>
      </div>
      <p className="scope-note">
        Delivery or acknowledgement is not success. Reconcile uncertain
        operations; never replay them.
      </p>
      {!operations.length && <p>No current management operation records.</p>}
      {operations.map((r) => {
        const server = fleet.find((s) => s.id === r.server_id);
        return (
          <div key={String(r.id)} className="management-operation">
            <div className="operation-summary">
              <div>
                <strong>{human(r.operation)}</strong>
                <small>
                  {server?.label ??
                    (r.server_id
                      ? shortRef(String(r.server_id))
                      : "Machine unavailable")}{" "}
                  {r.runtime_tag ? "· " + display(r.runtime_tag) : ""}
                </small>
              </div>
              <ManagedState value={r.state} />
              <span>Verified: {display(r.verified)}</span>
            </div>
            {r.progress != null && <OperationProgress value={r.progress} />}
            {r.failure_code != null && (
              <p role="status">Failure: {display(r.failure_code)}</p>
            )}
            <details>
              <summary>Operation details & exact target</summary>
              <Fact label="Operation ID">
                <Exact value={r.id} label="operation ID" />
              </Fact>
              <Fact label="Machine ID">
                <Exact value={r.server_id} label="machine ID" />
              </Fact>
              {r.configuration_id != null && (
                <Fact label="Configuration ID">
                  <Exact value={r.configuration_id} label="configuration ID" />
                </Fact>
              )}
              {r.ended_at != null && <p>Ended {utcStamp(r.ended_at)}</p>}
            </details>
            <div className="tools wrap-tools">
              {!r.ended_at && (
                <Confirm
                  label="Request cancellation"
                  description={`Cancel exact operation ${r.id}. Dispatched work may remain nonterminal until verified.`}
                  target={String(r.id)}
                  disabled={a.locked}
                  action={() =>
                    void a.call("operation-cancel", accepted, { id: r.id })
                  }
                />
              )}
              {r.state === "uncertain" && (
                <Confirm
                  label="Reconcile operation"
                  target={String(r.id)}
                  description={`Check actual state for original operation ${r.id}; do not repeat its effect.`}
                  disabled={a.locked || !server?.connected}
                  action={() =>
                    void a.call("operation-reconcile", accepted, {
                      id: r.id,
                      confirmed: true,
                    })
                  }
                />
              )}
            </div>
          </div>
        );
      })}
      <details className="operation-lookup">
        <summary>Look up an exact operation ID</summary>
        <Field
          name="operation-lookup"
          label="Exact operation ID"
          value={lookup}
          onChange={(e) => setLookup(e.target.value)}
        />
        {lookup && <StatusLookup key={lookup} id={lookup} />}
      </details>
      {a.status}
    </article>
  );
}
function ServerSettings() {
  const { data } = useLive(),
    [selection, set] = useState("");
  const fleet = ownFleet(data?.fleet),
    s = fleet.find((s) => s.id === selection);
  useEffect(() => {
    if (selection && !s) set("");
  }, [selection, s]);
  return (
    <>
      <div className="management-filterbar">
        <SelectServer servers={fleet} selected={selection} set={set} />
      </div>
      {s ? (
        <>
          <article className="panel">
            <MachineOverview server={s} />
          </article>
          <ServerPreferences key={s.id} server={s} />
        </>
      ) : (
        <div className="panel empty-management">
          Select a machine to manage participation and runtime.
        </div>
      )}
      {data?.incidents.some(
        (i) =>
          fleet.some((s) => s.id === i.server_id) &&
          ["critical", "suppressed"].includes(String(i.state)),
      ) && (
        <article className="panel incident-panel">
          <h2>Unresolved recovery incidents</h2>
          <p>
            Restore runtime health locally.{" "}
            <Link to="/console/notifications">View and verify incidents</Link>.
          </p>
        </article>
      )}
      <Restrictions scope="contributor_server" servers={fleet} />
      <Operations />
    </>
  );
}
function ServerPreferences({ server: s }: { server: LiveServer }) {
  const a = useAction(),
    [mode, setMode] = useState(s.sharing_mode),
    [desired, setDesired] = useState(""),
    [opt, setOpt] = useState("");
  const { data } = useLive();
  const runtime = s.runtime_status;
  return (
    <div className="routine-grid">
      <article className="panel">
        <h2>Participation</h2>
        <p>
          Shared serves approved public configurations. Private stops new shared
          assignments; installed models remain. Restoring Shared does not
          publish unfamiliar private models.
        </p>
        <div className="management-form-grid">
          <label>
            Mode{" "}
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="private">Private</option>
              <option value="shared">Shared</option>
            </select>
          </label>
          <label>
            Desired participation{" "}
            <select
              value={desired}
              onChange={(e) => setDesired(e.target.value)}
            >
              <option value="">Explicitly choose</option>
              <option value="enabled">Enabled</option>
              <option value="draining">Draining</option>
              <option value="disabled">Disabled</option>
            </select>
          </label>
          <label>
            Local opt-in preference{" "}
            <select value={opt} onChange={(e) => setOpt(e.target.value)}>
              <option value="">Explicitly choose</option>
              <option value="yes">Allow participation</option>
              <option value="no">Opt out</option>
            </select>
          </label>
        </div>
        <p>
          Local Connector consent is independently enforced. No website control
          overrides local opt-out.
        </p>
        <Confirm
          label="Apply participation settings"
          target={JSON.stringify([s.id, mode, desired, opt])}
          description={`Apply ${mode}, ${desired} and ${opt === "yes" ? "opt-in" : "opt-out"} to ${s.label} (${s.id}). Active work is fenced according to backend policy.`}
          disabled={
            !desired ||
            !opt ||
            a.locked ||
            s.approval_state !== "approved" ||
            s.state === "revoked"
          }
          action={() =>
            void a.call("server-preference", ok, {
              server: s.id,
              mode,
              desired,
              local_opt_in: opt === "yes",
            })
          }
        />
        {a.status}
      </article>
      <article className="panel">
        <h2>Managed runtime</h2>
        <p>
          Runtime actions require a connected managed Connector and valid local
          consent. They do not change the local service installation.
        </p>
        {(!s.connected || !s.idle || s.provisioning_state !== "ready") && (
          <p className="scope-note">
            Runtime controls unavailable until the Connector is connected, idle
            and provisioned.
          </p>
        )}
        <div className="tools wrap-tools runtime-actions">
          {["start", "stop", "restart"].map((op) => (
            <OperationButton
              key={op}
              server={s}
              operation={"runtime." + op}
              disabled={
                !s.connected ||
                !s.idle ||
                s.provisioning_state !== "ready" ||
                (op === "start" ? runtime !== "stopped" : runtime !== "running")
              }
              description={`Request managed runtime ${op}. No arbitrary process control is available.`}
            />
          ))}
        </div>
        {!data?.requests.some(
          (r) => r.server_id === s.id && r.outcome === "running",
        ) && (
          <p className="scope-note">
            No active assigned request is identified for this machine in the
            current projection.
          </p>
        )}
        {data?.requests
          .filter((r) => r.server_id === s.id && r.outcome === "running")
          .map((r) => (
            <OperationButton
              key={String(r.id)}
              server={s}
              operation="inference.cancel"
              job={String(r.id)}
              disabled={!s.connected}
              description={`Cancel only your active assigned request ${r.id}.`}
            />
          ))}
      </article>
    </div>
  );
}
export function Restrictions({
  scope,
  servers,
}: {
  scope: "platform" | "owner_server" | "contributor_server";
  servers: LiveServer[];
}) {
  const { data } = useLive(),
    { user } = useSession(),
    a = useAction(),
    [selection, set] = useState(""),
    [kind, setKind] = useState(""),
    [restriction, setRestriction] = useState(""),
    [command, setCommand] = useState(""),
    [status, setStatus] = useState<Row>();
  const sid =
    scope === "platform" ? null : servers.find((s) => s.id === selection)?.id;
  const choices =
    scope === "platform"
      ? ["scheduling_pause", "api_lockdown", "registration_lockdown"]
      : scope === "owner_server"
        ? ["server_isolation"]
        : ["local_suspend", "runtime_stop"];
  const active =
    data?.restrictions.filter(
      (r) => r.scope === scope && (scope === "platform" || r.server_id === sid),
    ) ?? [];
  const scoped = scope !== "platform";
  const validRestriction = active.find((r) => String(r.id) === restriction);
  useEffect(() => {
    if (scope !== "platform" && selection && !sid) {
      set("");
      setRestriction("");
    }
  }, [scope, selection, sid]);
  useEffect(() => {
    if (restriction && !validRestriction) setRestriction("");
  }, [restriction, validRestriction]);
  return (
    <article className="panel emergency-panel">
      <h2>
        {scope === "platform"
          ? "Platform emergency controls"
          : "Scoped emergency controls"}
      </h2>
      <p>
        Restrictions persist independently of command completion. Release
        requires verified current health and separate confirmation. Local model
        files are preserved.
      </p>
      {scoped && (
        <>
          <p className="scope-note">
            Choose the emergency target independently. No command is submitted
            by changing this selection.
          </p>
          {data?.restrictions
            .filter(
              (r) =>
                r.scope === scope && servers.some((s) => s.id === r.server_id),
            )
            .map((r) => (
              <p className="restriction-notice" key={String(r.id)}>
                <strong>{human(r.kind)}</strong> ·{" "}
                {servers.find((s) => s.id === r.server_id)?.label} · Active{" "}
                {utcStamp(r.activated_at)}
              </p>
            ))}
        </>
      )}
      {scope !== "platform" && (
        <SelectServer
          servers={servers}
          selected={selection}
          label="Emergency machine"
          distinguish={scoped}
          set={(v) => {
            set(v);
            setRestriction("");
            if (scoped) {
              setCommand("");
              setStatus(undefined);
            }
          }}
        />
      )}
      {scoped && !sid && (
        <p>
          Select an emergency machine to activate or release its restrictions.
        </p>
      )}
      <label>
        Restriction{" "}
        <select
          value={kind}
          disabled={scoped && !sid}
          onChange={(e) => setKind(e.target.value)}
        >
          <option value="">Select restriction</option>
          {choices.map((k) => (
            <option key={k} value={k}>
              {scoped ? human(k) : k}
            </option>
          ))}
        </select>
      </label>
      <Confirm
        label="Activate restriction"
        target={JSON.stringify([scope, sid, kind])}
        description={`Activate ${kind} for ${sid ?? "the entire platform"}. This fences matching work until an authorized evidence-based release.`}
        disabled={!kind || sid === undefined || a.locked}
        action={() =>
          void a.call("restriction-activate", accepted, {
            id: crypto.randomUUID(),
            scope,
            server: sid,
            kind,
            confirmed: true,
          })
        }
      />
      {active.map((r) => (
        <div className="management-operation" key={String(r.id)}>
          <p>
            {scoped ? human(r.kind) : display(r.kind)} · Active since{" "}
            {scoped ? utcStamp(r.activated_at) : display(r.activated_at)} ·
            Health verified{" "}
            {scoped
              ? utcStamp(r.health_verified_at)
              : display(r.health_verified_at)}
          </p>
          <details>
            <summary>Restriction ID</summary>
            <Exact value={r.id} label="restriction ID" />
          </details>
          <Confirm
            label="Verify restriction health"
            target={String(r.id)}
            description={`Ask Central to attest current authorized health for restriction ${r.id}; no condition is automatically cleared.`}
            disabled={a.locked}
            action={() =>
              void a.call("restriction-health", record, { id: r.id })
            }
          />
          <Confirm
            label="Release restriction"
            target={String(r.id)}
            description={`Release exact restriction ${r.id} only after the server validates recent health evidence. Other restrictions remain.`}
            disabled={a.locked || !r.health_verified_at}
            action={() =>
              void a.call("restriction-release", accepted, {
                id: r.id,
                confirmed: true,
              })
            }
          />
        </div>
      ))}
      {(!scoped || !!sid) && (
        <>
          <h3>Emergency command</h3>
          <label>
            Associated restriction (when required){" "}
            <select
              value={validRestriction ? restriction : ""}
              disabled={scoped && !sid}
              onChange={(e) => setRestriction(e.target.value)}
            >
              <option value="">None</option>
              {active.map((r) => (
                <option key={String(r.id)} value={String(r.id)}>
                  {display(r.kind)}
                </option>
              ))}
            </select>
          </label>
          {[
            "cancel_queued",
            "cancel_active",
            ...(scope === "contributor_server" && user.is_contributor
              ? ["runtime_stop"]
              : []),
          ].map((k) => (
            <Confirm
              key={k}
              label={k.replaceAll("_", " ")}
              target={JSON.stringify([scope, sid, k, restriction])}
              description={`Submit exact ${k} for ${sid ?? "platform"}. Execution is independently authorized and confirmed, not assumed successful.`}
              disabled={
                a.locked ||
                sid === undefined ||
                (k === "runtime_stop" &&
                  (!validRestriction ||
                    validRestriction.kind !== "runtime_stop" ||
                    !servers.find((s) => s.id === sid)?.connected))
              }
              action={() => {
                const id = crypto.randomUUID();
                setCommand(id);
                setStatus(undefined);
                void a.call("emergency-submit", accepted, {
                  id,
                  scope,
                  server: sid,
                  kind: k,
                  restriction: validRestriction ? restriction : null,
                  confirmed: true,
                });
              }}
            />
          ))}
        </>
      )}
      <details
        className="emergency-lookup"
        {...(command ? { open: true } : {})}
      >
        <summary>Emergency command status lookup</summary>
        <Field
          label="Emergency command ID"
          name={"emergency-" + scope}
          value={command}
          onChange={(e) => {
            setCommand(e.target.value);
            setStatus(undefined);
          }}
        />
        <Button
          disabled={!command || a.locked}
          variant="outline"
          onClick={() =>
            void a.call(
              "emergency-status",
              record,
              { id: command },
              setStatus,
              "Command status checked.",
            )
          }
        >
          Check status
        </Button>
        {status && (
          <p>
            {display(status.state)} · Verified {display(status.verified_at)} ·
            Targets {display(status.targets)}
          </p>
        )}
      </details>
      {a.status}
    </article>
  );
}
function ResourceMetrics({ server: s }: { server: LiveServer }) {
  const r = s.resources;
  if (!r)
    return <p>Resource samples unavailable — not sampled or not reported.</p>;
  if (
    r.stale !== false ||
    !s.connected ||
    (typeof r.age_s === "number" && r.age_s > 30)
  )
    return (
      <p>Resource samples stale or unverified. Previous values are hidden.</p>
    );
  const sample =
    typeof r.sampled_at === "number" &&
    Number.isFinite(r.sampled_at) &&
    Math.abs(r.sampled_at) < 8.64e12
      ? utcStamp(new Date(r.sampled_at * 1000).toISOString())
      : "Unavailable";
  const validPercent =
    typeof r.cpu_percent === "number" &&
    r.cpu_percent >= 0 &&
    r.cpu_percent <= 100;
  return (
    <>
      <div className="resource-grid">
        <Fact label="CPU usage">
          {validPercent ? display(r.cpu_percent) + "%" : "Unavailable"}
        </Fact>
        <Fact label="Memory used / total">
          {bytes(r.ram_used)} / {bytes(r.ram_total)}
        </Fact>
        <Fact label="Disk used / total">
          {bytes(r.disk_used)} / {bytes(r.disk_total)}
        </Fact>
        <Fact label="Logical CPUs">{display(r.cpu_count)}</Fact>
      </div>
      <small>
        Sample time {sample} · Reported age:{" "}
        {typeof r.age_s === "number" ? r.age_s + " s" : "Unavailable"}
      </small>
      <details>
        <summary>Exact resource values</summary>
        <dl className="management-detail-grid">
          {Object.entries(r)
            .filter(([k]) => k !== "stale")
            .map(([k, v]) => (
              <div key={k}>
                <dt>{human(k)}</dt>
                <dd>
                  {display(v)}
                  {[
                    "ram_total",
                    "ram_used",
                    "disk_total",
                    "disk_used",
                  ].includes(k) && v != null
                    ? " bytes"
                    : ""}
                </dd>
              </div>
            ))}
        </dl>
      </details>
    </>
  );
}
function Performance() {
  const { data } = useLive();
  const [selection, set] = useState("");
  const machines = ownFleet(data?.fleet),
    s = machines.find((s) => s.id === selection);
  useEffect(() => {
    if (selection && !s) set("");
  }, [selection, s]);
  return (
    <>
      <div className="management-filterbar">
        <SelectServer servers={machines} selected={selection} set={set} />
      </div>
      {!machines.length ? (
        <div className="panel empty-management">No machines enrolled.</div>
      ) : !s ? (
        <div className="panel empty-management">
          Select a machine to view its resource samples and activity.
        </div>
      ) : (
        <>
          <article className="panel">
            <MachineOverview server={s} />
          </article>
          <article className="panel">
            <h2>Hardware telemetry</h2>
            <ResourceMetrics server={s} />
          </article>
          <article className="panel activity-panel">
            <h2>Own machine activity</h2>
            <FleetActivity key={s.id} view="own" server={s.id} />
          </article>
        </>
      )}
    </>
  );
}
