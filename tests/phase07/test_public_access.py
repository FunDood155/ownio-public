"""Synthetic public/private boundary and actual ChatResponse ticket path."""
import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from central.cloud import CloudBoundary, CloudConfig
from central.public_access import BROWSER_OPS, PublicConfig, Tickets
from central.managed import identity
from central.managed.identity_http import install_identity_routes
from gateway.keys import Fault
from gateway.main import ChatResponse

PRIVATE = "https://machine.tailnet.ts.net"
WEB = "https://ownio-test.vercel.app"
INGRESS = PRIVATE + ":8443"
CFG = CloudConfig(PRIVATE, "a"*64, PublicConfig(WEB, INGRESS, "b"*64, "c"*64))
TOKEN = "ownio_browser_" + "d"*43
BASIC = {"Host": CFG.public.host, "X-Forwarded-Proto": "https", "X-Ownio-Proxy": "b"*64}
BRIDGE = {**BASIC, "X-Ownio-BFF": "c"*64, "Origin": WEB, "X-Ownio-CSRF": "1",
          "Sec-Fetch-Site": "same-origin", "Cookie": "ownio_console="+TOKEN}
PRIVATE_HEADERS = {**BRIDGE, "Host": CFG.host, "X-Ownio-Proxy": "a"*64, "Origin": PRIVATE}
del PRIVATE_HEADERS["X-Ownio-BFF"]
PLAY = {**BASIC, "Origin": WEB, "Content-Type": "application/json"}
BODY = json.dumps({"model": "qwen3.5-2b", "messages": [{"role": "user", "content": "Synthetic"}],
                   "max_tokens": 32, "stream": False}).encode()


@pytest.fixture
def client(monkeypatch):
    records = []
    accepted = True
    def whoami(store, verifier):
        if not accepted:
            raise Fault(401, "invalid_session")
        assert verifier == hashlib.sha256(TOKEN.encode()).hexdigest()
        return {"id": "synthetic"}
    monkeypatch.setattr(identity, "whoami", whoami)
    monkeypatch.setattr(identity, "action", lambda *args: {"ok": True})
    monkeypatch.setattr(identity, "login", lambda *args, **kwargs: {"session": TOKEN, "expires_in": 120})
    async def settle(row):
        records.append(dict(row))
    async def run(proof, chat, row, selector, response):
        whoami(None, proof)
        # Synthetic scheduler response via the same response writer; real
        # scheduler regression tests separately exercise reservations.
        await response.emit({"model": chat.model}, final=True)
    app = FastAPI()
    app.state.cloud = CFG
    app.state.control = SimpleNamespace(store=object(), online=True, fleet=object(), settle=settle)
    app.state.scheduler = SimpleNamespace(run=run)
    app.state.metrics = SimpleNamespace(record=lambda row: None)
    app.add_middleware(CloudBoundary, config=CFG)
    install_identity_routes(app, app.state.control)

    @app.get("/v1/models")
    async def models(req: Request):
        assert "x-ownio-proxy" not in req.headers
        return {"ok": True}

    @app.get("/v1/status")
    async def status():
        return {"private": True}

    @app.post("/v1/chat/completions")
    async def direct():
        return ChatResponse()

    with TestClient(app, client=("127.0.0.1", 12345), follow_redirects=False) as c:
        yield c, records, lambda: None


def issue(c, body=BODY, headers=BRIDGE):
    return c.post("/account/browser/playground-ticket", headers=headers,
                  json={"sha256": hashlib.sha256(body).hexdigest()})


def test_ticket_bound_consumed_and_cors(client):
    c, rows, _ = client
    r = issue(c)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    h = {**PLAY, "X-Ownio-Ticket": r.json()["ticket"]}
    denied = c.post("/public/playground", headers=h, content=BODY+b" ")
    assert denied.status_code == 403
    assert denied.headers["access-control-allow-origin"] == WEB
    assert c.post("/public/playground", headers=h, content=BODY).status_code == 401
    assert not rows[-1].get("accepted")
    r = issue(c)
    h["X-Ownio-Ticket"] = r.json()["ticket"]
    result = c.post("/public/playground", headers=h, content=BODY)
    assert result.status_code == 200, result.text
    assert result.headers["access-control-allow-origin"] == WEB
    assert "access-control-allow-credentials" not in result.headers
    assert rows[-1]["source"] == "playground"
    assert c.post("/public/playground", headers=h, content=BODY).status_code == 401


def test_ticket_expiry_capacity_route():
    clock = [0]
    tickets = Tickets(lambda: clock[0])
    token = tickets.issue("session", "e"*64, "a")
    tickets.issue("session", "e"*64, "b")
    with pytest.raises(Fault):
        tickets.issue("session", "e"*64, None)
    with pytest.raises(Fault):
        tickets.consume(token, "b")
    with pytest.raises(Fault):
        tickets.consume(token, "a")
    token = tickets.issue("session", "e"*64, None)
    clock[0] += 30
    with pytest.raises(Fault):
        tickets.consume(token, None)


