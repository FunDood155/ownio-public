> **Reference note:** Historical multi-user managed-mode runbook; V7 schema, role boundaries and recovery procedures supersede earlier V2 instructions. See [current operations](../docs/operations.md).

# Phase 05 · Private multi-user Central

> **Historical guide:** This document predates the current Phase 07 V3 managed application. For exact V7 startup, restricted roles, migration prerequisites and local acceptance, use the Task 020 runbook (private implementation history retained). Do not execute legacy V2 operational or migration commands against V3.

Use one Windows Desktop Central, one Ubuntu laptop Connector and separate
loopback clients on the desktop. The Windows laptop installation is an
alternative boot of the same hardware. Leave it off. No public listener,
SSH change, tunnel, new firewall rule, desktop Ollama or model download.
Trust only reviewed machines. Each inference host necessarily sees the request
and generated text in memory. Ownio cannot control a malicious host or its logs.

## 1 · Desktop, PowerShell 7, repo root

Stop the previous Central and Connector when idle. Preserve private state,
including recovery markers, local registries and CA. Check IPs against the
existing [fleet guide](FLEET_OPERATIONS.md). Stop on drift or pending recovery.
Start with a clean worktree. Use the existing venv on a local NTFS profile.

```powershell
git fetch origin
git switch feat/006-multi-user-infrastructure
git pull --ff-only origin feat/006-multi-user-infrastructure
$p = ".\.venv-central\Scripts\python.exe"
& $p -m pip install -r central/test-requirements.txt
& $p -m pip check
& $p -m compileall -q central connector gateway playgrounds tests
& $p -m pytest -q -rs -o asyncio_default_fixture_loop_scope=function tests/playgrounds tests/phase03 tests/phase04 tests/phase05
& $p -m central.admin server list
& $p -m central.admin key list
```

Use the Ubuntu full suite for the original POSIX permission checks. The new
PostgreSQL fixtures skip unless explicitly enabled. To reproduce DB tests,
use a **fresh disposable PostgreSQL cluster only** on 127.0.0.1, with a
cluster administrator and an empty database named ownio_test. No port
forwarding or shared roles. These tests create a cluster role, migrate twice,
truncate fixture data and change timestamps. Never target an existing service.
With local PostgreSQL tools and an isolated cluster already running, use its
actual test port and local test administrator. Supply credentials through a
protected local password file or hidden prompt, never command arguments.

```powershell
createdb -h 127.0.0.1 -p 55467 -U postgres ownio_test
$env:OWNIO_TEST_DATABASE = 'host=127.0.0.1 port=55467 user=postgres dbname=ownio_test'
& $p -m pytest -q -rs -o asyncio_default_fixture_loop_scope=function tests/phase05
Remove-Item Env:OWNIO_TEST_DATABASE
```

Dispose of that test cluster. Check the race, role, priority, quota rollover,
outage, cancellation and TLS mock tests before any physical inference. The
mock servers handle concurrent users without loading real models.

## 2 · Dedicated database, owner only, separate authorization required

No cloud setup is automatic. Confirm a free slot and an empty dedicated Ownio
project yourself. Leave other projects alone. Review [v1](managed/migrations/001_core.sql), [v2](managed/migrations/002_console.sql) and the [upgrade runbook](CONSOLE_UPGRADE.md).
Take a protected schema/data and role backup before changes, verify a restore
in isolation and keep credentials out of backups of application files. Use
the project's Connect information for a direct PostgreSQL endpoint or a
session pooler with stable backend sessions and advisory locks. Verify
available connections (five for Central plus operator headroom). Transaction
pooling is incompatible. Use the provider's matching host, user, database,
port and CA file. Set libpq sslmode=verify-full and sslrootcert to the CA path.
Use a private, single-line libpq connection string including host and dbname.
Do not use a Supabase API key. Keep the ownio schema outside exposed schemas,
disable unused Data API access and avoid SQL parameter logging.

In the private PowerShell terminal only, with Central stopped, enter the
migration administrator connection in the hidden prompt. Confirm the intended
project and database first. Stop on any failed command.

```powershell
$env:OWNIO_MIGRATION_URL = Read-Host 'Migration connection' -MaskInput
try { & $p -m central.managed migrate } finally { Remove-Item Env:OWNIO_MIGRATION_URL }
```

