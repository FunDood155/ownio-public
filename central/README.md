> **Reference note:** Historical Central/fleet setup reference. For the current V7 schema, restricted authority and Ubuntu/cloud topology see [operations](../docs/operations.md). Earlier initialization and startup instructions must not be applied to an existing V7 instance.

# Phase 03 · Central Platform & Connector

> **Historical guide:** This document predates the current Phase 07 V3 managed application. For exact V7 startup, restricted roles, migration prerequisites and local acceptance, use the Task 020 runbook (private implementation history retained). Do not execute legacy V2 operational or migration commands against V3.

> Historical single-server runbook. Task 005 users should follow the
> [Phase 04 fleet operations guide](FLEET_OPERATIONS.md) for current startup,
> enrollment, limits, recovery and dual-boot acceptance. The TLS provisioning
> steps below remain useful when first setting up private trust.

Central runs on the Windows desktop, validates developer keys and requests,
schedules one inference and renders REST/SSE. Ubuntu's Connector alone initiates
a WSS connection and exclusively controls the already installed Ollama. It
uses the Phase 02 model map, request validation, runtime and switching code.
No inference, model downloads, or Ollama installation is needed on Windows.

| Listener | Bind | Purpose |
|---|---|---|
| Windows 8000 | 127.0.0.1 | HTTP API, Swagger and health |
| Windows 8001 (configurable) | Explicit private IPv4 LAN address | WSS /connector only |
| Ubuntu 11434 | 127.0.0.1 (existing) | Private Ollama HTTP API |

The WSS listener does not serve REST, Swagger, or relay arbitrary traffic.
The owner must verify that the selected Windows address belongs to the
physical private LAN. No external users, port forwarding, tunnels, public
DNS, or internet hosting. Existing owner SSH access is untouched and not used
for routine inference. Local HTTP isn't intended for off-machine access.

## One-time setup

On both machines obtain the implementation branch, from the repository root
of an existing clone (save unrelated changes first):

```bash
git fetch origin
git switch feat/004-central-platform-connector
git pull --ff-only origin feat/004-central-platform-connector
```

If no clone exists, clone the repository using your own authenticated Git
session first. Do not copy state directories between machines or into Git.
Use Python 3.14.4 (the version tested in Linux); on Windows use 64-bit CPython
on a local NTFS disk under your normal non-elevated user account, not a synced
or redirected profile, network drive, or junction. Actual Windows verification
must be performed by the owner before the LAN test.

### 1. Windows: dependencies, verification and private enrollment

In PowerShell, from the repository root:

```powershell
py -3.14 --version
py -3.14 -m venv .venv-central
.\.venv-central\Scripts\python.exe -m pip install -r central/test-requirements.txt
.\.venv-central\Scripts\python.exe -m pip check
.\.venv-central\Scripts\python.exe -m compileall -q central connector gateway playgrounds
.\.venv-central\Scripts\python.exe -m central --help
.\.venv-central\Scripts\python.exe -m central.admin --help
.\.venv-central\Scripts\python.exe -m pytest -q -o asyncio_default_fixture_loop_scope=function tests/playgrounds tests/phase03
Get-NetIPConfiguration
Get-NetConnectionProfile
```

The Phase 02 original tests assume Linux filesystem semantics; run them on
Ubuntu. Windows must pass the native NTFS ACL, atomic replacement, locking
and full mocked WSS tests above (no model generation). Stop on any failure.
Activation is optional; use explicit venv Python paths if execution policy
prevents activation; do not change policy for this project.

Replace `WINDOWS_LAN_IP` with the verified private IPv4. If the old SSH
tunnel binds 8000, close it first, without altering SSH configuration.

```powershell
.\.venv-central\Scripts\python.exe -m central.admin setup --bind WINDOWS_LAN_IP --port 8001
.\.venv-central\Scripts\python.exe -m central.admin key create owner --owner
.\.venv-central\Scripts\python.exe -m central.admin key create lan-test
.\.venv-central\Scripts\python.exe -m central.admin server create ubuntu-laptop
```

Each create prints its high-entropy secret **once**. Do this privately; do not
capture screenshots, terminal transcripts or shell history containing secrets.
Keep owner and consumer credentials separately; the Connector gets only the
server token. No secret is accepted as a CLI argument. Central stores SHA-256
verifiers, not tokens, and accepts exactly one active server enrollment.
New credentials are independent of the Phase 02 registry under Ubuntu
`~/.ownio`. Revoke any previously exposed test credentials using the
corresponding local admin CLI before reuse.

