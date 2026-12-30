> **Reference note:** Historical fleet runbook retained for recovery context. Use [current V7 operations](../docs/operations.md) and applicable accepted Connector/management references before operating on enrolled hardware.

# Phase 04 · Expandable inference infrastructure

> **Historical guide:** This document predates the current Phase 07 V3 managed application. For exact V7 startup, restricted roles, migration prerequisites and local acceptance, use the Task 020 runbook (private implementation history retained). Do not execute legacy V2 operational or migration commands against V3.

For account-based Central follow [Phase 05 operations](MULTI_USER_OPERATIONS.md) before using these legacy steps.

## What changes

Central remains on the Windows **desktop**, with REST and Swagger bound only
to 127.0.0.1:8000 and a separate verified private LAN WSS listener (normally
8001). Multiple independent authenticated Connectors may connect, each owning
one private loopback Ollama runtime and one inference slot. No pooled GPU/RAM,
distributed model execution, public access, remote desktop or SSH inference.

The ASUS Vivobook laptop is **one physical machine with two alternative OS
installations**. Ubuntu and Windows each have independent credentials and
state; they never run simultaneously. Concurrent multi-server testing uses
distinct mocked runtimes on the desktop. Desktop Ollama is not required.
No additional real physical server is assumed or needed.

| Limit | Default | Allowed range |
|---|---:|---:|
| Active enrolled server identities / sessions | 4 | 1–16 |
| Global waiting requests | 3 | 0–32 |
| Approved model IDs per server | 20 | 1–20 (only four presently supported) |
| Active jobs per independent server | 1 | fixed |
| Outstanding per developer key | 1 | fixed |
| Max historical credential records per registry | 64 | fixed |
| Queue / execution + delivery deadlines | 180s / 240s | fixed production defaults |
| Max output tokens | 1024 | fixed |
| Heartbeat / offline | 10s / 30s | fixed |
| Reconnect | jittered exponential, max 30s | fixed |

Maximum active WSS application handlers is configured server count + 8;
backlog 32, TLS/open timeout 5s, close timeout 2s, existing 64 KiB frame,
8-frame transport queue, 32-result buffer, 256 KiB text and 4096-event limits.
These are application resource limits, not a network DDoS defense; the LAN
must remain private and source-scoped.

Central retains its Phase 03 TLS/IP, private developer and server verifiers.
A legacy server record without a model policy retains the original approved
Qwen3.5 map. Existing Ubuntu enrollment without a policy remains valid. New
CLI enrollments default to **no local models approved** unless explicitly
specified. Central owner policy and local Connector policy intersect the
exact installed, compatible public IDs; no alias substitution/downloads.
Owner approval is an assertion that the assigned tag is suitable for that
machine, not an automatic hardware capacity benchmark. Start with one small
verified model on any new installation. Larger models need independently
verified safe capacity before approval.

## 1. Desktop first · upgrade and synthetic testing

Save unrelated changes. Stop the prior Central and any SSH tunnel using 8000
without altering SSH configuration. In PowerShell in the existing checkout:

```powershell
git fetch origin
git switch feat/005-expandable-inference-infrastructure
git pull --ff-only origin feat/005-expandable-inference-infrastructure
py -3.14 --version
# Reuse your existing venv if present; create only if absent:
py -3.14 -m venv .venv-central
.\.venv-central\Scripts\python.exe -m pip install -r central/test-requirements.txt
.\.venv-central\Scripts\python.exe -m pip check
.\.venv-central\Scripts\python.exe -m compileall -q central connector gateway playgrounds tests
.\.venv-central\Scripts\python.exe -m central --help
.\.venv-central\Scripts\python.exe -m central.admin --help
.\.venv-central\Scripts\python.exe -m pytest -q -o asyncio_default_fixture_loop_scope=function tests/playgrounds tests/phase03 tests/phase04
```

Run from a real Windows terminal for the native ACL and signal tests.
The original gateway suite contains Linux permission assertions, so run the
full unmodified suite on Ubuntu below. Phase 04 tests create independent
temporary mock runtimes, synthetic credentials and loopback TLS sessions.
No real model inference, installed Ollama or actual home state is needed.
Stop on native test failure; do not relax ACLs or execute scripts as admin.
Use Python 3.14.4, a local fixed NTFS user profile, no junctions or synced state.

