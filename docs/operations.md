# Self-hosting and operations (V7)

Use this guide to plan a **separate authorized installation** or to navigate
the owner-operated deployment. It is not a generic production provisioning
script. Do not use live credentials, alter production infrastructure, or
start another Central instance while verifying documentation. The last
recorded production topology is Ubuntu Central plus Vercel, not the
historical Windows Central plan.

## Prerequisites

- Supported Python 3.12+ on Central and Connector, Node.js >=22.13 for
  frontend builds. Review actual platform support, resources and network.
- PostgreSQL at the exact managed schema history **[1, 2, 3, 4, 5, 6, 7]**;
  existing approved Supabase session pooler for the owner installation.
- A supported owner-controlled persistent host and separately approved
  contributor hardware running Ollama with licensed, capacity-appropriate
  models. No model downloads or real inference are implied by setup.
- A private Tailscale network and authorized ACLs, verified HTTPS and
  dedicated private Connector WSS certificates. Nginx and any public
  ingress are explicitly reviewed; Ollama and Central REST remain loopback.
- An approved Vercel project/domain for the optional public frontend,
  separate from the inference/runtime host.

## Build and test locally

From the repository root, in isolated virtual environments with no live
configuration:

```bash
python -m venv .venv-central
. .venv-central/bin/activate
python -m pip install -r central/requirements.txt
python -m pip check
deactivate

python -m venv .venv-connector
. .venv-connector/bin/activate
python -m pip install -r connector/requirements.txt
python -m pip check
deactivate

cd frontend
npm ci
npm run lint
npm test
npm run build
```

The normal build targets the Central-served frontend (`dist/`).
`npm run build:cloud` builds the public cloud frontend (`dist-cloud/`)
with the reviewed `VITE_OWNIO_CONSOLE_ORIGIN` (publicly visible origin, not a
secret) and correct cloud routing configuration; `npm run build:public`
builds a standalone informational site (`dist-public/`). For an offline
build check, use a synthetic HTTPS origin, not a real host. Cloud production
requires the full reviewed templates, not simply the standalone public
build or the historical minimal preview template. All runtime proofs must
remain server-side.

## Database and authority gate

The [migration set](../central/managed/migrations/) is immutable in this task.
The owner installation previously reported schema history [1–7]. A new
installation or existing instance upgrade requires a separate authorized
database preparation, backup and verified migration plan; test in disposable
PostgreSQL first. Do not execute migrations against the existing service,
reapply an already recorded migration, or use old V2 migrate/bootstrap
instructions. V7's online CLI intentionally refuses unauthorized migration.

The five distinct runtime logins are configured through the following names
(see [central.env.example](../deploy/central.env.example)). Values are never
included here.

| Environment variable | Authority |
| --- | --- |
| `OWNIO_DATABASE_URL` | Restricted Central runtime/leader |
| `OWNIO_AUTH_DATABASE_URL` | Authentication |
| `OWNIO_WORKER_DATABASE_URL` | Worker |
| `OWNIO_REGISTRY_DATABASE_URL` | Registered infrastructure |
| `OWNIO_CLEANUP_DATABASE_URL` | Cleanup |

Use verified TLS, same approved database/session pooler, distinct users and
exact role grants from the accepted migration/authority procedures. Keep
`OWNIO_BOOTSTRAP_DATABASE_URL` separate/offline for explicitly approved
bootstrap/recovery; do not use migration/admin authority in online Central.
Verify schema, authority, no unsettled work/recovery state, advisory lock
release and exact service configuration before startup. The V7
`python -m central.managed check` validates configured database authority;
run it only on an explicitly authorized stopped or disposable environment
with the correct settings (it opens actual connections, unlike a build).

Read 020 integration (private implementation history retained) and
020D session-pooler leader compatibility (private implementation history retained).
Preserve explicit post-connect application identity and advisory locking;
never bypass `identity_changed`, leader-held or restricted role errors.

## Central, Connector and network

