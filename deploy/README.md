> **Reference note:** Historical Task 021 deployment preparation. The Windows-only/private-site topology below was superseded by the corrected public ingress and Ubuntu deployment. See [current operations](../docs/operations.md), 021 correction (private implementation history retained) and 022 production (private implementation history retained). Do not execute this earlier runbook against the live installation.

# Task 021 — deployment preparation only

## Accepted topology (owner decision, 2026-12-27)

- **Vercel Hobby:** static public informational site, built separately with no
  API access, live inventory, session credentials, or proxy to Central. Links
  open the private operational origin directly.
- **Owner Windows desktop:** one persistent Central process, one scheduler,
  five restricted DB identities and one leadership lock. Central serves the
  existing complete website, console, admin, API and SSE on a single private
  HTTPS origin through a trusted local reverse proxy. REST stays on
  127.0.0.1:8000. Bind the HTTPS proxy (443) and dedicated Connector WSS
  listener (normally 8001) to the desktop's assigned Tailscale IPv4 only.
- **Tailscale:** approved users and contributor hardware join the private
  Tailnet and are permitted by its access policy. No Tailscale Funnel,
  public listener, public port forwarding, or public raw Ollama.
- Existing Supabase (session pooler) and contributor Ollama remain unchanged.
  Availability depends on the owner desktop, network, DB and contributor
  uptime. No 24/7 SLA, cloud inference or extra paid service is assumed.

Vercel's documented external proxy timeout is 120 seconds, shorter even than
Ownio's bounded queue (180s), before up to 240s of inference. Vercel public
hosting also does not itself join a private Tailnet. A full-app proxy is not
approved; do not enable external rewrites, cross-origin login, wildcard CORS,
or a relay. The private app retains same-origin cookies, SSE and API access.
The owner explicitly accepted this split. Official references (reviewed
2026-12-27; recheck terms/limits before Task 022):
- https://vercel.com/docs/routing/rewrites
- https://vercel.com/docs/limits
- https://tailscale.com/kb/1015/100.x-addresses
- https://tailscale.com/kb/1153/enabling-https
- https://tailscale.com/kb/1223/funnel
- https://nginx.org/en/docs/windows.html

## Task 022 preflight — do not execute as part of Task 021

1. Verify actual Windows version, supported Python (existing Central
   environment), Node >=22.13, disk, resources, clock, existing private state
   and outbound DB reachability. Check Tailscale and Vercel account terms,
   actual free-tier device/user limits and eligibility; no paid additions.
   Confirm desktop stays awake while serving. Approve a non-sensitive
   machine hostname and its full MagicDNS name, assigned Tailnet IPv4,
   verified participant devices and access policy. Grant only authorized
   browser/API clients access to 443, contributor devices to 8001; use Windows
   firewall rules scoped to the Tailscale interface/authorized traffic, not
   Wi-Fi/LAN/public interfaces. No new inbound rules before Task 022.
2. Verify every existing Central and Connector stopped cleanly; independently
   verify no unfinished queued/running work, no unresolved recovery markers,
   schema history [1..7], released advisory lock and existing restricted
   DB/session pooler authority. No migration, no new owner, no leader bypass.
   If uncertain, remain stopped and use existing recovery documentation.
3. On reviewed Task 021 SHA, use existing owner Windows user and its private
   state (typically `%USERPROFILE%\.ownio-central`). Confirm NTFS ACLs and
   state ownership meet the application's private-state checks. Do not
   rebootstrap, reset the registry, replace machine credentials, or copy
   private state into repository/Vercel. Keep restricted offline backups.
   Use the existing Central virtualenv (example script uses
   `.venv-central\Scripts\python.exe`; adjust only to actual reviewed path).
   Install dependencies from pinned `central/requirements.txt`, run
   `python -m pip check`, then from frontend run `npm ci`, `npm run build`;
   verify `frontend/dist/index.html`. Do not install Ollama on Central.
4. Privately populate the process environment with exactly the five DSNs
   and two proxy fields in `central.env.example`. All five use existing
   distinct runtime/auth/worker/registry/cleanup roles and identical
   verified session-pooler host, port and database with `sslmode=verify-full`
   and an approved CA via `sslrootcert` (or verified supported system CA).
   Do not use transaction pooler or migration/admin DSN. Generate 32 bytes
   independently (64 lowercase hex digits) for OWNIO_PROXY_SECRET; inject
   into the trusted proxy configuration and Central process only. Never
   print values, place them in argv, frontend build variables, shell history
   or Git. OWNIO_PUBLIC_ORIGIN exactly `https://DEVICE.TAILNET.ts.net`
   using the actual lower-case canonical name, no extra port or path.