For just the mock fleet demonstration:

```powershell
.\.venv-central\Scripts\python.exe -m pytest -v tests/phase04/test_fleet.py
```

Existing private state must remain outside the checkout. Read metadata, not
file contents; no screenshots of issued tokens or Authorization headers.

```powershell
Get-Acl "$env:USERPROFILE\.ownio-central" | Format-List Owner,AccessToString,AreAccessRulesProtected
Get-NetIPConfiguration
Get-NetConnectionProfile
.\.venv-central\Scripts\python.exe -m central.admin limits
.\.venv-central\Scripts\python.exe -m central.admin server list
```

Existing valid TLS configuration and enrollment are reused. Do not run setup
again unless the IP/certificate really changed; follow [the original private
TLS procedure](README.md) if needed. Before enabling a new identity, review
the legacy recovery marker below. Use normal non-elevated user account,
and leave original Ubuntu credential untouched. Previously exposed test
credentials should be locally rotated by the owner before broader reuse;
never post them. No automatic rotation is performed.

Optional configuration while Central is stopped:

```powershell
.\.venv-central\Scripts\python.exe -m central.admin limits --servers 4 --waiting 3 --models-per-server 20
```

The validated private fleet.json is separate from original listener.json.
Lowering server count below the number of active enrollments is refused.
Expired/revoked records remain in bounded registry history; no silent purge.
To restrict a particular enrolled identity (replace the ID with actual safe
server ID), use the owner CLI:

```powershell
.\.venv-central\Scripts\python.exe -m central.admin server models SERVER_ID --models qwen3.5-2b
```

An empty `--models` list disables model routing for that identity without
revoking it. Changes are rechecked before new dispatch; revoke to disconnect
the identity altogether. Existing active work is not replayed.

## 2. Ubuntu laptop boot · first real acceptance

Boot Ubuntu alone. Keep the original SSH service, firewall, router and Ollama
settings exactly as configured. Check privately:

```bash
ip -brief address
ss -ltn
systemctl is-active ollama.service
systemctl show ollama.service -p Environment --value | tr ' ' '\n' | grep -E '^OLLAMA_(VULKAN|IGPU_ENABLE|MAX_LOADED_MODELS|NUM_PARALLEL)='
ollama list
ollama ps
python3 --version
git fetch origin
git switch feat/005-expandable-inference-infrastructure
git pull --ff-only origin feat/005-expandable-inference-infrastructure
# Reuse the current venv if present:
python3 -m venv .venv-connector
source .venv-connector/bin/activate
python -m pip install -r central/test-requirements.txt
python -m pip check
python -m compileall -q central connector gateway playgrounds tests
python -m pytest -q -o asyncio_default_fixture_loop_scope=function tests
python -m connector --help
```

Require Ollama bound only to 127.0.0.1:11434, one loaded model and one
parallel execution, with existing Vulkan/iGPU settings unchanged. Stop the
standalone gateway, playground and other clients. Wait for idle model expiry;
never unload unknown resident models automatically. Existing enrolled server
and trusted CA can be reused without copying or modifying credentials. If
owner wants to restrict the local approved inventory, while stopped:
`python -m connector models qwen3.5-2b`.

Start Central on the desktop:

```powershell
.\.venv-central\Scripts\python.exe -m central
```

Start Ubuntu Connector in its venv:

```bash
python -m connector
```

Open <http://127.0.0.1:8000/docs> on the desktop and privately authorize with
existing owner key. Check /health, /v1/status, /v1/models. One identity online
and its verified inventory and telemetry are expected. No new generation
until ready; null GPU or other missing measurements are normal and not proof
of idle. Then use a temporary consumer credential and one short SSE request:

```json
{"model":"qwen3.5-2b","messages":[{"role":"user","content":"Say hello in one sentence."}],"stream":true,"stream_options":{"include_usage":true},"max_tokens":64,"think":false}
```