The migration is transactional and tracks versions 1 and 2. It needs permission to
create the private schema and NOLOGIN group ownio_runtime. Never reuse an
unrelated role. As database administrator in a trusted psql session, create a
dedicated login, set its unique password using the hidden psql prompt and
check effective permissions. Follow project-specific login naming for a pooler.

```sql
CREATE ROLE ownio_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT;
GRANT ownio_runtime TO ownio_app;
\password ownio_app
SELECT rolname, has_schema_privilege(rolname,'ownio','USAGE') AS access,
       has_table_privilege(rolname,'ownio.accounts','SELECT') AS can_read
FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role','ownio_app');
```

Only ownio_app in that list should have access.
No RLS-based client access.
Central is the trusted authorization boundary. The login has scoped table
grants and cannot own the schema or create roles. Protect it like an owner
credential. A compromised runtime can change account records.

## 3 · Desktop terminal A, bootstrap once

Record the approved Ubuntu server's ID and permitted models privately.
Explicitly retire Phase 04 Central test keys with
`& $p -m central.admin key revoke KEY_ID` after reviewing each ID. Managed
Central ignores all local developer keys. Standalone Phase 02 is independent.
Do not rotate the CA or working Ubuntu enrollment for this upgrade.

```powershell
$env:OWNIO_DATABASE_URL = Read-Host 'Runtime connection' -MaskInput
& $p -m central.managed check
& $p -m central.managed bootstrap
& $p -m central
```

Bootstrap prompts for the owner username and a unique password twice. The
database enforces one owner. On subsequent starts use check and central only.
Bootstrap or launching with OWNIO_DATABASE_URL leaves a managed marker in
the private Central root. Missing configuration then fails closed. Only an
unconverted installation with neither marker nor variable uses Phase 04.
Preserve this marker on restore. Never remove it to work around outages.

### Task 007 · Retry a failed bootstrap in Windows Git Bash

Use the existing repo, venv and private terminal where OWNIO_DATABASE_URL
is already set. Stop Central first. Retry only if the earlier bootstrap
failed and no owner exists. Skip migration and database setup.

```bash
git fetch origin
git switch fix/007-owner-password-policy
git pull --ff-only origin fix/007-owner-password-policy
./.venv-central/Scripts/python.exe -m central.managed check &&
./.venv-central/Scripts/python.exe -m central.managed bootstrap
```

Enter the username at the prompt, then the same password twice at the hidden
prompts. Never supply passwords in a command. If Git Bash cannot hide input,
use a native Windows terminal that supports hidden input. Expect
`Operation complete.` after each successful command. Correct only the
reported input problem. For a generic failure, check the private connection,
instance lock and whether an owner already exists before retrying.

## 4 · Desktop terminals B, C and D, independent PowerShell windows

Open fresh shells without database environment variables. From the repo root
run this in each. The helper hides password entry, retains keys in memory
by label and prints safe results. Never type secrets into the Python prompt,
inspect private variables, enable HTTP tracing or share screenshots.

```powershell
.\.venv-central\Scripts\python.exe -i -m central.managed.probe
```

B is the owner. Replace the username with the one you bootstrapped.

```python
account("login", username="ab")
owner_id = account("me")["id"]
inspect_api()
account("key-create", label="test", days=1)
```

Expect alive and database true, ready false without a server. C and D each
choose a distinct name (demoone and demotwo) and different strong passwords.

```python
name = "demoone"
account("register", username=name, display_name=name)
account("login", username=name)
```

Expect pending then invalid_credentials. B reviews both rows and approves
only known test accounts. Substitute actual UUIDs from the list.

```python
account("accounts")
account("review", id="FIRST_ACCOUNT_UUID", status="active")
account("review", id="SECOND_ACCOUNT_UUID", status="active")
account("adopt", id="UBUNTU_SERVER_ID", account=owner_id, models=["qwen3.5-2b"])
account("fleet")
```

Choose only a verified installed and locally approved 2B or 0.8B model.
Adopt once. C and D each run the following.

```python
account("login", username=name)
account("key-create", label="test", days=1)
account("keys")
account("usage")
account("accounts")
inspect_api("v1/status")
```

Both privileged calls must fail. Check the five-key cap in C with four
additional unique labels and a sixth attempt. Revoke the extras by ID.
Check cross-account history denial with the other test UUID. B can test
`account("control", field="paused", value=True)` and restore False.
Use the isolated tests for concurrency, quota exhaustion, failure and restart.