5. Browser TLS is separate from the Connector private CA. In authorized
   Task 022 enable approved MagicDNS/HTTPS and obtain the browser-trusted
   chain and private key using `tailscale cert` for the actual device
   FQDN. Review certificate transparency publication of that exact name;
   keep it non-sensitive. Protect key with owner-only NTFS ACLs. Tailscale
   documents 90-day manually retrieved certs: schedule secure renewal and
   verify proxy reload before expiry (do not assume automatic renewal for
   exported files). Proxy binds only assigned Tailnet IPv4 with matching
   full name; check IP assignment, DNS and HTTPS certificate trust from
   approved devices. No Funnel or Serve fronting an unprotected loopback
   proxy. Never install the private Connector CA as a browser trust root.
6. Stage Connector TLS separately, while stopped, in a private temporary
   profile owned by the service user. The admin command derives state from
   Python Path.home(); verify it resolves to staging, not the actual
   Central state, before using (on Windows use an explicitly selected
   restricted USERPROFILE for that process). Run:
   ```text
   python -m central.admin setup --tailnet --bind TAILNET_IPV4 --port 8001 --advertise DEVICE.TAILNET.ts.net
   ```
   The bind address must be the actual Tailscale device IPv4; advertise
   either that same IP or the exact full MagicDNS FQDN for strict SAN
   verification. Verify CA fingerprint, leaf SAN, expiry and ACLs. The
   command refuses overwrite. With Central stopped, back up only old
   ca.pem/server.key/server.crt/listener.json privately, then explicitly
   install the four staged files into the actual protected state directory,
   validating owner-only ACLs. Do not replace registry, verifiers, managed
   marker, limits, recovery/operation journals or durable hardware records.
   No private signing or leaf keys on contributor hosts. Before the 365-day
   private CA/leaf expiry, stage a new pair and stop/drain, distribute public
   CA plus independently verified fingerprint, explicitly retarget each
   stopped Connector; keep old trust for controlled rollback.
7. The supplied nginx template must be included under http {} in a
   reviewed supported Windows nginx distribution, not used unrendered.
   Use one worker on Windows (nginx Windows is documented as beta; prove
   actual binary compatibility and stability in Task 022). Render
   explicit assigned Tailnet IPv4, canonical host, trusted certificate,
   private key, independent secret and private log sink NUL (Linux
   /dev/null). Set restrictive ACL on rendered config and confine nginx
   to the approved owner account. Run nginx -t (never -T, which prints
   secrets), verify effective socket bind and actual proxy behavior.
   Exact incoming Host enforced; forwarding fields stripped or overwritten,
   unexpected X-Forwarded-* rejected by Central. Only loopback with the
   separate proxy proof can assert HTTPS; do not share the proof with
   browser, Connector or Vercel. No access logs, response buffering or
   auth/stream cache; 32 KiB body, 32 per-IP/128 total concurrent requests,
   450s upstream read idle timeout (bounded queue + inference). Review
   conservative limits with measured actual desktop capacity. App retains
   body/session/role/queue/quota, private routing and live-subscription
   limits. No wildcard CORS, raw management port or raw Ollama exposure.
8. Only under separate authorization, run Central using the Windows
   foreground launcher `deploy/start-central-windows.ps1` (no services
   installed by this task). Start only after verified prior leader release;
   ensure one process/one Uvicorn worker, raw REST loopback, WSS on Tailnet
   IP, browser HTTPS on Tailnet IP, and no external listeners. GET /health
   over canonical HTTPS exposes only alive/database status, returns 503
   when database authority unavailable; not inference readiness. Verify
   actual approved account login and inventory. If any startup, authority,
   TLS or health check fails, stop; never relax verification.

## Vercel informational build (separate from operational console)

Use public-only build tooling only after private FQDN is approved; the
hostname is nonsecret and becomes public in the links. No Vercel project
created or configuration applied in Task 021. For local preview, build from
frontend using VITE_OWNIO_CONSOLE_ORIGIN set to exact HTTPS MagicDNS
origin and `npm run build:public`. Output is dist-public, separate from
normal dist. Template `vercel-public.json.example` is intentionally outside
the active frontend configuration. In Task 022, copy it to
frontend/vercel.json, use frontend as Vercel root, Vite preset, npm ci,
npm run build:public, dist-public output. Verify preview, nonsecret build
environment, public pages only, correct HTTPS links, no API/auth endpoints,
no cross-origin requests or external rewrites, restrictive CSP, and approved
tailnet device reachability from a separate client. Unapproved users can
read public pages, but private links will be inaccessible to them.
Avoid auto-deploy/integration until separately authorized.

