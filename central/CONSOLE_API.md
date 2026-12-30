> **Reference note:** Historical console API contract; current V7 route definitions and permissions in source take precedence. See [architecture](../docs/architecture.md) and [developer API](../docs/developer-api.md).

# Developer Console contracts · managed Central v2

> **Historical guide:** This document predates the current Phase 07 V3 managed application. For exact V7 startup, restricted roles, migration prerequisites and local acceptance, use the Task 020 runbook (private implementation history retained). Do not execute legacy V2 operational or migration commands against V3.

## Browser boundary

Use the existing Central origin `http://127.0.0.1:8000` for local development.
Reserve `/console/` for later UI routes and its assets. Keep `/docs`, `/assets`,
`/openapi.json`, `/health`, `/public/`, `/account/` and `/v1/` out of any SPA fallback.
This change serves no UI. No CORS relaxation, direct database or Connector calls are needed.

Send JSON POST to `/account/browser/{op}` with browser-managed same-origin
credentials and `X-Ownio-CSRF: 1` on **every** operation, including login and logout.
The header forces a cross-origin preflight. The server also requires exact Origin
and Host and rejects cross-site fetch metadata, duplicate session cookies and Authorization.
HTTP is restricted to the IPv4 loopback client and literal loopback host and port above.
Cookies are host-only, HttpOnly, SameSite Strict, Path=/account/browser, Secure
on HTTPS and expire after 43,200 seconds with no sliding renewal. Use a trusted
local browser profile. Cookies are shared across ports on the same host, so avoid
untrusted listeners. Never proxy the HTTP exception to a public origin.
A future non-loopback deployment requires a separately reviewed exact HTTPS
origin, Secure-only cookies and trusted transport configuration. It is currently denied.

Example browser exchanges (payloads only). The browser supplies Origin and cookies.

```http
POST /account/browser/login
Content-Type: application/json
X-Ownio-CSRF: 1

{"username":"<username>","password":"<password>"}
```

```http
POST /account/browser/playground
Content-Type: application/json
X-Ownio-CSRF: 1

{"model":"<approved-id>","messages":[{"role":"user","content":"<text>"}],"stream":true,"stream_options":{"include_usage":true}}
```

Login returns only `expires_in`. Refresh calls `me` with {}. Logout revokes
the current verifier and clears the cookie. Clear account state on logout or
401. Preserve unsent drafts separately by validated account UUID. Never persist
secrets in scripts, URLs, telemetry or browser storage. A 503 does not establish
logout. Retry safe reads with capped backoff. Reconcile ambiguous writes before retrying.

Existing non-browser clients use POST `/account/{op}` without Origin or cookies.
Login issues the existing bearer session. Send `Authorization: Bearer <session>`
on protected operations. The console cookie cannot authorize those routes.
External GET `/v1/models` and POST `/v1/chat/completions` still require a developer
API key held on the developer's server. Privileged status remains separate.

## Operations

Supply {} where no fields are listed. Strict JSON limit 8 KiB except Playground
(32 KiB). Successful mutations return `{"ok":true}` unless specified.
All personal reads derive ownership from the session. Browser operations never
accept a target account or grant administrative actions.

| Operation | Input and result |
|---|---|
| register | display_name, username, password, confirmation. Returns pending. No email flow. |
| login, logout | username and password for login. Only active approved accounts sign in. |
| me | id, immutable username, display_name, role, status, permissions, created |
| profile | display_name, trimmed 1–64 printable characters |
| password | current, password, confirmation. Owner 13–128, others 14–128, existing strength checks. Keeps current session and keys, revokes other sessions. |
| keys | Optional offset, pages of 50. id, key_ref, label, created, expires, revoked, last_inference_at. Null last use means unknown or never admitted since upgrade. |
| key-create | label, optional days 1–365. Returns id and one-time secret. Default five active keys, account overrides apply. |
| key-rename, key-revoke | Full id, plus label for rename. Display key_ref is the first 12 UUID hex characters. Labels use 1–48 ASCII letters, digits, spaces, periods, underscores or hyphens. |
| usage | limits, used, remaining for rpm, daily, tokens, keys. used.reset_utc, rpm_retry_utc, reservation, outstanding and quota_eligible. |
| catalog | Same projection as public GET /public/catalog |
| playground | Same validated Chat input, JSON or SSE output as the external chat subset |
| request | id from X-Request-ID. Single owned request or 404. |
| requests, analytics, export | Common filters below. JSON page, complete aggregates or UTF-8 CSV attachment. |

