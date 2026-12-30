"""Explicit same-origin HTTPS boundary for a trusted local TLS proxy."""
import hmac
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from starlette.responses import JSONResponse, Response

from .config import remote_address
from .public_access import PublicConfig, PUBLIC_ENV, BRIDGE, DIRECT, PLAY, denied, cors


@dataclass(frozen=True)
class CloudConfig:
    origin: str
    proxy_secret: str = field(repr=False)
    public: PublicConfig | None = None

    def __post_init__(self):
        parts = urlsplit(self.origin)
        if (parts.scheme != "https" or not parts.hostname
                or self.origin != f"https://{remote_address(parts.hostname)}"):
            raise ValueError("Canonical HTTPS origin required (standard port)")
        if not re.fullmatch(r"[a-f0-9]{64}", self.proxy_secret):
            raise ValueError("A separate 256-bit proxy secret is required")

        if self.public and (self.public.ingress_origin.rsplit(":", 1)[0] != self.origin
                            or self.proxy_secret in (self.public.proxy_secret, self.public.bff_secret)):
            raise ValueError("Public ingress must be on a distinct port with independent credentials")

    @classmethod
    def configured(cls):
        public = PublicConfig(*(os.environ.get(k, "") for k in PUBLIC_ENV)) if any(
            k in os.environ for k in PUBLIC_ENV) else None
        return cls(os.environ.get("OWNIO_PUBLIC_ORIGIN", ""),
                   os.environ.get("OWNIO_PROXY_SECRET", ""), public)

    @staticmethod
    def verify_database_config():
        # The disposable local app factory is separate; a real cloud launch
        # must not accidentally use an unverified local or remote transport.
        from psycopg.conninfo import conninfo_to_dict
        for name in ("OWNIO_DATABASE_URL", "OWNIO_AUTH_DATABASE_URL",
                     "OWNIO_WORKER_DATABASE_URL", "OWNIO_REGISTRY_DATABASE_URL",
                     "OWNIO_CLEANUP_DATABASE_URL"):
            try:
                config = conninfo_to_dict(os.environ.get(name, ""))
            except Exception:
                raise ValueError("Invalid cloud database configuration") from None
            if config.get("sslmode") != "verify-full":
                raise ValueError("Cloud requires verified database TLS")

    @property
    def host(self):
        return self.origin.removeprefix("https://")


class CloudBoundary:
    """Do not enable Uvicorn forwarded-header interpretation.

    Only the local proxy, with an independently supplied private secret, may
    assert HTTPS. Reject, rather than interpret, other forwarding metadata.
    """
    def __init__(self, app, config):
        self.app = app
        self.config = config

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            # WSS is on the dedicated Connector listener, never REST.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = scope["headers"]
        def values(name):
            return [v for k, v in headers if k.lower() == name]
        proof = values(b"x-ownio-proxy")
        public = self.config.public
        public_entry = bool(public and len(proof) == 1 and
                            hmac.compare_digest(proof[0], public.proxy_secret.encode("ascii")))
        expected_host = public.host if public_entry else self.config.host
        expected_proof = public.proxy_secret if public_entry else self.config.proxy_secret
        valid = (
            (scope.get("client") or ("", 0))[0] == "127.0.0.1"
            and scope["scheme"] == "http"
            and values(b"host") == [expected_host.encode("ascii")]
            and values(b"x-forwarded-proto") == [b"https"]
            and len(proof) == 1
            and hmac.compare_digest(proof[0], expected_proof.encode("ascii"))
            and not any(k.lower() in (b"forwarded", b"x-real-ip")
                        or (k.lower().startswith(b"x-forwarded-")
                            and k.lower() != b"x-forwarded-proto") for k, _ in headers)
            and len(values(b"origin")) <= 1
            and len(values(b"sec-fetch-site")) <= 1
        )
        if not valid:
            await JSONResponse({"error": {"code": "origin_denied"}}, status_code=403,
                               headers={"Cache-Control": "no-store"})(scope, receive, send)
            return
        # Public entry has no generic routing, redirect, or private route fallthrough.
        bff = values(b"x-ownio-bff")
        if public_entry:
            route = scope["method"], scope["path"]
            if (scope.get("raw_path") != scope["path"].encode("utf-8")
                    or scope.get("query_string") or values(b"upgrade")
                    or any(len(values(k)) > 1 for k in (b"authorization", b"cookie",
                        b"x-ownio-ticket", b"x-ownio-server", b"x-ownio-csrf", b"content-type"))):
                await denied()(scope, receive, send)
                return
            if route in BRIDGE:
                if len(bff) != 1 or not hmac.compare_digest(bff[0], public.bff_secret.encode("ascii")):
                    await denied()(scope, receive, send)
                    return
                if values(b"authorization") or values(b"x-ownio-ticket"):
                    await denied()(scope, receive, send)
                    return
                # Only the authenticated BFF asserts the web host. Origin/CSRF
                # remain the actual browser's headers and are checked below.
                headers = [(k, v) for k, v in headers if k != b"host"]
                headers.append((b"host", public.web_origin[8:].encode("ascii")))
                scope = dict(scope, ownio_public_browser=True)
            elif route in DIRECT:
                if bff or values(b"origin") or values(b"cookie") or values(b"x-ownio-ticket"):
                    await denied()(scope, receive, send)
                    return
            elif route in (("OPTIONS", PLAY), ("POST", PLAY)):
                if (bff or values(b"cookie") or values(b"authorization")
                        or values(b"origin") != [public.web_origin.encode("ascii")]):
                    await denied()(scope, receive, send)
                    return
                if route[0] == "OPTIONS":
                    requested = values(b"access-control-request-headers")
                    allowed = {b"content-type", b"x-ownio-ticket", b"x-ownio-server"}
                    if (values(b"access-control-request-method") != [b"POST"] or len(requested) != 1
                            or not {h.strip().lower() for h in requested[0].split(b",")} <= allowed):
                        await denied()(scope, receive, send)
                        return
                    await Response(status_code=204, headers={**cors(public.web_origin),
                        "Access-Control-Allow-Methods": "POST",
                        "Access-Control-Allow-Headers": "Content-Type, X-Ownio-Ticket, X-Ownio-Server"})(scope, receive, send)
                    return
                scope = dict(scope, ownio_public_play=True)
                downstream = send

                async def send(message):
                    if message["type"] == "http.response.start":
                        message = dict(message, headers=[
                            (k, v) for k, v in message.get("headers", [])
                            if k.lower() not in (b"cache-control", b"vary")
                        ] + [(k.lower().encode(), v.encode()) for k, v in cors(public.web_origin).items()])
                    await downstream(message)
            else:
                await denied()(scope, receive, send)
                return
        elif bff:
            await denied()(scope, receive, send)
            return

        # Never propagate either proxy credential into application routes/logs.
        scope = dict(scope, scheme="https", headers=[
            (k, v) for k, v in headers
            if k.lower() not in (b"x-ownio-proxy", b"x-forwarded-proto", b"x-ownio-bff")
        ])
        await self.app(scope, receive, send)