## Existing and new Connectors

Stop the Connector (and local runtime when changing managed service policy),
preserve private machine-id, enrollment, management config and journals.
Transfer **only** Central's public Connector CA file securely; independently
compare SHA-256 fingerprint. For an existing reconciled Connector:
```text
python -m connector retarget --tailnet --endpoint wss://DEVICE.TAILNET.ts.net:8001/connector --ca PATH_TO_PUBLIC_CA --fingerprint VERIFIED_SHA256
python -m connector serve-policy
```
Retarget takes the existing instance lock and atomically retains token/model
allowlist; no changes to registration or approvals. New hardware follows
signed-in Contributor/owner approval, then `register-machine --tailnet
--endpoint ... --ca ... --fingerprint ...` and `enroll --tailnet --endpoint ...
--ca ... --fingerprint ... --models ...`; supply tokens in hidden prompts,
never argv. Only intentionally rotate credentials with existing approved
workflow. Never delete enrollment or repeat legacy proof for already
reconciled hardware; if never reconciled, use one current owner-generated
challenge via `python -m connector prove-legacy` before serving. Managed
services follow existing start/stop procedures; no duplicate foreground
and service sessions. Foreground mode retries interrupted links with bounded
backoff; managed services retain original reconnect loop. Strict CA and
hostname verification, no proxy, existing registration/policy/management
subprotocols. On failure inspect safe diagnostics, actual Tailscale
reachability/ACL, CA fingerprint/SAN/expiry/clock, readiness and approval;
never bypass verification. No contributor inbound listener.

## Portable Linux deployment retained (not the accepted target)

For a separately approved persistent Linux host: confirm x86_64/ARM64 support,
resource limits, certificate and ingress policy. Same application flags,
build and five restricted role DSNs. Install source under /opt/ownio,
unprivileged ownio user with HOME=/var/lib/ownio, private state directory
0700 and files 0600, root-owned environment file /etc/ownio/central.env 0600,
immutable source/build; optional `ownio-central.service` template. Python
virtualenv .venv, pip install -r central/requirements.txt, pip check, frontend
npm ci/build. Task 021 local x86_64 environment only; ARM64 dependency/idle
memory must be measured on real target. If using Tailnet, use the above
explicit addresses and certs. If separately approved public VM access is
needed in future, setup with explicit private IPv4 bind and
`--advertise PUBLIC_HOST` (DNS or global IPv4; no wildcard bind), and
Connector `--remote` instead of `--tailnet`. Browser-trusted chain matching
public DNS/IP is mandatory; certificate issuance/renewal and any public
443/WSS ingress must be separately authorized. No public access in this
deployment decision. Do not run both Windows and Linux Central concurrently.

## Deployment acceptance and rollback (Task 022 only)

- Check actual TLS chain, hostname, approved tailnet device ACL and Windows
  firewall scope, port 8000 refused remotely, arbitrary Host/forwarded headers
  denied, login/registration/approval, secure cookies/CSRF, role isolation,
  logout, live snapshot/reconnect, owner account and private/shared inventory.
- Check Ubuntu outbound enrolled WSS, offline/online inventory, retained
  machine identity, local/personal/shared Playground streaming, API-key
  completion, quota/cancel/settlement and revocation; offline model handling,
  clean shutdown, no inferencing with all Connectors offline.
- Check unavailable authority/competing leader only in safe controlled
  environment; do not simulate destructive live outage. Record actual OS,
  reviewed SHA, idle CPU/RSS, network/TLS and native dependencies.
- Stop gracefully and independently verify leadership release before
  predecessor startup. If rollback, retain newer durable state and DB
  schema; restore compatible old LAN CA/listener and stopped Connector
  enrollment endpoint explicitly, preserve newer registry. Roll back only
  code/build to exact accepted 020D commit, never data or migration.
  If authority/recovery uncertain remain stopped, reconcile first.
- Full separate-account manual checklist and UX polish remain Phase 09.

## Task 021 public-access amendment — separate, opt-in deployment profile

The earlier private-only website is historical evidence, not the target public
developer experience. See the amendment (private implementation history retained)
for the revised route/authentication matrix, exact staging/rollback gates, and
isolated verification. The existing private profile and informational Vercel
config remain unchanged. **Do not activate Funnel or replace the historical
Preview during readiness work.** The public profile requires a supported
Ubuntu Central, the four optional public settings in `central.env.example`,
the additional loopback-only nginx template, and a separately staged Vercel
full-build configuration. Contributors and privileged management stay on the
private Tailnet. Do not use the unsupported Windows 10 1903 host.
