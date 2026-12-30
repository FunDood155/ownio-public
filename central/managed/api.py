"""Separate console cookies from non-browser bearer account operations."""

import asyncio
import json
import re
from collections import deque
from time import monotonic
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response

from gateway.keys import LABEL, Fault
from gateway.main import ChatResponse, failure
from gateway.schemas import MODELS

from .catalog import catalog
from .service import action, check, digest, login, register

FILTERS = "?period ?start ?end ?model ?key_id ?source ?outcome ?as_of"
COOKIE = "ownio_console"
BROWSER = {
    "register",
    "login",
    "me",
    "logout",
    "profile",
    "password",
    "keys",
    "key-create",
    "key-revoke",
    "key-rename",
    "usage",
    "requests",
    "request",
    "analytics",
    "export",
    "playground",
    "catalog",
}
NO_STORE = {"Cache-Control": "no-store"}

OPS = {
    "requests": FILTERS + " ?cursor",
    "request": "id ?admitted",
    "analytics": FILTERS,
    "export": FILTERS,
    "catalog": "",
    "playground": "",
    "profile": "display_name",
    "password": "current password confirmation",
    "key-rename": "id label",
    "register": "display_name username password confirmation",
    "login": "username password",
    "me": "",
    "logout": "",
    "keys": "?offset",
    "key-create": "label ?days",
    "key-revoke": "id",
    "apply": "",
    "accounts": "?offset",
    "applications": "?offset",
    "review": "id status",
    "contribution": "id approve",
    "admin": "id enabled permissions",
    "reset": "id password confirmation",
    "usage": "?id",
    "summary": "?id ?offset",
    "history": "?id ?offset",
    "audit": "?offset",
    "global": "?offset",
    "quota": "id ?rpm ?daily ?tokens ?keys",
    "controls": "",
    "control": "field value",
    "model": "model enabled",
    "fleet": "?offset",
    "my-servers": "?offset",
    "adopt": "id account models",
    "assignment": "id models",
    "server": "id state",
}
BOUNDS = {
    "offset": (0, 100000),
    "days": (1, 365),
    "rpm": (1, 60),
    "daily": (1, 10000),
    "tokens": (1, 10000000),
    "keys": (1, 20),
}


def validate(op, d, *, scoped_model=False):
    fields = OPS[op].split()
    if (
        not isinstance(d, dict)
        or set(d) - {k.lstrip("?") for k in fields}
        or any(k not in d for k in fields if not k.startswith("?"))
    ):
        raise ValueError
    for k, v in d.items():
        if k in ("id", "account", "key_id"):
            if not isinstance(v, str):
                raise ValueError
            d[k] = UUID(v)
        elif k in BOUNDS:
            low, high = BOUNDS[k]
            if type(v) is not int or not low <= v <= high:
                raise ValueError
        elif k in ("approve", "enabled", "value"):
            if type(v) is not bool:
                raise ValueError
        elif k in ("permissions", "models"):
            if (
                not isinstance(v, list)
                or len(v) > 20
                or any(type(x) is not str for x in v)
                or len(set(v)) != len(v)
            ):
                raise ValueError
            if k == "models" and not set(v) <= set(MODELS):
                raise ValueError
        elif not isinstance(v, str) or len(v) > 128 or not v.isprintable():
            raise ValueError
    if "label" in d and (not re.fullmatch(LABEL, d["label"]) or not d["label"].strip()):
        raise ValueError
    if scoped_model and "model" in d and d["model"] != "[detached]" and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}", d["model"]):
        raise ValueError
    if not scoped_model and "model" in d and d["model"] not in MODELS:
        raise ValueError
    if "state" in d and d["state"] not in ("enabled", "draining", "disabled", "revoked"):
        raise ValueError
    return d


def credentials(request, browser, op):
    headers = request.headers
    auth = headers.getlist("authorization")
    origin = headers.getlist("origin")
    if browser:
        # Local development is exactly the existing loopback listener.
        # Cloud mode accepts HTTPS only after CloudBoundary authenticates the
        # local proxy; no forwarded host or origin is trusted.
        scheme = request.url.scheme
        cloud = getattr(request.app.state, "cloud", None)
        trusted = cloud.origin if cloud else scheme + "://127.0.0.1:8000"
        host = cloud.host if cloud else "127.0.0.1:8000"
        if request.scope.get("ownio_public_browser"):
            trusted = cloud.public.web_origin
            host = trusted[8:]
        check(
            (
                scheme == "https"
                or (
                    scheme == "http"
                    and request.client is not None
                    and request.client.host == "127.0.0.1"
                )
            )
            and origin == [trusted]
            and (not cloud or scheme == "https")
            and headers.getlist("host") == [host]
            and headers.getlist("x-ownio-csrf") == ["1"]
            and headers.getlist("sec-fetch-site") in ([], ["same-origin"]),
            403,
            "origin_denied",
        )
        check(not auth and op in BROWSER, 403, "forbidden")
        names = [
            item.partition("=")[0].strip()
            for line in headers.getlist("cookie")
            for item in line.split(";")
        ]
        check(names.count(COOKIE) <= 1, 400, "ambiguous_session")
        if op in ("login", "register"):
            return None
        token = request.cookies.get(COOKIE, "")
        check(re.fullmatch(r"ownio_browser_[A-Za-z0-9_-]{43}", token), 401, "invalid_session")
        return token
    check(not origin and COOKIE not in request.cookies, 403, "origin_denied")
    if op in ("login", "register"):
        return None
    check(
        len(auth) == 1 and re.fullmatch(r"Bearer ownio_session_[A-Za-z0-9_-]{43}", auth[0]),
        401,
        "invalid_session",
    )
    return auth[0][7:]


