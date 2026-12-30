# Developer API

Ownio implements a selected OpenAI-compatible **text inference** surface, not
the complete OpenAI API or a promise of compatibility with every SDK feature.
Use the approved base URL shown by the developer integration guide.

## Account and authentication

Register on the [public website](https://ownio-delta.vercel.app), obtain account
approval, sign in and create a personal API key. The secret appears at issuance;
keep it in private local storage or an approved secret manager. Revoke keys
that are no longer needed or suspected compromised. Account session cookies
and invocation API keys have different purposes. Do not use browser-managed
Playground capabilities as reusable API credentials.

Use `Authorization: Bearer <API_KEY>` over verified HTTPS. Never use
`curl -k`, put a real key in Git, ship it in client-side code, or log headers.

## Supported public endpoints

| Method / path | Meaning |
| --- | --- |
| `GET /v1/models` | Discover models visible to the authenticated requester. Availability can change before admission. |
| `POST /v1/chat/completions` | Text chat response or server-sent event stream, subject to policy and capacity. |

`GET /v1/status` is a private owner-authorized status surface, not a
public developer API. Management, internal health and arbitrary upstream
Ollama routes are not supported on public ingress.

## Example

Bash; replace the deliberately invalid URL with the approved ingress base
ending in `/v1`. Keep shell tracing off. Enter the key interactively, and
use a model ID from discovery (the example model is illustrative).

```bash
set +x
OWNIO_API_BASE='https://api.example.invalid/v1'
read -r -s -p 'Ownio API key: ' OWNIO_API_KEY; printf '\n'
printf 'Authorization: Bearer %s\n' "$OWNIO_API_KEY" |
  curl -fsS -H @- "$OWNIO_API_BASE/models"
printf 'Authorization: Bearer %s\n' "$OWNIO_API_KEY" |
  curl -fsS -H @- -H 'Content-Type: application/json' \
    "$OWNIO_API_BASE/chat/completions" \
    --data '{
      "model":"qwen3.5-2b",
      "messages":[{"role":"user","content":"Explain queues in one sentence."}],
      "max_tokens":64,
      "temperature":0.7
    }'
```

A non-streaming success returns a JSON chat completion with choices, finish
reason and usage where supported by the runtime/accounting path.

### Streaming

```bash
printf 'Authorization: Bearer %s\n' "$OWNIO_API_KEY" |
  curl -fsS -N -H @- -H 'Content-Type: application/json' \
    "$OWNIO_API_BASE/chat/completions" \
    --data '{
      "model":"qwen3.5-2b",
      "messages":[{"role":"user","content":"Explain queues in one sentence."}],
      "max_tokens":64,
      "stream":true,
      "stream_options":{"include_usage":true}
    }'
unset OWNIO_API_KEY
```

Read SSE chunks incrementally; check for errors, finish reason and the
terminal `[DONE]` event. A dropped connection or incomplete stream is
not a confirmed successful completion. Do not blindly retry a request that
might have been admitted or charged.

## Request constraints

The accepted [schema](../gateway/schemas.py) strictly validates text
messages and rejects unknown fields.

- `model`: nonempty model ID (up to 128 characters).
- `messages`: 1–20, roles `system` (first only), `user`, `assistant`;
  last message must be user; nonblank text only. Per-message limit 4,096
  UTF-8 bytes and aggregate maximum 8,192 bytes, further constrained by
  the conservative admission check below.
- `max_tokens`: integer 1–1,024 (default 512); `temperature`: 0–2
  (default 0.7). Model-dependent `think` is optional (default false).
- Conservative request estimate: total content bytes + 256 +
  32 × (message count + 1) + max_tokens must not exceed 4,096.
  This is a gateway admission budget, not a guarantee of model context.
- `stream` defaults false. `stream_options` is allowed only with
  streaming, with boolean `include_usage`.
- Images, embeddings, tools, files, arbitrary upstream runtime parameters
  and full OpenAI API feature parity are not part of this contract.

## Quotas, errors and privacy

Quotas are account-based across a user's keys; applicable model/route,
shared/private policy, priority and capacity are server-controlled.
Consult current account capacity and catalog instead of hardcoding a
global allowance. Queueing, inference duration and concurrency are bounded.

| HTTP status | What to check |
| --- | --- |
| 400 | Supported fields, model, message shape and request budget. |
| 401 | Missing, invalid, expired or revoked credentials. |
| 403 | Account or route authorization. |
| 413 | Request body too large. |
| 429 | Quota or concurrent account capacity; honor Retry-After when supplied. |
| 503 | Model/offline infrastructure, queue capacity, maintenance or unavailable upstream. |
| 504 | Bounded request/upstream timeout. |

Ownio returns structured error codes; inspect the returned code rather than
assuming all errors sharing a status have the same cause. An offline model
can appear in the catalog without being eligible for inference at that time.
Prompt and response content is excluded from server request metadata by
default. Browser Playground history may be stored locally; clear/disable it
on shared devices. See [status](project-status.md) for retention and known
verification boundaries.