The latest owner deployment was verified on Ubuntu, with a private HTTPS
console and private Connector WSS, Central REST on loopback and a separate
secured public inference/short-control ingress. Vercel does not participate
in the private Connector network. The detailed owner-approved procedure is
022 production (private implementation history retained); security
contract is 021 correction (private implementation history retained).
Those historical records are operator-only and may contain environmental
identifiers; do not publish their raw content or copy their values into a new
installation.

- Only after stopped-host preflight and explicit approval, start the one
  Central instance with its approved environment (cloud deployment uses
  `python -m central --cloud`). The
  [systemd example](../deploy/ownio-central.service) is a template, not
  an instruction to overwrite an existing service.
- Provision/enroll contributors using current owner-approved workflows and
  private state. Use verified CA fingerprint, strict TLS and authorized
  endpoint; preserve enrolled identities during endpoint/trust rotation.
  An already provisioned managed Connector uses
  `python -m connector serve-policy`; review
  [Connector CLI](../connector/__main__.py) and 017 operations (private implementation history retained).
  Do not start legacy Connector mode against V7 or expose loopback Ollama.
- Render [private Nginx template](../deploy/ownio-nginx.conf.example)
  and [public ingress template](../deploy/ownio-public-nginx.conf.example)
  only with approved network/certificate configuration. Use protected
  configuration files and `nginx -t` (not `nginx -T`, which can print
  secrets). Never bind unrestricted REST, Connector WSS or Ollama to public
  interfaces. Dedicated HTTPS ingress is a narrowly scoped Funnel route,
  not public raw runtime access.
- Keep `OWNIO_PUBLIC_ORIGIN` and `OWNIO_PROXY_SECRET` for the approved
  private proxy; the V7 corrected cloud flow additionally requires
  `OWNIO_WEB_ORIGIN`, `OWNIO_INGRESS_ORIGIN`,
  `OWNIO_INGRESS_PROXY_SECRET` and `OWNIO_BFF_SECRET` together. Independent
  injected proofs, exact origins/Host, no wildcard CORS, no secret-bearing
  frontend envs. The BFF proof alone belongs in protected server-side Vercel
  env where required; no DB DSNs, private CA keys or runtime credentials.
- Use the reviewed [full Vercel template](../deploy/vercel-full.json.example)
  rendered privately and checked for exact short-route allowlist. Never
  substitute a catch-all bridge or proxy long streams through Vercel.

## Safe lifecycle and troubleshooting

Before changes: verify exact source/release, archive protected config,
private state and rollback target; check authorization, drain queued/running
work and stop Central/Connectors cleanly as the relevant runbook directs.
Check no unresolved leases, operation/registry/recovery markers, or active
leader before starting a single instance. Do not reset state or bypass
recoveries. After authorized startup: check role/leader verification,
private health, WSS enrollment, actual catalog, exact socket exposure,
authorized allowlisted public/denied routes and TLS. Use synthetic checks
first; real inference only with owner permission.

| Symptom | Safe next step |
| --- | --- |
| Database schema/role/identity error | Stop; inspect sanitized failure code and known schema/role/leader preflight. Review 020/020D; never elevate runtime grants. |
| Model offline/no capacity | Check authorized fleet status, local runtime and link on the assigned machine; no implicit model download or rerouting around policy. |
| Public site works but API fails | Check owner service/network availability, exact approved ingress URL, proof and origin config privately; don't expose alternate ports or bypass TLS. |
| Session/stream disappears | Check task/release provenance, explicit authentication failures, availability and deadlines. |
| Canonical console/admin trailing slash returns 404 | Use exact approved non-trailing-slash path; administration remains on private network. Do not expand routing without review. |

For rollback, use a separately approved previous READY deployment with its
matching privately retained configuration and compatible Central/Connector
state. Task 026 retained the verified previous deployment reference in the
private release report. Preserve the known-good release and
configuration too; no rollback by guessing a tag, recreating a deployment
or resetting a database. When uncertain, stop public ingress and use the
approved recovery process.
