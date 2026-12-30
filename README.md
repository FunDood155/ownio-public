# Ownio

**Your models. Your infrastructure.**

Ownio is a self-hosted AI inference platform that turns independently managed
hardware running local language models into an authenticated developer API.
It was built to demonstrate the infrastructure behind an inference provider:
identity, request admission, bounded scheduling, model routing, distributed
workers, observability and operations—not just a chat interface around Ollama.

[Visit Ownio](https://ownio-delta.vercel.app) · [Developer API](docs/developer-api.md) ·
[Architecture](docs/architecture.md) · [Self-hosting](docs/operations.md) ·
[Project status](docs/project-status.md) · [Release notes](docs/release-notes.md)

The public website is hosted on Vercel. Dynamic features and actual inference
depend on an owner-operated Ubuntu host, its network and available contributor
machines. Accounts are approval-gated. This is a personal infrastructure
project, not a commercial service or a guarantee of continuous availability.

![Developer overview with synthetic usage, availability and activity data](docs/assets/developer-overview.webp)

## What Ownio implements

| Area | Capabilities |
| --- | --- |
| Developer API | Revocable personal API keys; selected OpenAI-compatible model discovery and text chat completions, with streaming and non-streaming responses. |
| Inference | Central admission, per-account quotas, bounded input/output and queues, routing to eligible online models, fair scheduling, cancellation and failure handling. |
| Developer workspace | Playground, model catalog, key management, integration examples, request metadata, analytics, CSV export and account settings. |
| Contributor workspace | Approved enrollment, machine inventory, model availability, shared/private participation and scoped runtime controls. |
| Administration | Account and contributor reviews, infrastructure and catalog governance, authorized reports, audits, platform controls; owner-exclusive authority for sensitive governance and emergency operations. |

Request metadata and token charges support reporting without logging prompt
and response bodies by default. Browser Playground history is an optional
local feature, distinct from server request history.

## Architecture

![Ownio architecture: public HTTPS ingress, private management, Central, restricted PostgreSQL and enrolled Connector hardware](docs/assets/architecture.svg)

Vercel serves the public frontend and short control requests, not the persistent
inference process or long-running streams. Dedicated secured ingress handles
direct API requests and request-bound, single-use Playground capabilities.
Administration and contributor management retain the private network boundary.
Central uses separately restricted database identities; enrolled Connectors
reach Central over private authenticated WSS. Ollama remains local to each
machine. See [architecture and trust boundaries](docs/architecture.md).

**Stack:** Python 3.12+, FastAPI, Uvicorn, PostgreSQL (Supabase), psycopg,
Argon2, WebSockets, React, TypeScript, Vite, Tailwind CSS, TanStack Query,
Recharts, Ollama, Tailscale, Nginx and Vercel.

## Interface

These are actual application captures from isolated synthetic fixtures on the
accepted Task 027 code, not live account records or production measurements.
The examples also exercise intentionally long demo names and offline states.

| Playground | Models |
| --- | --- |
| ![Playground ready for a text conversation with a selected demo model](docs/assets/playground.webp) | ![Model catalog with available and offline synthetic models](docs/assets/model-catalog.webp) |
| **Analytics** | **Request history** |
| ![Analytics with synthetic filters, usage chart and quota summaries](docs/assets/analytics.webp) | ![Request-history table with synthetic request outcomes](docs/assets/request-history.webp) |
| **Contributor machines** | **Administration** |
| ![Contributor machine cards with synthetic enrollment and offline status](docs/assets/contributor-servers.webp) | ![Administration dashboard with synthetic review queues and platform health](docs/assets/administration.webp) |

## Get started

### Use the hosted platform

1. Visit the public website and register or sign in. Wait for approval if
   registration is pending.
2. Open the developer console at [the canonical console path](https://ownio-delta.vercel.app/console)
   (no trailing slash). Discover available models and create a personal API
   key under API keys; save its secret privately when issued.
3. Obtain the approved API base URL from the integration guide. Use HTTPS
   directly against that ingress, not the public website's Vercel URL.

Example for Bash; the URL is intentionally non-working until replaced with
your approved API base (ending in `/v1`). Replace the model ID with a result
from authenticated discovery. Enter your real key only at the hidden prompt.

```bash
set +x
OWNIO_API_BASE='https://api.example.invalid/v1'
read -r -s -p 'Ownio API key: ' OWNIO_API_KEY; printf '\n'
printf 'Authorization: Bearer %s\n' "$OWNIO_API_KEY" |
  curl -fsS -H @- "$OWNIO_API_BASE/models"
printf 'Authorization: Bearer %s\n' "$OWNIO_API_KEY" |
  curl -fsS -H @- -H 'Content-Type: application/json' \
    "$OWNIO_API_BASE/chat/completions" \
    --data '{"model":"qwen3.5-2b","messages":[{"role":"user","content":"Explain queues in one sentence."}],"max_tokens":64}'
unset OWNIO_API_KEY
```

Only selected OpenAI-compatible endpoints and fields are supported; model
availability and capacity are not guaranteed. See the
[API guide](docs/developer-api.md) for streaming, errors, limits and privacy.
Never place keys in frontend code, repositories or logs.

### Self-host

Ownio separates Central, contributor hardware and the frontend. Running your
own instance requires supported Python/Node versions, a PostgreSQL database at
the exact V7 schema, restricted role provisioning, a trusted private network,
TLS and approved hardware/model licenses. Start with the
[operator guide](docs/operations.md); do not expose the raw runtime, reuse
production credentials or run migrations against an existing database by
following a generic quickstart.

## Repository map

| Path | Purpose |
| --- | --- |
| [`central/`](central/) | Central service, V7 managed identity, scheduling, reporting, migrations and distributed management |
| [`connector/`](connector/) | Enrolled hardware agent and local-runtime operations |
| [`gateway/`](gateway/) | Shared API schema/runtime components and earlier standalone gateway |
| [`frontend/`](frontend/) | Public website, developer, contributor and administration UI |
| [`deploy/`](deploy/) | Deployment templates and historical runbooks |
| [`tests/`](tests/) / [`frontend/tests/`](frontend/tests/) | Isolated service, database and browser verification |
| [`playgrounds/terminal/`](playgrounds/terminal/) | Earlier terminal playground, retained for its standalone workflow |
| [`docs/`](docs/) | Architecture, API guide, operations and release documentation |

## Status and license

This is the public source snapshot of Ownio v1.0.0, with the private
operational history omitted. Availability of the hosted demo depends on
the operator-controlled host. Some physical hardware and live reporting
verification remain outstanding. See [verification and limitations](docs/project-status.md).

Ownio is licensed under the [MIT License](LICENSE).
Third-party font notices remain in [frontend/licenses](frontend/licenses/).
