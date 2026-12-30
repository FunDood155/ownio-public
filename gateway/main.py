"""The ASGI response owns the slot through the last downstream write."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager, suppress, nullcontext
from time import monotonic
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect
from swagger_ui_bundle import swagger_ui_path

from playgrounds.terminal.ollama import ORIGIN, OllamaError

from .inference import Completion, Runtime, sse
from .keys import STATE, Fault, authorize, credential, lock, read_keys
from .metrics import Metrics
from .scheduler import Scheduler
from .schemas import MODELS, Chat, envelope, strict_json


def classify(exc):
    if isinstance(exc, Fault):
        return exc
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return Fault(504, "timeout")
    if isinstance(exc, (OllamaError, httpx.HTTPError, UnicodeError)):
        return Fault(503, "runtime_unavailable")
    return Fault(500, "internal_error")


def failure(error, request_id):
    if error.code == "central_lease_lost":
        error = Fault(503, "database_unavailable")
    headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
    if error.status == 429 or error.code == "queue_full":
        headers["Retry-After"] = "2"
    if error.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(envelope(error), status_code=error.status, headers=headers)


def bearer(request):
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or "ownio_console" in request.cookies:
        raise Fault(401, "invalid_key")
    return credential(headers[0])


def authenticate(request):
    digest = bearer(request)
    return digest, authorize(request.app.state.root, digest)


async def parse(request, expected_digest=None):
    body = bytearray()
    async with asyncio.timeout(10):
        async for chunk in request.stream():
            if len(body) + len(chunk) > 32768:
                raise Fault(413, "body_too_large")
            body.extend(chunk)
    if expected_digest is not None and not hmac.compare_digest(hashlib.sha256(body).hexdigest(), expected_digest):
        raise Fault(403, "invalid_request")
    try:
        chat = Chat.model_validate(strict_json(body.decode()))
    except (ValueError, RecursionError):
        raise Fault(400, "invalid_request") from None
    if not getattr(request.app.state.control,'fleet',None) and chat.model not in MODELS:
        raise Fault(404, "unknown_model")
    return chat


async def disconnect(receive):
    while (await receive())["type"] != "http.disconnect":
        await asyncio.sleep(0)


class ChatResponse(Response):
    def __init__(self, playground=None, expected_digest=None):
        super().__init__()
        self.playground = playground
        self.expected_digest = expected_digest
        self.record = {"id": uuid4().hex}
        self.started = False
        self.finished = False

    async def process(self, request, send):
        state = request.app.state
        control = state.control
        async def emit(data, final=False):
            if not self.started:
                kind = "text/event-stream" if chat.stream else "application/json"
                headers = {"content-type": kind, "cache-control": "no-store",
                           "x-request-id": self.record["id"]}
                await send({"type": "http.response.start", "status": 200,
                            "headers": [(k.encode(), v.encode()) for k, v in headers.items()]})
                self.started = True
            body = data if chat.stream else json.dumps(data).encode()
            await send({"type": "http.response.body", "body": body, "more_body": not final})
            self.finished = final

        if getattr(control, 'fleet', None):
            from central.managed.routing import selector
            proof = self.playground or bearer(request)
            chat = await parse(request, self.expected_digest)
            self.record.update(source='playground' if self.playground else 'api', model=chat.model)
            reply = Completion(chat, self.record['id'], emit)
            return await state.scheduler.run(proof, chat, self.record, selector(request.headers), reply)

        if control:
            if self.playground is None:
                digest = bearer(request)
                user = await asyncio.to_thread(control.authenticate, digest)
                self.record.update(source="api", key_id=user["key_id"].hex)
            else:
                digest = self.playground
                user = await asyncio.to_thread(control.play_user, digest)
                self.record.update(source="playground", key_id=None)
            self.record["account_id"] = user["id"].hex
        else:
            digest, key = authenticate(request)
            self.record["key_id"] = key.id
        chat = await parse(request, self.expected_digest)
        self.record["model"] = chat.model
        principal = self.record.get("account_id", self.record["key_id"])
        state.scheduler.check_capacity(principal, chat.model, chat.think)
        await state.runtime.eligible(chat.model)
        await asyncio.sleep(0)  # Allow an already queued disconnect to cancel before reservation.

        if control:
            watch_id = self.record["id"]
            await control.reserve_account(digest, self.record)

        def recheck():
            if control:
                blocked = not control.serving or chat.model in control.flags.get("disabled", ())
                if not control.online or (not self.record.get("dispatched") and blocked):
                    raise Fault(503, "inference_unavailable")
                if control.valid.get(watch_id) is None:
                    raise Fault(401, "invalid_session" if self.playground else "invalid_key")
                self.record["priority"] = control.valid[watch_id]
                return
            if authorize(state.root, digest).id != key.id:
                raise Fault(401, "invalid_key")

        recheck()
        async with state.scheduler.slot(self.record, recheck, think=chat.think):
            if control:
                binding = state.runtime.connection(self.record["server_id"]).digest
                await asyncio.to_thread(control.dispatch, digest, self.record, binding)
                recheck()
                self.record["dispatched"] = True
            reply = Completion(chat, self.record["id"], emit)
            await state.runtime.run(chat, self.record, reply, recheck)

    async def __call__(self, scope, receive, send):
        start = monotonic()
        row = self.record
        row["outcome"] = "cancelled"
        watcher = None
        task = asyncio.current_task()

        async def monitor():
            await disconnect(receive)
            if not self.finished:
                task.cancel()

        # Only one reader of the ASGI receive channel, even during chunked uploads.
        async def read():
            nonlocal watcher
            event = await receive()
            if event["type"] == "http.request" and not event.get("more_body"):
                watcher = asyncio.create_task(monitor())
            return event

        request = Request(scope, read)
        try:
            await self.process(request, send)
            row.update(outcome="completed", status=200)
        except ClientDisconnect:
            return
        except asyncio.CancelledError:
            if watcher is None or not watcher.done():
                raise
        except Exception as exc:
            error = classify(exc)
            row.update(outcome="cancelled" if row.get("accepted") and error.code == "cancelled" else "failed" if row.get("accepted") else "rejected",
                       status=error.status, code=error.code)
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(3):
                    if not self.started:
                        await failure(error, row["id"])(scope, receive, send)
                    elif not self.finished:
                        await send({"type": "http.response.body", "body": sse(envelope(error))})
        finally:
            if watcher:
                watcher.cancel()
                with suppress(asyncio.CancelledError):
                    await watcher
            row["wall_s"] = monotonic() - start
            if request.app.state.control:
                await asyncio.shield(request.app.state.control.settle(row))
            request.app.state.metrics.record(row)
            if self.background:
                await self.background()


@asynccontextmanager
async def local_runtime(root, transport, approved=None):
    async with httpx.AsyncClient(base_url=ORIGIN, trust_env=False, follow_redirects=False,
                                 transport=transport, timeout=httpx.Timeout(60, connect=5),
                                 headers={"Accept-Encoding": "identity"}) as client:
        yield Runtime(client, root, approved)


async def snapshot(state):
    runtime = state.runtime
    result = dict(reachable=False, ready=False, recovery=runtime.recovery)
    details = dict(version=None, available=None, resident=None)
    try:
        version = (await runtime.metadata("/api/version")).get("version")
        if not isinstance(version, str) or not version or not version.isprintable() or len(version) > 64:
            raise Fault(503, "invalid_version")
        result["reachable"] = True
        details["version"] = version
        details["available"] = await runtime.catalog()
        resident = await runtime.resident()
        details["resident"] = [k for k, v in MODELS.items() if v == resident]
        if resident and resident != runtime.managed:
            details["external"] = True
            return result, details
        with lock(state.root, "keys.lock", exclusive=False):
            keys = read_keys(state.root)
        result["ready"] = bool(details["available"] and any(k.revoked is None for k in keys)
                               and not runtime.recovery and not state.scheduler.closing)
    except (Fault, OSError, ValueError, httpx.HTTPError, OllamaError, TimeoutError):
        pass
    result["recovery"] = runtime.recovery
    return result, details


def create_app(root=STATE, transport=None, remote=None, *, cloud=None, **limits):
    control = getattr(remote, "control", None)
    async def observe(state):
        return await remote.snapshot(state) if remote is not None else await snapshot(state)
    @asynccontextmanager
    async def lifespan(app):
        logging.getLogger("uvicorn.access").disabled = True
        with lock(root, "instance"):
            # A managed installation must never silently enter the filesystem
            # credential/local inference path after V3 configuration loss.
            if not control and ((root / "managed").exists() or any(
                n in os.environ for n in ("OWNIO_DATABASE_URL","OWNIO_AUTH_DATABASE_URL","OWNIO_WORKER_DATABASE_URL","OWNIO_BOOTSTRAP_DATABASE_URL","OWNIO_REGISTRY_DATABASE_URL","OWNIO_CLEANUP_DATABASE_URL")
            )):
                raise RuntimeError("Managed Central authority required")
            context = remote if remote is not None else local_runtime(root, transport)
            async with (control.lifecycle(remote) if control else nullcontext()), context as runtime:
                state = app.state
                state.root = root
                state.metrics = Metrics(root, persist=not control)
                state.runtime = runtime
                state.scheduler = runtime.scheduler(**limits) if remote is not None else Scheduler(runtime, **limits)
                try:
                    yield
                finally:
                    await state.scheduler.shutdown()

    app = FastAPI(title="Ownio", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.control = control
    app.state.cloud = cloud
    if cloud is not None:
        if not getattr(control, "fleet", None):
            raise ValueError("Cloud requires managed fleet")
        from central.cloud import CloudBoundary
        app.add_middleware(CloudBoundary, config=cloud)
    if control:
        from central.managed.api import install
        from central.managed.website import install_site

        install_site(app)
        if getattr(control,"account_only",False):
            from central.managed.identity_http import install_identity_routes
            install_identity_routes(app, control)
        else:
            install(app, control, remote)
    app.openapi_version = "3.0.3"  # Bundled Swagger UI 4 uses the 3.0 schema.
    app.mount("/assets", StaticFiles(directory=swagger_ui_path))
    protected = [Depends(HTTPBearer(auto_error=False))]

    @app.get("/docs", include_in_schema=False)
    async def docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title="Ownio",
                                   swagger_js_url="/assets/swagger-ui-bundle.js",
                                   swagger_css_url="/assets/swagger-ui.css",
                                   swagger_favicon_url="data:,",
                                   swagger_ui_parameters={"persistAuthorization": False,
                                                          "validatorUrl": None})

    @app.get("/health")
    async def health():
        if cloud is not None:
            return JSONResponse({"alive": True, "database": control.online},
                                status_code=200 if control.online else 503,
                                headers={"Cache-Control": "no-store"})
        result, _ = await observe(app.state)
        if control:
            result.update(database=control.online, ready=control.serving and result["ready"])
        return JSONResponse({"alive": True, **result}, headers={"Cache-Control": "no-store"})

    @app.get("/v1/models", dependencies=protected)
    async def models(request: Request):
        try:
            if control:
                user = await asyncio.to_thread(control.authenticate, bearer(request))
            else:
                authenticate(request)
            if getattr(control, "fleet", None):
                from central.managed.routing import selector
                catalog = await control.fleet.discovery(user, selector(request.headers))
                names = catalog["available"]
            else:
                names = await app.state.runtime.catalog()
            return JSONResponse({"object": "list", "data": [
                dict(id=name, object="model", owned_by="ownio", created=0) for name in names
            ]}, headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return failure(classify(exc), uuid4().hex)

    @app.get("/v1/status", dependencies=protected)
    async def status(request: Request):
        try:
            per_key = app.state.metrics.keys
            if control:
                from central.managed.service import can
                user = await asyncio.to_thread(control.authenticate, bearer(request), True)
                if getattr(control, "fleet", None):
                    from central.managed.routing import selector
                    result = await control.fleet.api_status(user, selector(request.headers), app.state.scheduler)
                    return JSONResponse(result, headers={"Cache-Control": "no-store"})
                if not can(user, "usage"):
                    per_key = {}
            elif not authenticate(request)[1].owner:
                raise Fault(403, "owner_required")
            result, details = await observe(app.state)
            scheduler = app.state.scheduler
            metrics = app.state.metrics
            return JSONResponse(dict(snapshot=details, health=result, experimental="qwen3.5-9b",
                                     active=(scheduler.active or {}).get("model"),
                                     waiting=scheduler.waiting,
                                     active_count=scheduler.active_count,
                                     per_server=metrics.servers,
                                     totals=metrics.total, per_key=per_key, per_model=metrics.models,
                                     log_failures=metrics.log_failures), headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return failure(classify(exc), uuid4().hex)

    schema = Chat.model_json_schema(ref_template="#/components/schemas/{model}")
    definitions = schema.pop("$defs")
    schema["properties"]["stream_options"] = {"$ref": "#/components/schemas/StreamOptions"}
    example = {"model": "qwen3.5-2b", "messages": [{"role": "user", "content": "Hello"}],
               "max_tokens": 64}
    body = {"required": True, "content": {"application/json": {"schema": schema, "example": example}}}

    @app.post("/v1/chat/completions", dependencies=protected, openapi_extra={"requestBody": body})
    async def chat():
        return ChatResponse()

    @app.exception_handler(404)
    @app.exception_handler(405)
    async def routing_error(request, exc):
        return failure(Fault(exc.status_code, "unsupported_route"), uuid4().hex)

    app.openapi()["components"].setdefault("schemas", {}).update(definitions)
    return app


app = create_app()