@pytest.mark.parametrize("method,path", [
    ("GET", "/"), ("GET", "/health"), ("GET", "/docs"), ("GET", "/openapi.json"),
    ("GET", "/admin"), ("GET", "/v1/status"), ("GET", "/connector"),
    ("POST", "/account/me"), ("POST", "/account/browser/accounts"),
    ("POST", "/account/browser/reset"), ("POST", "/account/browser/operation-submit"),
    ("POST", "/account/browser/emergency-submit"), ("POST", "/account/browser/distributed-snapshot"),
    ("POST", "/account/browser/playground"), ("POST", "/account/browser/owner-recovery"),
    ("POST", "/account/browser/%6de"), ("POST", "/account/browser/me/"),
    ("POST", "/account/browser/me?x=1"), ("POST", "/account/browser//me"),
    ("GET", "/account/browser/me"), ("HEAD", "/v1/models"),
])
def test_public_denies_private_even_with_proof(client, method, path):
    c, _, _ = client
    assert c.request(method, path, headers=BRIDGE).status_code == 403


def test_bridge_proof_and_cookie(client):
    c, _, _ = client
    login = c.post("/account/browser/login", headers=BRIDGE,
                   json={"username":"mock", "password":"synthetic"})
    assert login.status_code == 200
    cookie = login.headers["set-cookie"]
    assert all(x in cookie for x in ("HttpOnly", "Secure", "SameSite=strict", "Path=/account/browser"))
    assert "Domain=" not in cookie and TOKEN not in login.text
    for change in ({"X-Ownio-BFF": ""}, {"Origin": PRIVATE}, {"X-Ownio-CSRF": "0"},
                   {"Sec-Fetch-Site": "cross-site"}, {"X-Forwarded-Host": CFG.host},
                   {"Host": CFG.host}, {"X-Ownio-Proxy": "a"*64}):
        assert c.post("/account/browser/me", headers={**BRIDGE, **change}, json={}).status_code == 403
    assert c.post("/account/browser/me", headers=PRIVATE_HEADERS, json={}).status_code == 200
    assert c.get("/v1/status", headers=PRIVATE_HEADERS).status_code == 200
    assert c.get("/v1/models", headers=BASIC).status_code == 200
    assert c.get("/v1/models", headers=BRIDGE).status_code == 403


def test_exact_preflight_and_no_cookie(client):
    c, _, _ = client
    pre = {**PLAY, "Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "content-type,x-ownio-ticket"}
    r = c.options("/public/playground", headers=pre)
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == WEB
    for change in ({"Origin": "https://evil.vercel.app"}, {"Access-Control-Request-Headers": "authorization"},
                   {"Access-Control-Request-Method": "GET"}, {"Cookie": "x=y"}):
        assert c.options("/public/playground", headers={**pre, **change}).status_code == 403
    assert c.post("/public/playground", headers={**PLAY, "Cookie":"x=y"}, content=BODY).status_code == 403


def test_config_fail_closed(monkeypatch):
    for bad in ("https://evil.example.com", "https://good.vercel.app/", "https://good.vercel.app@evil.test"):
        with pytest.raises(ValueError):
            PublicConfig(bad, INGRESS, "b"*64, "c"*64)
    monkeypatch.setenv("OWNIO_PUBLIC_ORIGIN", PRIVATE)
    monkeypatch.setenv("OWNIO_PROXY_SECRET", "a"*64)
    monkeypatch.setenv("OWNIO_WEB_ORIGIN", WEB)
    with pytest.raises(ValueError):
        CloudConfig.configured()
    with pytest.raises(ValueError):
        CloudConfig(PRIVATE, "b"*64, CFG.public)


def test_allowlist_alignment():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    nginx = (root/"deploy/ownio-public-nginx.conf.example").read_text()
    bff = (root/"frontend/api/bridge.js").read_text()
    import re
    assert set(re.search(r'~\^POST:/account/browser/\(([^)]+)\)', nginx)[1].split("|")) == BROWSER_OPS
    assert set(re.search(r'new Set\("([^"]+)"', bff)[1].split()) == BROWSER_OPS

    import json
    rewrites = json.loads((root/"deploy/vercel-full.json.example").read_text())["rewrites"]
    bridge_routes = [r["source"] for r in rewrites if r["destination"] == "/api/bridge"]
    expected = {"/public/catalog"} | {"/account/browser/" + op for op in BROWSER_OPS}
    assert set(bridge_routes) == expected and len(bridge_routes) == len(expected)


def test_ambiguous_ticket_and_inference_payloads_fail_closed(client):
    c, rows, _ = client
    payload = '{"sha256":"'+("e"*64)+'","sha256":"'+hashlib.sha256(BODY).hexdigest()+'"}'
    result = c.post("/account/browser/playground-ticket",
                    headers={**BRIDGE, "Content-Type": "application/json"}, content=payload)
    assert result.status_code == 400
    assert "ticket" not in result.json()



def test_ambiguous_inference_payload_denied(client):
    c, rows, _ = client
    # Even a correctly bound one-use capability must not authorize ambiguous JSON.
    duplicate = BODY.replace(b'"role": "user"', b'"role": "system", "role": "user"')
    r = issue(c, duplicate)
    assert r.status_code == 200
    h = {**PLAY, "X-Ownio-Ticket": r.json()["ticket"]}
    assert c.post("/public/playground", headers=h, content=duplicate).status_code == 400
    assert not any(row.get("accepted") for row in rows)
    assert c.post("/public/playground", headers=h, content=duplicate).status_code == 401


def test_ambiguous_login_payload_denied(client):
    c, _, _ = client
    r = c.post("/account/browser/login", headers={**BRIDGE, "Content-Type": "application/json"},
               content='{"username":"other","username":"mock","password":"synthetic"}')
    assert r.status_code == 400
    assert "set-cookie" not in r.headers