Central state is `%USERPROFILE%\.ownio-central`. It uses a protected,
inheritable NTFS DACL granting only the current user SID, checks ownership
and private ACLs, rejects reparse points and nonlocal/non-NTFS storage, uses
native byte-range locks and flushed atomic same-volume replacement. Do not
relax ACLs to get startup working. Inspection (no changes):
`Get-Acl "$env:USERPROFILE\.ownio-central" | Format-List Owner,AccessToString,AreAccessRulesProtected`.
A missing/corrupt registry or inaccessible lock fails closed; logs are
metadata only and rotate at 5 MiB × 5. Standard local user trust boundary:
this cannot defend against administrators, malware running as the user, or
compromised operating systems.

Setup creates a private one-year CA and a server leaf for the exact IP SAN.
The CA signing key never leaves process memory. Transfer **only** the public
`ca.pem` file to Ubuntu via trusted removable media or existing trusted owner
file transfer. Never copy `server.key`, registry files, or the Windows state
directory. Independently compare the displayed CA SHA-256 fingerprint at the
Windows console with the value supplied during Ubuntu enrollment. Endpoint IP
changes or expiry require fresh TLS setup: stop both apps, archive just
`ca.pem`, `server.crt`, `server.key`, `listener.json` privately outside the
checkout, provision new trust and re-enroll; keep credential and recovery files
unchanged. Revoke/reissue server token if compromised. No system CA store edits.

### 2. Owner-only network review

Before allowing any listener, verify Windows Private network and both actual
LAN IPv4 addresses. Review existing inbound rules and whether a broad Python
allow rule already exists. No other inbound ports needed; Windows REST must
stay loopback. Ubuntu needs outbound LAN WSS only. If the LAN listener is
already source-restricted, no new rule is needed. If Windows Firewall blocks
the Connector, **only after your own approval**, use an elevated PowerShell
solely for this narrowly scoped rule (not for app runtime):

```powershell
Get-NetFirewallProfile
Get-NetFirewallRule -Enabled True -Direction Inbound -Action Allow
New-NetFirewallRule -DisplayName "Ownio LAN WSS 004" -Direction Inbound -Action Allow -Profile Private -Protocol TCP -LocalAddress WINDOWS_LAN_IP -LocalPort 8001 -RemoteAddress UBUNTU_LAN_IP
Get-NetFirewallRule -DisplayName "Ownio LAN WSS 004" | Get-NetFirewallAddressFilter
Get-NetFirewallRule -DisplayName "Ownio LAN WSS 004" | Get-NetFirewallPortFilter
```

Replace the placeholders and port with verified values. A narrow allow rule
does not override broader existing allows; if broad rules exist, stop and
review with the owner rather than assume isolation. Do not accept Windows'
generic “Allow access” prompt for Python. Do not disable any firewall,
adjust router/UPnP, SSH or system settings. Remove just this rule if created
for the experiment, after stopping Central:

```powershell
Remove-NetFirewallRule -DisplayName "Ownio LAN WSS 004"
```

### 3. Ubuntu: dependencies, read-only runtime checks and enrollment

```bash
python3 --version
python3 -m venv .venv-connector
source .venv-connector/bin/activate
python -m pip install -r connector/requirements.txt
python -m pip install -r central/test-requirements.txt
python -m pip check
python -m compileall -q central connector gateway playgrounds
python -m pytest -q -o asyncio_default_fixture_loop_scope=function tests
python -m connector --help
python -m gateway.keys --help
ip -brief address
ss -ltn
systemctl is-active ollama.service
systemctl show ollama.service -p Environment --value | tr ' ' '\n' | grep -E '^OLLAMA_(VULKAN|IGPU_ENABLE|MAX_LOADED_MODELS|NUM_PARALLEL)='
ollama list
ollama ps
```

Require 127.0.0.1:11434, one loaded model and one parallel execution configured;
preserve Vulkan/iGPU settings and service configuration. Stop the old gateway,
close the playground and other inference clients; wait for prior known work and
resident models to expire. A runtime restart treats existing residency as
external, even if the same model tag. If uncertain, follow recovery below.
No model downloads, system edits, or SSH changes.

Use actual public CA path and fingerprint obtained privately on Windows:

```bash
python -m connector enroll --endpoint wss://WINDOWS_LAN_IP:8001/connector --ca /path/to/ca.pem --fingerprint CA_SHA256
```

Paste the **server** token into the hidden prompt. Enrollment verifies the
exact single CA fingerprint and stores the app-local CA and token in a
private, atomic `~/.ownio-connector/enrollment.json` (0600; parent 0700).
Unlike a server verifier, a client must retain its token to authenticate on
reconnect. Do not share that file. To change token/trust after revocation,
stop Connector, then repeat with `--replace`. The CA and hostname/IP checks
are always enabled, with no insecure transport option.

