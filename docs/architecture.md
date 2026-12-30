# Architecture and trust boundaries

Ownio coordinates developer access and independently managed local inference
machines through one active Central scheduler. The [README diagram](../README.md#architecture)
shows the topology; this guide expands the trust boundaries. For the current
deployment and verification record, see [operations](operations.md) and
[status](project-status.md).

## Logical components

| Component | Responsibility |
| --- | --- |
| React/Vite frontend | Public informational site and authenticated developer workspace, plus private contributor and administration console routes. |
| Vercel | Static cloud frontend and short, explicitly allowlisted browser control bridge. It does not run Central, store personal inference keys in frontend code, or hold inference streams. |
| Dedicated HTTPS ingress | Approved public API routes and Playground inference only, via a bounded proxy and exact paths/methods; separate from the private full console. |
| Central | FastAPI REST/SSE, identity and sessions, API authentication, model catalog, admission/quota reservation, scheduler, distributed management, request reporting and lifecycle/recovery. |
| PostgreSQL | Durable account/credential verifiers, governance, model registry, quotas, admission/request metadata, audits and other managed state. Existing Supabase session pooler; distinct restricted runtime, authentication, worker, registry and cleanup identities. |
| Connector | Enrolled agent with machine-specific credentials and verified private TLS; advertises hardware/model state, serves eligible requests, executes only authorized bounded operations, and reports lifecycle events. |
| Ollama | Local runtime on the contributor machine. It is accessed locally by Connector; it is not an internet-facing API. |

## Public browser and API request paths

1. The browser loads the Vercel site over HTTPS. A short-control bridge
   supports a narrow allowlist of browser account actions and public catalog
   access; Central validates sessions and permission on each request. Bridge
   and ingress proofs are separate server-side secrets.
2. For Playground inference, an authenticated browser requests a short-lived
   (30-second), single-use capability bound to the exact request body and
   endpoint. The browser submits the specified request directly to dedicated
   ingress, with that capability, without receiving a reusable inference API
   key or forwarding the account session cookie to ingress. Central
   reauthorizes admission. Failed/replayed/expired or mismatched capabilities
   are rejected.
3. An external API client instead sends a personal bearer API key directly to
   the approved ingress. Keys are revocable and scoped to an account; the
   server enforces identity, account state and access on admission.
4. The request is validated and admitted only if the applicable routing,
   model, quota and capacity rules allow it. Central schedules eligible
   work; an enrolled Connector pulls/receives it over authenticated private
   WSS and performs inference against loopback Ollama. Responses, including
   SSE streaming when requested, return through Central and ingress.
5. Central records request lifecycle and accounting metadata. Prompt and
   response bodies are excluded from ordinary request history/logging by
   default. Local optional Playground history is a separate browser storage
   feature; it is not encryption or a guarantee of content confidentiality.

The public canonical website does not directly serve the external
`/v1/*` API. The dedicated ingress exposes only the approved paths; the
private owner status endpoint, administrative routes, Connector WSS,
health/schema/docs endpoints and raw runtime are not public.

## Private control plane

Owner, Administrator and Contributor are distinct server-enforced
authorities, not UI flags. Contributors manage their own approved machines;
shared/public and private participation depend on approved policy and model
availability. Administrators operate within granted permissions; owner
exclusive emergency and governance controls remain separate. The private
management HTTPS and Connector WSS routes require an authorized Tailnet and
authenticated application credentials, with certificates verified. The
public browser bridge does not forward arbitrary management requests.
Private resources must not become visible through shared catalog, requests,
analytics or live subscriptions.

## Availability and safety

- One active Central leader and PostgreSQL advisory lock protect scheduling;
  restricted roles and identity/connection checks are fail-closed.
- Requests have explicit input, output, queue, concurrency, wait and
  inference limits. Cancellation, disconnection, offline infrastructure,
  revoked keys and obsolete operations are handled conservatively.
- Capacity and quota policies are server-side, per account and bounded;
  shared/private routing and priority/fairness rules are not unrestricted
  access to contributor hardware.
- Host, database, networking and local model availability constrain the
  service. No multi-Central HA, unlimited inference or uptime SLA is implied.

## Source references

- [Public ingress and capability](../central/public_access.py),
  [cloud bridge](../central/cloud.py), [gateway schemas](../gateway/schemas.py).
- [V7 managed API](../central/managed/api.py),
  [routing](../central/managed/routing.py),
  [policy](../central/managed/policy.py),
  [database](../central/managed/db.py) and
  [migrations](../central/managed/migrations/).
- [Connector agent](../connector/agent.py) and
  [frontend source](../frontend/src/).
- 021 corrected architecture (private implementation history retained),
  022 production (private implementation history retained) and
  020D leader identity (private implementation history retained).