Check stable chunks, finish_reason, measured (or null) usage and [DONE].
Observe hardware if practical. Stop the Connector while idle with Ctrl+C.
Confirm its identity is offline/stale in owner status. Let model residency
expire naturally. Central may remain running while rebooting the laptop.

## 3. Windows laptop boot · separate real identity

Only after Ubuntu has stopped, boot Windows on the **same** laptop. Do not
install Ollama, download models, edit environment variables or change
settings as part of this task. Inspect prerequisites first:

```powershell
Get-NetIPConfiguration
Get-NetConnectionProfile
Get-Command ollama -ErrorAction SilentlyContinue
ollama --version
ollama list
ollama ps
Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 11434
py -3.14 --version
```

If Ollama, Python, or a compatible installed model is missing, stop this step.
Owner may separately approve installation/download later, not in Task 005.
Require actual loopback-only Ollama, no competing raw clients, verified
effective maximum loaded models=1 and parallel=1, and safe capacity for
the selected lightweight model. Review existing runtime configuration
privately; a process/environment setting printed by a different shell is
not proof of the effective running service setting. If not verifiable, do
not run live inference. No changes to system config in this acceptance.

In a clean local NTFS checkout on the Windows laptop:

```powershell
git fetch origin
git switch feat/005-expandable-inference-infrastructure
git pull --ff-only origin feat/005-expandable-inference-infrastructure
py -3.14 -m venv .venv-connector
.\.venv-connector\Scripts\python.exe -m pip install -r central/test-requirements.txt
.\.venv-connector\Scripts\python.exe -m pip check
.\.venv-connector\Scripts\python.exe -m pytest -q -o asyncio_default_fixture_loop_scope=function tests/playgrounds tests/phase03 tests/phase04
```

On desktop, create a **new unique** server identity only if the owner approves
the installed lightweight model (example 2B; 0.8B also sufficient if installed).
Keep Ubuntu enrolled as its separate identity.

```powershell
.\.venv-central\Scripts\python.exe -m central.admin server create windows-laptop --models qwen3.5-2b
```

Transfer only the existing public CA file via trusted local means, verify its
SHA-256 fingerprint out of band at the desktop. Use actual source/destination
IP addresses; the example placeholders below are not preconfigured values.
On Windows laptop:

```powershell
.\.venv-connector\Scripts\python.exe -m connector enroll --endpoint wss://DESKTOP_LAN_IP:8001/connector --ca "PATH_TO_PUBLIC_CA" --fingerprint CA_SHA256 --models qwen3.5-2b
.\.venv-connector\Scripts\python.exe -m connector
```

Paste the server enrollment token into the hidden prompt only. Never copy
Ubuntu's private state or token. No OS trust-store modification. The Windows
Connector uses native private NTFS ACLs, instance locks and atomic writes
in its Windows profile, just as Central does. Ubuntu remains offline.
Check the new server's owner status, telemetry and eligible inventory.
If 2B is safely installed and approved, perform at most one short 64-token
test as above; otherwise skip live inference. Stop idle, verify offline,
restart/re-authenticate if intended without extra generation.

## 4. LAN isolation and clean shutdown

Review existing narrowly scoped desktop Private-network rule from Phase 03.
If the Windows laptop has a different source IP, a distinct narrow rule may
be necessary **only after explicit owner approval**. Do not accept broad
Python firewall prompts, edit SSH/router settings, or disable firewall.
Inspect old rules first; adding a narrow rule cannot override an existing
broad allow. Replace placeholders with actual private IPv4 addresses and the
verified WSS port. Elevated PowerShell only for owner-approved firewall change,
not for normal app runs.

```powershell
Get-NetFirewallProfile
Get-NetFirewallRule -Enabled True -Direction Inbound -Action Allow
New-NetFirewallRule -DisplayName "Ownio LAN WSS 005 Windows laptop" -Direction Inbound -Action Allow -Profile Private -Protocol TCP -LocalAddress DESKTOP_LAN_IP -LocalPort 8001 -RemoteAddress WINDOWS_LAPTOP_LAN_IP
Get-NetFirewallRule -DisplayName "Ownio LAN WSS 005 Windows laptop" | Get-NetFirewallAddressFilter
Get-NetFirewallRule -DisplayName "Ownio LAN WSS 005 Windows laptop" | Get-NetFirewallPortFilter
```