## 5 · Ubuntu laptop terminal, existing private enrollment

Verify existing private IP and listener scope, idle runtime, original one-model
and one-job limits, free memory, power and cooling per the fleet guide. Stop
if unexpected workloads, heat, recovery flags or missing model. No re-enrollment.

```bash
git fetch origin
git switch feat/006-multi-user-infrastructure
git pull --ff-only origin feat/006-multi-user-infrastructure
source .venv-connector/bin/activate
python -m pip install -r central/test-requirements.txt
python -m pip check
python -m pytest -q -rs -o asyncio_default_fixture_loop_scope=function tests
ip -brief address
ss -ltn
ollama list
ollama ps
python -m connector
```

Ollama must remain loopback only. B runs `inspect_api("v1/status")` and
checks fresh heartbeat, assigned model, resources and recovery. Confirm
desktop listeners with `Get-NetTCPConnection -State Listen -LocalPort 8000,8001`
in another PowerShell. REST is 127.0.0.1 and WSS uses the approved private IP.
In C, then D, run sequentially with the same available small model.

```python
inspect_api("v1/models")
probe("qwen3.5-2b")
account("history")
account("usage")
```

Expect content and done true, final usage where reported and distinct histories.
The probe caps output at 16. No load test. Check B's global counts, audit and
server state. Verify only metadata in ownio.requests and no new Central JSONL.
Stop the idle Connector with Ctrl+C. B checks offline readiness, then relaunch
the Connector once, verify recovery and stop it. Revoke each temporary key
with `account("key-revoke", id="KEY_UUID")`, then `account("logout")` and
`exit()` in each client. Stop Central with Ctrl+C, check clean exit and closed
listeners. Remove the runtime variable with `Remove-Item Env:OWNIO_DATABASE_URL`.

## Contract and permissions

Only the existing GET /v1/models and POST /v1/chat/completions subset supports
OpenAI-style requests. Use one Bearer developer API key (ownio_sk_ prefix).
Streaming supports stream_options.include_usage and final [DONE] on success.
GET /v1/status requires owner or delegated status permission. Per-key totals
also require usage. GET /health is public loopback liveness, database health
and aggregate readiness. No session or Connector privilege from a developer key.

Non-browser POST /account/OP accepts application/json up to 8192 bytes (32768 for
Playground), no extra fields and one Bearer account session except register and login.
Omit Origin and cookies. Use {} for empty requests. For the separate HttpOnly browser
protocol, reporting, CSV and Playground see [console contracts](CONSOLE_API.md).
Responses are JSON, no-store. Actions return ok=true unless listed. Lists
accept optional offset 0–100000 in pages of 50 except controls (one row).
Use UUIDs for all IDs. See [strict field contracts](managed/api.py).

| OP | Fields and result | Authority |
|---|---|---|
| register | display_name, username, password, confirmation → pending status | Registration enabled |
| login | username, password → session, expires_in | Active only |
| me, logout | Profile or revoke current session | Self |
| key-create, keys, key-revoke | label and optional days 1–365 → id and one-time secret, metadata list, or id to revoke | Self. Owner or keys delegate may revoke by ID within scope |
| usage, summary, history | Optional account id → limits/used/remaining with UTC reset, key/model/outcome aggregates, or detailed metadata | Self or usage |
| apply, applications, contribution | Submit application, list, or account id and approve boolean | Developer applies. contributions reviews or withdraws approval |
| accounts, review | List profiles or id and status active/rejected/suspended | accounts |
| reset | id, password, confirmation | reset |
| admin | id, enabled, permissions array | Owner only |
| quota | id, optional rpm, daily, tokens, keys. Omitted fields revert to role defaults | quotas |
| global, audit | Account/outcome aggregates or administrative events | usage |
| controls, control, model | Current flags, field registration/paused/maintenance and boolean value, or model and boolean enabled | controls |
| my-servers | Own aggregate work and live telemetry | Contributor or owner |
| adopt | Local server id, account UUID, models array | Owner only |
| fleet, assignment, server | Server rows, id and models array, or id and state enabled/draining/disabled/revoked | servers. Contributor may drain or disable own only |