Public catalog contains `as_of`, `state`, `settings` and `models` with id,
state, observed_at, inventory_age_s and supported think values or null.
Public IDs require explicit publication, an authorized server assignment, current
credential policy and trusted Connector approval. Disconnected models can remain
offline using last inventory. After Central restart, wait for a trusted heartbeat.
Disabled or unapproved IDs are omitted. No inventory yields unknown. Available
means at least one compatible idle replica, busy indicates occupied capacity.
Stale, offline and unavailable are distinct. Treat network errors or expired
observations as unknown and refresh before generation. No uptime guarantee.

## Execution and accounting

Use 1–20 nonblank text messages, optional system first, user or assistant thereafter,
ending in user. UTF-8 content is limited to 4096 bytes each, 8192 combined.
Combined bytes + 256 + 32 × (message count + 1) + max_tokens must fit 4096.
Temperature 0–2 defaults to 0.7. max_tokens 1–1024 defaults to 512.
think and stream default false. Only request stream_options.include_usage for SSE.
Lock the chosen model for each generation. Revalidate edited context and each
new model. Every submission uses the same account limits, queue and priority.

JSON includes choices, finish_reason and nullable usage. SSE sends role and
content or reasoning_content deltas, finish reason, optional usage and [DONE].
Measure browser latency from send until the first nonempty content delta.
An error event after HTTP 200 or missing [DONE] means incomplete delivery.
Abort disconnects the client. Never silently replay an ambiguous request.
Poll request detail briefly for settlement. Early refusals may have no durable row.

Outstanding is null or contains id, source, model, outcome (queued or running),
charged and provenance. Running includes preparation. Quota eligibility excludes
service availability. Reserve 5120 tokens at admission. Pre-dispatch release
does not refund an accepted request count. Measured charges use input plus
output. Uncertain dispatched work retains the conservative budget. A rolling
60-second RPM limit spans UTC midnight. Daily usage follows admission day.
Retry-After is a backoff hint. Check quota and outstanding state first.

## Reports

Use period today, 7d, 30d (default) or custom with inclusive UTC start and end
dates (YYYY-MM-DD, up to 30 calendar days). Presets include today. Optional
filters are model, key_id (full UUID), source (api or playground) and outcome
(queued, running, completed, failed, cancelled or rejected). For example
`{"period":"7d","source":"api","outcome":"completed"}`.

The UTC admission window is [start, end_exclusive). Metadata includes as_of,
retention_floor, account_created and partial when the account began within the
window. Older windows fail with outside_retention. Cleanup removes terminal
records after 30 days by end time. Missing historical measurements stay null.
Reports cover retained admissions, including rejected rows where recorded.
Quota usage excludes rejected rows. Labels reflect current names.

- requests returns items and next. Repeat the same filters with as_of and
  cursor set to next until null. Each page has at most 50 rows ordered by
  descending admission timestamp then UUID. Reuse as_of within 15 minutes to
  exclude later admissions. Status and labels can still change between reads.
- Detail and items expose id, admitted, ended, source, key_id, key_ref, label,
  model, outcome, code, status, finish_reason, prompt_tokens, completion_tokens,
  total_tokens, charged, provenance and timings. Queue, preparation, inference,
  first visible runtime content and gateway wall time use seconds (_s).
  load_ns uses nanoseconds. input_tps and output_tps use tokens per second.
  These are server measurements. Browser-visible delay includes transport.
- analytics returns totals, days, models, keys, sources and outcomes from one
  statement. Filter by key_id for personal key activity. Counts, token sums,
  measured_samples, avg_wall_s, avg_inference_s and their sample counts cover
  every match. Null values are excluded from averages. More than 5000 groups
  returns 413 narrow_report.
- export uses one query snapshot including at most 10,000 rows. It refuses larger
  matches with 413 narrow_export. Narrow the range or filters. X-Ownio-As-Of,
  X-Ownio-Start, X-Ownio-End and X-Ownio-Partial describe coverage. CSV quotes
  fields and prefixes formula-like strings with an apostrophe.

Errors carry error.code and X-Request-ID. Handle 400/413 validation, 401
authentication, 403 authorization or origin, 404 missing, 409 conflicts,
429 throttling, 503 unavailable and 504 timeout. Never display raw diagnostics.
