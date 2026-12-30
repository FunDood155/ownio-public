> **Reference note:** Standalone gateway reference, retained for its earlier workflow. The current production API is served by Central through scoped ingress; see [architecture](../docs/architecture.md) and [developer API](../docs/developer-api.md).

# Ownio · First API Gateway

This Linux service provides a text-only subset of the OpenAI Chat Completions
API. One Ubuntu account runs a single gateway against a dedicated local Ollama.
The desktop reaches it over SSH. Keep the playground and other Ollama clients
closed while serving. Read [Operations](OPERATIONS.md) before live acceptance.

## Install and test

From an existing checkout, use Python 3.14.4 and a separate environment. This
keeps the playground's dependency pins isolated.

```bash
git fetch origin
git switch --track origin/feat/003-first-api-gateway
python3 -m venv .venv-api
source .venv-api/bin/activate
python -m pip install -r gateway/test-requirements.txt
python -m pip check
python -m pytest -q -o asyncio_default_fixture_loop_scope=function tests
python -m compileall -q gateway tests playgrounds app.py
```

For a branch already checked out locally, use `git switch feat/003-first-api-gateway`
and `git merge --ff-only origin/feat/003-first-api-gateway`. For runtime alone
install `gateway/requirements.txt`. Tests use temporary private directories,
mock Ollama and real ASGI clients. Tested on Linux with Python 3.14.4, FastAPI
0.168.1, Uvicorn 0.58.0, HTTPX 0.28.1, Pydantic 2.14.4 and OpenAI Python
3.72.0. The SDK uses its own httpx2 transport. Live Ollama version and hardware
results must be recorded by the owner.

## Private administration

Use a private terminal without recording. Each create prints the secret once.
Transfer it through a private password manager. Use separate temporary consumer
keys for test clients. Labels are visible locally and should contain no secrets.

```bash
python -m gateway.keys create laptop --owner
python -m gateway.keys create desktop
python -m gateway.keys list
```

Use `python -m gateway.keys revoke KEY_ID` with the opaque ID. The registry
holds SHA-256 verifiers of 256-bit random credentials. The directory
`~/.ownio` must be owner-only (0700), on the local SSD with durable writes and
Linux file locks. Files are 0600. Never share, sync or commit this directory.
Keep the same user and home across launches. A missing or corrupt registry
fails authentication closed. Stop and investigate unexpected loss. Restore a
known-current private backup only after checking revocations. At 64 records
including revoked keys, stop service, retire all credentials, archive the
registry privately outside the active directory, and reissue fresh keys.
Preserve all other state, especially `inflight`. IDs are randomly generated.

After completing the runtime prerequisites in Operations, start one worker.

```bash
python -m uvicorn gateway.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log --no-proxy-headers --timeout-graceful-shutdown 10
```

Keep reload, debug tracing, body logging and HTTP wire logging off. The process
lock blocks concurrent instances sharing the state directory. Changing Linux
users or home directories defeats this boundary. Stop with Ctrl+C.

## Local checks

Open http://127.0.0.1:8000/docs in a private window. Swagger assets are bundled.
Use Authorize with only the secret, execute the example, then log out and close
the tab. Authentication persistence and remote validation are disabled. Prefer
curl or the SDK for SSE. Keep secrets and generated curl snippets private.

In a second Ubuntu Bash terminal, use an owner key to check status. Re-run the
hidden read with a consumer key for chat. Keep shell tracing off. The shell
builtin passes the header through stdin so curl arguments contain no secret.

```bash
set +x
curl --noproxy '*' -sS http://127.0.0.1:8000/health
read -rsp 'Owner key: ' ownio_key
ownio_call() {
  printf 'Authorization: Bearer %s\n' "$ownio_key" |
    curl --noproxy '*' --max-time 460 -sS -H @- "$@"
}
ownio_call http://127.0.0.1:8000/v1/models
ownio_call http://127.0.0.1:8000/v1/status
read -rsp 'Consumer key: ' ownio_key
ownio_call -N -H 'Content-Type: application/json' -d '{"model":"qwen3.5-2b","messages":[{"role":"user","content":"Define inference briefly."}],"max_tokens":64,"stream":true,"stream_options":{"include_usage":true}}' http://127.0.0.1:8000/v1/chat/completions
unset ownio_key
```

## Contract

* GET /health returns 200 for gateway liveness. Check reachable, ready and
  recovery separately. Ready checks discovery, residency, usable registry and
  lockout. It cannot guarantee a free slot, memory or model-specific support.
* GET /v1/models requires a bearer key. It intersects installed local tags with
  the allowlist. Creation time 0 means unavailable. Empty discovery is valid.
* GET /v1/status requires an owner key. It shows current observations, gateway
  activity and counters. Null means unknown or, for active, no dispatched job.
  A resident model can be idle. External residency requires operator inspection.