Owner has all permissions. Admin starts with only the explicit list above
plus optional status and priority. No delegated governance of the owner,
peer admins or self through account changes. Developers can manage only self.
Contributor adds own-server access. Rejection is terminal. Suspension blocks
service and revokes keys/sessions. Reactivation requires fresh credentials.
Reset and admin assignment changes invalidate all affected credentials.
Verify identity privately before assisted reset. For owner recovery stop Central,
secure the Desktop and runtime login, then run `& $p -m central.managed recover-owner`.
Supply the existing owner name and new password locally. No HTTP owner reset.

Usernames are trimmed, lowercased, 3–32 characters (2 allowed at bootstrap),
ASCII letter first, then ASCII letters, digits, period, underscore or hyphen.
Reserved names are owner, ownio, root, admin, system, support, api and null.
Two-character usernames work only for the stored owner, including at login.
The ordinary minimum remains three. Before finalizing the registration UI,
decide between six and eight and how to preserve access for existing shorter
usernames, including those with three to five characters.

Display names are printable, trimmed, 1–64 characters. Local owner bootstrap
and recover-owner accept **13–128 characters**. Ordinary registration and
assisted password resets require **14–128 characters**, even when performed
by the owner. Use a unique random passphrase with at least six distinct
characters, no surrounding whitespace and no common patterns. Confirmation
must match exactly. Existing hashes and passwords need no changes. Argon2id uses 64 MiB, three iterations,
parallelism two. Login errors are generic. Process-wide rolling minute caps
are 30 login, 10 registration and 10 reset submissions. Two simultaneous
login/registration hashes. Restart clears these abuse counters. Sessions expire
in 12 hours, at most eight per account. Session and key secrets use 32 random
bytes each and separate prefixes. Only SHA-256 verifiers persist. Labels must
be 1–48 ASCII letters, digits, spaces, period, underscore or hyphen. Never put
sensitive information in labels, display names or other metadata.

Errors use error.code and a request ID. Expect 400 invalid_request, 401
invalid_credentials/invalid_session/invalid_key, 403 forbidden, 404 unknown
route/model, 409 conflict/key_limit, 413 body_too_large, 429 auth_rate,
key_busy/account_busy or quota_rpm/daily/tokens, 503 unavailable/queue_full
and 504 timeouts. Retry-After is a minimum backoff. Check usage and availability
before retry. Never automatically resubmit ambiguous or partially delivered work.

## Limits, state and recovery

| Role | Rolling minute | UTC day | Daily tokens | Active keys |
|---|---:|---:|---:|---:|
| Owner | 10 | 200 | 100000 | 5 |
| Admin | 10 | 150 | 75000 | 5 |
| Contributor | 5 | 100 | 50000 | 5 |
| Developer | 3 | 50 | 25000 | 5 |

Overrides range from one through 60, 10000, 10000000 and 20 respectively.
Lowering limits blocks new admissions or key creation without evicting existing
work or deleting credentials. One outstanding request per account across keys.
Priority ranks are owner or priority delegate 2, contributor 1, others 0.
Every 15 seconds of waiting adds one up to 2. Ties use arrival order among
compatible tickets. After 30 seconds a continuously eligible developer ties
all later arrivals. No preemption. Warm preference operates within eligible
replicas. Keep Phase 04 defaults of three waiting, 180s wait, 240s execution,
one active job and one loaded model per server. Availability is never guaranteed.

* PostgreSQL owns accounts, sessions, credentials, applications, limits,
  participation, controls, requests and audit. Local server registry owns the
  transport verifier. Enrollment alone grants nothing. The binding hashes that
  verifier again. Both must match. Server approval intersects owner assignments,
  local and Connector allowlists, capabilities, installed inventory and health.
  Revoke on both sides for retirement. For rotation, drain, verify idle, revoke,
  enroll a fresh identity per fleet guide, adopt explicitly and verify trust.
  Revocation is terminal. Never copy tokens or bypass quarantine.
* One local instance lock plus one dedicated advisory lock session protects a
  single scheduler. Pool size four, 16 waiting, 3s pool wait, 2s lock and 4s SQL
  statement timeout. Central samples durable controls and active credentials
  every second and on changes, failing closed after five seconds stale.
  Admissions serialize on the account row. A partial unique index independently
  prevents two unfinished requests. Dispatch rechecks key, account, controls,
  ownership, model and binding transactionally before sending a job.