## Everyday startup and shutdown

Windows (from the repo, in its venv): `python -m central` or
`.\.venv-central\Scripts\python.exe -m central`.

Ubuntu (in its venv): `python -m connector`.

Leave Ollama, Central and Connector running. Central can start without the
Connector; health shows offline. Connector retries with capped exponential
jitter (up to 30 seconds) and reauthenticates. It reports cached inventory
during active work, and refreshes via read-only metadata while idle; neither
heartbeat nor reconnect loads models. No job is replayed. Ctrl+C after
requests finish, preferably Connector then Central. Either can stop first;
interruption during a job may require operator recovery on both sides.
The central launcher manages both Windows listeners; no second server command.

## API and status

Visit <http://127.0.0.1:8000/docs> on Windows; Authorize using the matching
developer/owner secret (paste privately, never share generated curl snippets).
The corresponding OpenAI SDK base URL is `http://127.0.0.1:8000/v1`, with
retries disabled during tests. Only the documented text Chat Completions subset
is implemented (not all of OpenAI).

| Endpoint | Auth | Meaning |
|---|---|---|
| GET /health | None | alive, connected, reachable, ready, busy, recovery |
| GET /v1/models | Developer or owner | Current verified installed supported IDs; unavailable when offline |
| GET /v1/status | Owner only | Prior counters plus snapshot.connection, session, inventory, stale and last heartbeat |
| POST /v1/chat/completions | Developer or owner | Phase 02 request schema; nonstreaming and SSE, measured usage if present |

`connected` requires a valid recent heartbeat; `reachable` means the last
inventory probe could reach Ollama; `ready` requires eligible inventory,
no recovery, and a usable key registry. `busy` does not mean the runtime is
unavailable; bounded FIFO requests may wait. Last inventory is explicitly stale
when disconnected. During active inference it is last sampled, not continuously
probed. Unavailable/external residency never triggers automatic eviction.
Owner status includes the stable server ID/label, authenticated session, protocol
version, last UTC heartbeat, connection state and last inventory. It contains
no raw upstream host details, prompt, output or reasoning. In-memory counters
reset on restart; rotated private JSONL retains metadata only.

## Short owner LAN acceptance (not an endurance test)

1. With both apps idle, check health and owner status in Swagger; list models.
   Connect only if the verified installed 2B model is listed and ready.
2. Verify LAN isolation using actual addresses: from Windows,
   `Test-NetConnection UBUNTU_LAN_IP -Port 11434` and port 8000 should fail;
   from Ubuntu, `curl --noproxy '*' --connect-timeout 3 http://WINDOWS_LAN_IP:8000/health`
   should fail. These checks must not send keys over LAN HTTP.
3. With the real Connector stopped and Central running, test a synthetic
   unauthorized WSS handshake from Ubuntu using the verified CA:
   `python -m connector.check_link --endpoint wss://WINDOWS_LAN_IP:8001/connector --ca /path/to/ca.pem`.
   Expect refusal (HTTP 401 or 503 if the server registry is absent); no
   generation. Then start the enrolled Connector; health must turn ready.
4. In Swagger authorize the temporary consumer key and POST just one request:

```json
{"model":"qwen3.5-2b","messages":[{"role":"user","content":"Say hello in one sentence."}],"stream":true,"stream_options":{"include_usage":true},"max_tokens":64,"think":false}
```

   Confirm chunks, finish reason, measured or null usage, and normal [DONE].
   Inspect `ollama ps`/existing hardware monitor during the short call if
   feasible. If unsafe behavior, unexpected residency or resource pressure,
   stop. No heavy 9B, stress, switching or repeat runs required.
5. After completion, stop Connector (Ctrl+C); Central health should reflect
   offline immediately and status show stale last inventory. Restart Connector
   after the model expires/idle is verified; confirmed idle/ready should
   recover without another generation. Stop Central while idle and observe
   Connector backoff; restart Central and confirm a new authenticated session
   without replay. Revoke the temporary consumer key. Keep or revoke the
   server credential according to intended private use.

### Revocation and recovery

Use local Windows CLI `python -m central.admin key list`, `key revoke KEY_ID`,
`server list`, or `server revoke SERVER_ID`. Never use the token as an ID.
Revoking a server closes its existing session; new enrollment requires
revoking the old one first. Consumer/owner API keys cannot authenticate the
Connector and vice versa. Revoked queued developers are removed on recheck.