def install(app, control, hub):
    attempts = {name: deque() for name in ("register", "login", "reset", "password")}
    hashes = asyncio.Semaphore(2)

    @app.get("/public/catalog")
    async def public_catalog():
        try:
            return JSONResponse(jsonable_encoder(catalog(hub)), headers=NO_STORE)
        except (Fault, OSError, ValueError):
            return failure(Fault(503, "service_unavailable"), uuid4().hex)

    @app.post("/account/browser/{op}")
    async def browser_account(op: str, request: Request):
        return await handle(op, request, True)

    @app.post("/account/{op}")
    async def account(op: str, request: Request):
        return await handle(op, request, False)

    async def handle(op, request, browser):
        try:
            check(op in OPS, 404, "unsupported_route")
            token = credentials(request, browser, op)
            check(
                request.headers.get("content-type", "").split(";")[0] == "application/json",
                400,
                "invalid_request",
            )
            check(control.online, 503, "database_unavailable")
            if op == "playground":
                return ChatResponse(playground=digest(token))
            body = bytearray()
            async with asyncio.timeout(10):
                async for part in request.stream():
                    check(len(body) + len(part) <= 8192, 413, "body_too_large")
                    body.extend(part)
            data = validate(op, json.loads(body))
            if browser and op == "usage" and "id" in data:
                raise Fault(403, "forbidden")
            if op in attempts:
                bucket = attempts[op]
                while bucket and monotonic() - bucket[0] >= 60:
                    bucket.popleft()
                check(len(bucket) < (30 if op == "login" else 10), 429, "auth_rate")
                bucket.append(monotonic())
            if op == "login":
                async with hashes:
                    result = await asyncio.to_thread(login, control.store, data, browser=browser)
                if browser:
                    secret = result.pop("session")
                    response = JSONResponse(result, headers=NO_STORE)
                    response.set_cookie(
                        COOKIE,
                        secret,
                        max_age=result["expires_in"],
                        path="/account/browser",
                        httponly=True,
                        secure=request.url.scheme == "https",
                        samesite="strict",
                    )
                    return response
            elif op == "register":
                async with hashes:
                    result = await asyncio.to_thread(register, control.store, data)
            else:

                async def invoke():
                    return await asyncio.to_thread(action, control.store, token, op, data, hub.root)

                if op in ("password", "reset"):
                    async with hashes:
                        result = await invoke()
                else:
                    result = await invoke()
                if op == "catalog":
                    result = catalog(hub)
                if op == "export":
                    body, info = result
                    return Response(
                        body,
                        media_type="text/csv",
                        headers={
                            **NO_STORE,
                            "Content-Disposition": 'attachment; filename="ownio-requests.csv"',
                            "X-Ownio-As-Of": info["as_of"].isoformat(),
                            "X-Ownio-Start": info["start"].isoformat(),
                            "X-Ownio-End": info["end_exclusive"].isoformat(),
                            "X-Ownio-Partial": str(info["partial"]).lower(),
                        },
                    )
                if op == "my-servers":
                    _, snapshot = await hub.snapshot(app.state)
                    rows = {r["server_id"]: r for r in snapshot["servers"]}
                    for item in result:
                        row = rows.get(item["id"].hex, {})
                        item["live"] = {
                            k: row.get(k)
                            for k in (
                                "connected",
                                "busy",
                                "ready",
                                "resources",
                                "models",
                                "last_heartbeat",
                                "recovery",
                            )
                        }
                if op in (
                    "logout",
                    "password",
                    "contribution",
                    "review",
                    "reset",
                    "key-revoke",
                    "server",
                    "assignment",
                    "adopt",
                    "model",
                    "control",
                    "admin",
                ):
                    await control.refresh(hub)
            response = JSONResponse(jsonable_encoder(result), headers=NO_STORE)
            if browser and op == "logout":
                response.delete_cookie(
                    COOKIE,
                    path="/account/browser",
                    httponly=True,
                    secure=request.url.scheme == "https",
                    samesite="strict",
                )
            return response
        except Fault as exc:
            return failure(exc, uuid4().hex)
        except (ValueError, TypeError, RecursionError, OverflowError):
            return failure(Fault(400, "invalid_request"), uuid4().hex)
        except Exception:
            return failure(Fault(503, "service_unavailable"), uuid4().hex)