* A request row moves from queued to running to completed, failed or cancelled.
  Count once by admission time, strictly newer than 60 seconds and from UTC
  midnight inclusive for daily limits. Midnight-spanning work stays on the
  original day. Invalid/auth failures and early capacity refusals only enter
  process counters. Post-reservation scheduler refusals are rejected and excluded.
  Each accepted retry is new. Reserve 5120 tokens even for short calls, allowing
  full 4096 context plus 1024 generation. Below this remaining balance even a
  small call is refused. This deliberately avoids tokenizer estimates. Release
  pre-dispatch tokens on cancellation or timeout. Reconcile measured input plus
  output once by request ID, retaining full charge for unknown execution usage.
  Missing measurements remain absent or null. Invalid oversized reports fail.
* Pause, maintenance and model disable block new or waiting affected work.
  Already dispatched jobs can finish. Draining removes a server from selection.
  Security revocation, disconnection or disable can interrupt active work.
  Uncertain execution isolates that machine with its local marker. Follow
  [verified-idle recovery](FLEET_OPERATIONS.md) before reuse. Other eligible
  servers remain independent. Never clear markers based on elapsed time.
* Live queues, heartbeat, telemetry and residency stay in memory. No payload
  replay. For database failures follow the Task 008 procedure below. Failed
  settlement blocks further service. Startup releases stranded queued tokens
  and marks running work interrupted with conservative charges. Do not run a
  second Central or bypass the managed marker. For rollback stop all work,
  preserve markers, restore a matched tested database and code backup in
  isolation and verify revocations before reconnecting. Never route managed
  users through an older file-only Central.
* Managed mode suppresses local request JSONL. SQL stores operational IDs,
  outcomes, sanitized codes, timestamps, counters, timing and throughput only.
  Audit records successful mutations, actor, target and allowlisted changes.
  Keep request details 30 days, audit 90 days and expired sessions one extra day.
  Run `& $p -m central.managed cleanup` daily, repeating until all three counts
  fall below 500. No active reservation is deleted. Without operator cleanup
  records remain. Aggregates cover retained rows. Protect private backups,
  rotate them under the same policy and never enable body or credential logging.

## Task 008 · Leadership and idle connection recovery

The observed dedicated PostgreSQL session disappeared after about 39 minutes
40 seconds with SQLSTATE 08006. The previous monitor used pool connections
to look for the lock. That left the dedicated TCP session idle, and Central
had no way to acquire a replacement without restarting. An idle network
timeout is plausible. The network component or policy responsible is unknown.
DNS failure after waking is a separate possible cause.

### What to expect

* Keep the existing verified direct TLS endpoint and one foreground Central.
  Preserve the private instance lock, managed marker and enrollment. No
  schema change, re-enrollment or host keepalive changes are required.
  Transaction pooling is incompatible. A session pooler must preserve backend
  identity, session settings and the application name for the whole session.
* About every 30 seconds the **dedicated connection** checks its own backend
  PID, per-connection random application name, database and granted exclusive
  advisory lock 60500431. A check never takes another lock. The regular pooled
  monitor still refreshes controls and approved server owners about once a
  second. Managed transactions verify the holder. Admission and dispatch
  check again before commit. Each check is a point-in-time observation.
* The single monitor serializes probes and reconnects with control refreshes.
  Synchronous psycopg runs in workers, compatible with Windows' default event
  loop. Per-operation socket waits are limited to 3 seconds on the holder
  and 5 seconds on pool connections. The holder uses a session-only 2.5 second
  statement timeout. A timed-out exchange closes that connection. PostgreSQL
  may take longer to see a dead socket. Connection timeout is 4 seconds per
  attempt. DNS resolution, sleep, worker scheduling and multiple round trips
  can extend total recovery and shutdown time. No guaranteed uptime.
* A failed controls query blocks serving until a successful refresh. A stale
  pool connection can be replaced independently. Control data older than
  5 seconds or a holder probe older than 35 seconds also blocks readiness.
  A lost or uncertain holder blocks admissions and dispatch. Public health
  can remain alive with database and ready false.
* Only an idle Central retries automatically. Attempts use exponential
  backoff with jitter starting at 1–2 seconds and capped at 30 seconds,
  checked on monitor ticks. A competing holder wins. Recovery uses the same
  configured database, verifies identity, schema and absence of unfinished
  requests, then rechecks the lock and reloads controls and server ownership.
  A fresh eligible Connector heartbeat is required for inference readiness.
  The Connector can independently back off and reconnect.