Remove only this newly created rule if it was created and is no longer needed:
`Remove-NetFirewallRule -DisplayName "Ownio LAN WSS 005 Windows laptop"`.
Keep the original Ubuntu filter and owner SSH access unchanged.

From either laptop boot verify cross-LAN desktop REST fails (no credentials):
`curl --noproxy '*' --connect-timeout 3 http://DESKTOP_LAN_IP:8000/health`
(on Windows use curl.exe). From desktop use `Test-NetConnection LAPTOP_LAN_IP
-Port 11434` and port 8000; both should fail. With the Connector stopped,
use the existing verified-CA synthetic check:
`python -m connector.check_link --endpoint wss://DESKTOP_LAN_IP:8001/connector --ca PATH_TO_PUBLIC_CA`.
Only authenticated WSS should be reachable.

When idle, Ctrl+C Connector and/or desktop Central. Central should print:

```text
Starting Central...
Central started. REST 127.0.0.1:8000; private WSS ready.
Central stopping...
Central stopped.
```

Connection/disconnection notices may also appear. No expected Python
CancelledError/KeyboardInterrupt traceback, and clean exit code 0.
Repeat Central start and stop in PowerShell and Git Bash. In Git Bash use
`.venv-central/Scripts/python.exe -m central`; check `echo $?`. In PowerShell
check `$LASTEXITCODE`, and listener release:

```powershell
Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
  Where-Object LocalPort -in 8000,8001
```

Use actual configured WSS port if different. No entries should remain.
A genuine failure must still return nonzero; review privately. Expected
interrupts request a bounded graceful drain; repeated Ctrl+C does not
force-skip lifespan cleanup. Interrupted active work can leave markers.

## Routing and status

Central filters authenticated, current, nonrevoked fresh sessions; exact
model and requested thinking capability (v2), explicit owner/local approvals,
no quarantine or external residency. Free means no reservation/job/busy claim.
Rank by warm exact resident first, then least recently assigned, then stable
server ID. Model-aware FIFO selects oldest compatible waiting request; a full
unrelated queue does not block an immediately free compatible slot.
An active compatible server can justify bounded queueing using last known
inventory while busy, but stale inventory never justifies new dispatch; waiters
can wait briefly for fresh inventory, subject to original 180s deadline.
No eligible server returns unavailable, unsupported thinking returns 400,
duplicate key 429, queue full 503. Uncertain work is not re-routed to a replica.
A safe terminal releases physical safety marker; the reservation remains
held until downstream delivery finishes or fails.

GET /health is unchanged in shape: alive, connected, reachable, ready, busy,
recovery. Aggregate ready means at least one eligible server and usable
developer registry; busy means any reserved/active work, recovery means any
known uncertainty (including offline server) or old ambiguous global marker.
Ready and recovery may both be true: other independent servers can serve.
GET /v1/models deduplicates current eligible public IDs; online zero models
yields an empty list; disconnected/unreachable fleet returns unavailable.
Owner-only GET /v1/status adds snapshot.servers, snapshot.models, active_count
and per_server metrics, retaining legacy single-server summary fields. Each
server shows ID/label, session/epoch, protocol, latest heartbeat/inventory,
model installed/disabled/unavailable/cold/loaded/loading/busy/offline state,
resource sample age/staleness and current work. “Loading” is the reported
preparation phase, not a continuously measured GPU loading operation. Unknown
readings remain null. Invoked model tags are not dynamically expanded.

v2 is explicitly negotiated as WSS subprotocol ownio.v2; both endpoints
validate envelopes, directions, identities, job sequences, capability and
telemetry fields. A Phase 03 peer with no negotiated subprotocol uses strict
v1 (no telemetry/age/capability extensions; capability is unknown until local
runtime preflight). Unsupported offered versions are refused; v1 cannot
silently send v2 fields. Upgrade both sides for telemetry and model-aware
capability filtering. Old credentials and app-local TLS trust are unchanged.
Per-server latest telemetry is sampled by one daemon thread roughly every
10s via psutil (CPU, logical CPU capacity, RAM, disk of private runtime-state
volume, boot uptime, OS). The first CPU reading is null. There is no safe
portable GPU probe implemented, so GPU utilization/memory/temperature are
null; no process lists, device identifiers or raw telemetry history. A
stalled native sensor cannot spawn additional sampler threads or block WSS;
stale values are flagged using monotonic age. Disk volume may differ from
custom Ollama model storage. Local runtime lease and residency checks, not
resource metrics, are authoritative for dispatch.