There are independent durable markers: Windows
`~/.ownio-central/remote-inflight` before dispatch, Ubuntu
`~/.ownio/inflight` before model operations. Uncertain work, lost ack,
interrupted stream, cancellation or crash may leave either or both. No automatic
replay or recovery. An empty process list, timeout, or heartbeat is not proof
of cessation. Stop both apps and all other inference clients; inspect runtime
logs privately, processes, hardware activity and residency. Establish that
prior work has actually ceased. If not possible, leave stopped until a
separately approved controlled Ollama restart/verification as in the
[Phase 02 runbook](../gateway/OPERATIONS.md). Never blindly delete a marker.

Only after confirming no uncertain work remains, use the appropriate command
for each existing marker with apps stopped (do not run a command for a marker
that does not exist):

- Ubuntu: `python -m gateway.keys recover --verified-idle`
- Windows: `python -m central.admin recover --verified-idle`

Both require their corresponding instance lock; these commands acknowledge
operator verification, not independently prove idle. Reconnect, check status
and do not resume if unexpected residency or recovery remains.

Rollback: stop both Phase 03 apps, resolve uncertainty first, remove any
separately created Windows firewall rule, retain both private registries.
Follow the original Phase 02 gateway guide and existing approved SSH tunnel
only if needed. Ubuntu gateway and Connector use the same exclusive
`~/.ownio/instance` lock and `inflight` marker. Do not run them together or
with raw clients or the playground. The old gateway's credentials remain
unchanged; no migration or reset.

## Protocol v1 and tests

Both sides use strict Pydantic schemas in `central/protocol.py`. Every frame
must be a versioned JSON text object (max 64 KiB), with authenticated
session ID, job ID where applicable, and ordered sequences. Duplicate fields,
unknown types, wrong direction, stale session/job IDs, invalid fields and
oversized frames close the connection. A session allows up to 4,096 distinct
jobs, then renews before accepting another. No silent duplicate takeover.
WebSocket transport uses pinned websockets, TLS 1.2+, identity validation and
no proxy or compression; heartbeat every 10s, offline after 30s, finite
open/send/close deadlines. The underlying library also uses control pings.

| Direction | Frames |
|---|---|
| Central → Connector | welcome, pong, job, cancel |
| Connector → Central | hello, heartbeat (inventory/busy), ack, text, terminal |

Each job is exactly one validated Chat, successive ordinal, ack seq 0, text
seq 1+ and exactly one terminal with safe flag and measured stats or allowlisted
error. A safe terminal is sent only after local runtime finalization, not merely
a cancellation attempt. Central retains uncertainty if it cannot confirm safe
terminal delivery. A valid terminal allows marker clearance before final SSE
delivery; client-facing timeout still need not equal runtime uncertainty.
Max 4,096 result events, 256 KiB combined output, 32-item Central result queue,
8-frame WebSocket buffer. Slow consumers fail closed rather than stall heartbeat
processing. Phase 02 HTTP max 32 KiB, 20 messages, 4 KiB each/8 KiB aggregate,
conservative 4096-context budget and max 1024 output tokens remain; native runtime
stream max 2 MiB. One active/three waiters, one outstanding per key, FIFO,
180s wait and 240s dispatch/delivery, no admin bypass or auto retry.
SSE uses stable IDs, role and content/thinking deltas, optional measured usage
and [DONE] only after successful terminal; errors after headers end without it.

Testing uses Python 3.14.4 on Linux with pinned dependencies, real local TLS
WebSockets, synthetic registries, mocked Ollama and the actual OpenAI SDK
(ASGI transport; no external API calls). Windows-specific tests must execute on
actual Windows; Linux skips the NTFS test. No physical live inference or LAN
hardware acceptance performed by automated tests. See setup commands above.

### Task 004 verification record

- Integration baseline: Python 3.14.4, Linux x86_64, 67 tests + 16 subtests passed.
- Full implementation: 94 tests + 16 subtests passed; one Windows-native ACL
  test skipped on Linux. Includes real localhost WSS/TLS, a live loopback
  Central launcher with temporary state, ASGI REST/SDK and mocked Ollama.
- `pip check` and compile/import checks passed; Windows CPython 3.14 x64
  dependency wheels (including native pywin32, cryptography and Windows-only
  colorama) were resolved separately. Wheel availability is not execution proof.
- Windows NTFS execution and power-loss durability, actual Ubuntu laptop,
  firewall/source isolation, model/hardware inference and physical LAN
  acceptance: NOT RUN. The owner must verify these using the above runbook.