* Local transition messages are limited to one per state per minute.
  `pool_or_query_unavailable` indicates a read failure. `leadership_unavailable`
  includes uncertain probes. `lock_occupied` means another session holds the
  lock. `reconnect_unavailable` covers connection failures. `authority_verified`
  means database authority and controls were refreshed. Check readiness
  separately, since pause, maintenance and unavailable servers still apply.

### Manual recovery

For `operator_recovery_required`, `settlement_uncertain_operator_required`,
persistent outage or conflicting identities, stop clients. Do not retry
ambiguous requests. Check for another Central, project availability, private
network, DNS, TLS and the original endpoint. Never terminate a live backend,
unlock manually, switch to file credentials or delete a recovery marker.
If leadership was lost with work in progress, verify actual completion or
isolation on the relevant machines. Stop Connectors and Central cleanly.
Follow [verified-idle recovery](FLEET_OPERATIONS.md) for existing markers
only after confirming the affected runtime is idle. Inspect unfinished rows
read-only. Automatic recovery never reconciles them. After verifying no
competing instance or continuing work, run the existing managed check and
restart one Central. Normal startup records interruptions, releases queued
tokens and conservatively retains running reservations. Review history and
account usage before accepting new requests. Investigate repeated failures
using timestamps and state names only. Keep credentials and payloads private.

### Owner validation · Windows Desktop and Ubuntu laptop

Use the existing trusted installations and a clean worktree. Stop both
processes when idle. In each checkout run the following commands.

```bash
git fetch origin
git switch fix/008-central-database-reliability
git pull --ff-only origin fix/008-central-database-reliability
git rev-parse HEAD
```

**Windows Desktop, Git Bash A.** Use the existing private runtime environment
with OWNIO_DATABASE_URL already set and verified. No bootstrap or migration.

```bash
./.venv-central/Scripts/python.exe -m central.managed check &&
./.venv-central/Scripts/python.exe -m central
```

**Ubuntu laptop.** Confirm Ollama is idle and loopback-only. Keep the
existing CA, endpoint, model approvals and token. Use the original venv.

```bash
source .venv-connector/bin/activate
ollama ps
python -m connector
```

**Windows Desktop, Git Bash B.** Check local health at start, around minutes
35, 40, 45 and after at least 65 minutes. Keep both machines awake on stable
power without changing system settings. Leave inference idle during this run.

```bash
curl -fsS http://127.0.0.1:8000/health
```

**Independent database observer.** Using an already authorized read-only
SQL session, run these queries as separate fresh transactions. Sample twice
at least 35 seconds apart and again at the checkpoints. Do not query SQL
text, credentials or user content. Do not grant extra privileges for this test.

```sql
SELECT clock_timestamp() AS observed_at, a.pid, a.backend_start,
       a.state_change, a.application_name, l.granted
FROM pg_catalog.pg_locks l
JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'advisory' AND l.mode = 'ExclusiveLock'
  AND l.classid = 0 AND l.objid = 60500431 AND l.objsubid = 1
  AND l.granted AND l.database = a.datid AND a.datname = current_database();

SELECT count(*) AS unfinished FROM ownio.requests WHERE ended IS NULL;
```

Expect a single holder with unchanged identity, advancing state_change and
zero unfinished requests while idle. Restricted observers may see null
timestamps. Record those checks as unverified. A new PID or session label
means the original session did not survive. Record a reconnection separately
even if readiness returned. If the lock disappears, observe Central transitions
and follow manual recovery when indicated. Do not inject failures.

After 65 minutes, confirm database, connected and ready are true. In Desktop
B use the existing private `central.managed.probe` procedure above with one
approved test account. Use hidden login, a temporary labeled key and
`inspect_api("v1/models")`. Run exactly one `probe("qwen3.5-2b")` or use the
approved 0.8B model instead. Verify content, final marker, usage and one
history entry. Revoke the temporary key and log out.

**Separate sleep/resume check.** Only when the awake test is complete, no jobs
are outstanding and both hosts are idle, optionally sleep and wake the Desktop
once in a controlled session. Let network and DNS recover. Repeat health and
read-only checks, record any holder change and confirm a fresh Connector
heartbeat. Do not infer continuous connectivity from restored readiness.
Stop the Connector and Central with Ctrl+C after the checks.