## Recovery and rollback

Central writes one private `remote-inflight-SERVER_ID` marker before sending
a job. Connector writes the existing private `~/.ownio/inflight` marker before
local model operations. Revocation, crash, disconnect, lost acknowledgement
or interrupted stream may leave one or both markers; no auto replay or
blind clearing. A single quarantined server does not block other independent
servers. If state integrity fails, Central fails closed. Stop the affected
Connector and all its local clients. Stop Central before administrative
recovery. Verify actual cessation privately, not merely empty ollama ps,
timeout or heartbeat. If uncertain, keep stopped until separate owner-
approved controlled runtime recovery; no automatic restart/unload.

Only after physical idle is independently verified, acknowledge existing
markers using the corresponding stopped installation's venv:

- Laptop: `python -m gateway.keys recover --verified-idle`
- Desktop: `python -m central.admin recover --server SERVER_ID --verified-idle`

Legacy Phase 03 marker `remote-inflight`: if exactly one known registry
identity exists, Central copies its valid job marker atomically to that
identity before removing the legacy filename. If identity is ambiguous,
retain global lockout. Resolve verified cessation for all potentially
affected legacy work, then use old `python -m central.admin recover --verified-idle`
only for that legacy marker. Do not clear per-server markers via this command.
Interrupted migration remains safe; corrupt/unknown markers require manual
owner review, not automatic deletion.

For Phase 02 rollback, stop both new apps, resolve all uncertainty, keep the
private registries and use the existing Ubuntu standalone gateway and approved
SSH tunnel only if needed. Shared local runtime lease and marker remain.
For Phase 03 code rollback, first resolve all new per-server markers and stop
all apps; Phase 03 cannot understand multi-identity registries or explicit
model-policy fields. Do not roll back by simply deleting files/credentials.
Use an owner-reviewed private pre-upgrade backup or remain on Phase 04 with
one allowed server; never overwrite new live state with old verifiers blindly.
Keep local data on its original OS installation. No main merges or deployment.

## Verification boundaries

Automated multi-server scenarios use real loopback TLS WSS transports and
separate mocked Ollama runtimes, never a real desktop or laptop model request.
Run the full desktop and Ubuntu commands above. Native Windows signal/ACL
tests must be executed on actual Windows; a Linux pass does not prove Git Bash
rendering or physical Windows runtime safety. Live dual-boot acceptance is
sequential; simultaneous real two-independent-physical-server, real multi-host
load, heavy models, endurance and production acceptance remain NOT RUN.

### Task 005 verification record

- Integrated Phase 03 baseline: Python 3.14.4 on Linux x86_64, 94 passed,
  1 native Windows skip, 16 subtests passed.
- Final full suite: `python -m pytest -q -o asyncio_default_fixture_loop_scope=function tests`:
  118 passed, 1 native Windows skip, 16 subtests passed. Original assertions
  unchanged. 24 new Phase 04 cases passed.
- Dependency check, compile/import and both launcher help checks passed.
  Pinned psutil 7.2.2 installed on Linux and CPython-compatible Windows x64
  wheel downloaded for compatibility checking. Existing WSS 17.3,
  Uvicorn 0.58.0 and OpenAI SDK 3.72.0 retained.
- Actual local Linux foreground SIGINT tests: Central stopped and released
  both listeners across repeated idle runs; active interrupted Central and
  Connector retained the uncertainty markers; genuine listener startup
  failure remained nonzero. Windows subprocess CTRL_BREAK/ACL cases are
  provided but actual Windows and Git Bash verification remain NOT RUN.
- All inference was synthetic; no owner machine, credential, network or
  runtime state was touched. Physical LAN, GPU measurements, dual-boot
  sequential acceptance and simultaneous independent real hosts: NOT RUN.