* POST /v1/chat/completions requires a key. Send model and messages on every
  turn. Messages have role and nonblank string content. An optional system
  message comes first, assistant and user text follow, and the last role must
  be user. Only stream (boolean, default false), stream_options.include_usage
  (boolean, streaming only), temperature (0–2, default 0.7), max_tokens
  (1–1024, default 512), and think (boolean, default false) are supported.
  SDK callers can use `extra_body={"think": True}`. No arbitrary options,
  tools, media, multiple choices, embeddings or Responses API.
* Limits are 32 KiB HTTP body including chunked input, 20 messages, 4 KiB per
  message and 8 KiB aggregate UTF-8. Admission estimates one token per byte plus
  256 template tokens, 32 per message including the answer and the requested
  output budget within 4,096. Templates and tokenization vary, so Ollama may
  truncate context. The gateway rejects over-budget input. Native response
  limits are 8 MiB metadata, 2 MiB chat stream, 256 KiB per line and 256 KiB
  total buffered answer and thinking text.
* Ownio requests a 5m keep-alive and boolean thinking support. Actual thinking
  appears separately as reasoning_content only on request. Stop and length
  are supported. An unknown finish reason fails the call. Usage is null if
  either count is unavailable. SSE uses data frames, assistant role, deltas,
  finish, optional usage with empty choices, then [DONE]. After headers, an
  upstream failure produces a data frame containing error and ends the stream
  without [DONE]. The tested SDK raises APIError. Discard partial replies.
  On network loss even an error frame may be undeliverable.
* Errors use error.message, type, code and param. HTTP 400 invalid input or
  thinking, 401 invalid/revoked credentials, 403 owner required, 404 unknown
  model, 413 oversized body, 429 key busy, 500 internal failure, 503 queue,
  state or runtime unavailable, and 504 deadline. Busy/full responses suggest
  a two-second retry delay. Inspect failures before manually resubmitting.

| Public ID | Required tag | Use |
| --- | --- | --- |
| qwen3.5-0.8b | qwen3.5:0.8b-q8_0 | Lightweight |
| qwen3.5-2b | qwen3.5:2b-q4_K_M | Fast |
| qwen3.5-4b | qwen3.5:4b-q4_K_M | Recommended |
| qwen3.5-9b | qwen3.5:9b-q4_K_M | Experimental, swap observed by owner |

Model selection is explicit. The original Qwen model cards list Apache-2.0
for [0.8B](https://huggingface.co/Qwen/Qwen3.5-0.8B),
[2B](https://huggingface.co/Qwen/Qwen3.5-2B),
[4B](https://huggingface.co/Qwen/Qwen3.5-4B) and
[9B](https://huggingface.co/Qwen/Qwen3.5-9B). Exact installed quantized
artifacts, digests and notices are unverified. Check each with
`ollama show --license TAG`, local provenance and applicable terms before
distribution or public service.

## Scheduling and telemetry

One active request and three FIFO waiters. Each key, including owner, gets
one outstanding request. The server factory accepts lower capacity, wait and
deadline values only. This is a per-key proxy until Phase 05 aggregates keys
by account. Queue time begins at reservation following authentication, input
and discovery. Dispatch repeats credential and eligibility checks. Revocation
rejects queued and future calls. Once generation starts, it may finish under
the original authorization. A revoked key cannot submit a follow-up.

Body deadline 10s, metadata 8s per call, HTTP connect 5s, idle read 60s,
queue 180s, dispatch through delivery 240s, error delivery up to 3s. Use a
460s client timeout and disable retries. A cancellation during possible runtime
work triggers [operator recovery](OPERATIONS.md). The session keeps no transcripts.

Status counts finalized chat attempts since process start. Received includes
all outcomes, accepted includes reserved calls. Completed means successful
delivery, failed means accepted with error, rejected means pre-admission error,
and cancelled covers disconnect/shutdown. Per-key and model groups use only
authenticated IDs and recognized models. Numeric timing and token fields are sums
with matching _samples denominators. Missing samples are unknown. Input/output
rates are tokens per runtime evaluation second. Queue, preparation, first answer,
inference and wall times use client monotonic seconds. Load duration uses runtime
nanoseconds. Five private JSONL files rotate at 5 MiB each, newest index 0.
Logs survive restarts and contain operational metadata only. Restrict backups
and remove retired logs under owner policy. A rising log_failures count signals
lost records. Check disk capacity and permissions.

References: [Ollama chat](https://docs.ollama.com/api/chat),
[thinking](https://docs.ollama.com/capabilities/thinking),
[OpenAI chat](https://developers.openai.com/api/reference/resources/chat)
and [Python SDK](https://github.com/openai/openai-python).
