"""Opt-in public ingress policy and bounded, one-use browser inference tickets."""
import hashlib
import re
import secrets
from dataclasses import dataclass, field
from time import monotonic

from starlette.responses import JSONResponse, Response

from gateway.keys import Fault

BROWSER_OPS = frozenset("""
register login logout me profile password delete delete-authenticated recovery-status recover keys
key-create key-rename key-revoke usage request requests analytics export catalog
apply my-application events playground-ticket
""".split())
DIRECT = {("GET", "/v1/models"), ("POST", "/v1/chat/completions")}
BRIDGE = {("GET", "/public/catalog")} | {("POST", "/account/browser/" + op) for op in BROWSER_OPS}
PLAY = "/public/playground"
PUBLIC_ENV = ("OWNIO_WEB_ORIGIN", "OWNIO_INGRESS_ORIGIN", "OWNIO_INGRESS_PROXY_SECRET", "OWNIO_BFF_SECRET")
HEX = re.compile(r"[a-f0-9]{64}")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
WEB = re.compile(r"https://" + LABEL + r"\.vercel\.app")
INGRESS = re.compile(r"https://" + LABEL + r"\." + LABEL + r"\.ts\.net:8443")


@dataclass(frozen=True)
class PublicConfig:
    web_origin: str
    ingress_origin: str
    proxy_secret: str = field(repr=False)
    bff_secret: str = field(repr=False)

    def __post_init__(self):
        if not WEB.fullmatch(self.web_origin) or not INGRESS.fullmatch(self.ingress_origin):
            raise ValueError("Public access requires canonical Vercel and dedicated Tailnet HTTPS origins")
        if not all(HEX.fullmatch(s) for s in (self.proxy_secret, self.bff_secret)) or self.proxy_secret == self.bff_secret:
            raise ValueError("Independent public proxy and BFF secrets are required")

    @property
    def host(self):
        return self.ingress_origin[8:]


def denied():
    return JSONResponse({"error": {"code": "origin_denied"}}, 403, headers={"Cache-Control": "no-store"})


def cors(origin):
    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
            "Access-Control-Expose-Headers": "X-Request-ID, Retry-After",
            "Cache-Control": "no-store"}


class Tickets:
    """Single Central/event loop; no persistent token or raw session secret.
    Consumption burns the ticket even when the payload or route is incorrect.
    DB session authorization still takes place in the existing scheduler.
    """
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.pending = {}

    def issue(self, session, body_digest, route):
        now = self.clock()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        if not isinstance(body_digest, str) or not HEX.fullmatch(body_digest):
            raise Fault(400, "invalid_request")
        if len(self.pending) >= 128 or sum(v[1] == session for v in self.pending.values()) >= 2:
            raise Fault(429, "ticket_capacity")
        token = secrets.token_urlsafe(32)
        self.pending[hashlib.sha256(token.encode()).digest()] = (now + 30, session, body_digest, route)
        return token

    def consume(self, token, route):
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise Fault(401, "invalid_session")
        item = self.pending.pop(hashlib.sha256(token.encode()).digest(), None)
        if not item or item[0] <= self.clock() or item[3] != route:
            raise Fault(401, "invalid_session")
        return item[1], item[2]
