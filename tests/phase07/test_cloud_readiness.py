"""Task 021 synthetic-only boundary and TLS tests."""
import asyncio
import ssl
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from websockets.asyncio.server import serve
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from central.cloud import CloudBoundary, CloudConfig
from central.config import endpoint, provision, client_tls, server_tls, listener
from central.managed import identity
from central.managed.identity_http import install_identity_routes
from connector.config import enroll, load, retarget
from connector.policy import socket, PROTOCOL

ORIGIN = "https://ownio.example.com"
SECRET = "a" * 64  # synthetic fixture only
BROWSER = "ownio_browser_" + "b" * 43
SESSION = "ownio_session_" + "c" * 43
SERVER = "ownio_srv_" + "d" * 43
FORWARD = {"Host": "ownio.example.com", "X-Forwarded-Proto": "https",
           "X-Ownio-Proxy": SECRET}
CSRF = {"Origin": ORIGIN, "X-Ownio-CSRF": "1", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def app(monkeypatch):
    app = FastAPI()
    app.state.cloud = CloudConfig(ORIGIN, SECRET)
    app.add_middleware(CloudBoundary, config=app.state.cloud)
    control = SimpleNamespace(store=object(), online=True)
    monkeypatch.setattr(identity, "login",
                        lambda store, data, browser: {"session": BROWSER if browser else SESSION,
                                                      "expires_in": 120})
    monkeypatch.setattr(identity, "action", lambda *args: {"ok": True})
    install_identity_routes(app, control)
    return app


def test_browser_cookie_and_bearer_separation(app):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345)) as c:
        browser = c.post("/account/browser/login", headers={**FORWARD, **CSRF},
                         json={"username": "demo", "password": "synthetic"})
        assert browser.status_code == 200
        cookie = browser.headers["set-cookie"]
        assert all(v in cookie for v in ("Secure", "HttpOnly", "SameSite=strict",
                                          "Path=/account/browser", "Max-Age=120"))
        assert "session" not in browser.json()
        h = {**FORWARD, **CSRF, "Cookie": f"ownio_console={BROWSER}"}
        assert c.post("/account/browser/me", headers=h, json={}).status_code == 200
        assert c.post("/account/browser/me", headers={**h, "Authorization": f"Bearer {SESSION}"}, json={}).status_code == 403
        assert c.post("/account/me", headers={**FORWARD, "Authorization": f"Bearer {SESSION}"}, json={}).status_code == 200
        assert c.post("/account/me", headers={**FORWARD, "Cookie": f"ownio_console={BROWSER}", "Authorization": f"Bearer {SESSION}"}, json={}).status_code == 403


@pytest.mark.parametrize("change", [
    {"X-Ownio-Proxy": "b" * 64}, {"X-Forwarded-Proto": "http"},
    {"Host": "evil.example.com"}, {"Origin": "https://evil.example.com"},
    {"X-Ownio-CSRF": "0"}, {"Sec-Fetch-Site": "cross-site"},
    {"Forwarded": "proto=https"}, {"X-Forwarded-Host": "ownio.example.com"},
    {"X-Forwarded-For": "127.0.0.1"}, {"X-Real-IP": "127.0.0.1"},
])
def test_denies_hostile_proxy_and_csrf(app, change):
    with TestClient(app, client=("127.0.0.1", 12345)) as c:
        assert c.post("/account/browser/login", headers={**FORWARD, **CSRF, **change}, json={}).status_code == 403


def test_direct_remote_and_duplicate_metadata(app):
    with TestClient(app, client=("127.0.0.1", 12345)) as c:
        assert c.post("/account/browser/login", headers=CSRF, json={}).status_code == 403
        for name in ("Host", "X-Ownio-Proxy", "X-Forwarded-Proto", "Origin", "Sec-Fetch-Site"):
            h = {**FORWARD, **CSRF}
            assert c.post("/account/browser/login", headers=[*h.items(), (name, h[name])], json={}).status_code == 403
    with TestClient(app, client=("192.0.2.2", 12345)) as c:
        assert c.post("/account/browser/login", headers={**FORWARD, **CSRF}, json={}).status_code == 403


@pytest.mark.parametrize("origin", ["http://ownio.example.com", "https://ownio.example.com/",
    "https://user@ownio.example.com", "https://127.0.0.1", "https://ownio.example.com:444"])
def test_invalid_cloud_config(origin):
    with pytest.raises(ValueError):
        CloudConfig(origin, SECRET)


@pytest.mark.parametrize("url", ["ws://ownio.example.com:8001/connector", "wss://user@ownio.example.com:8001/connector",
    "wss://ownio.example.com:8001/connector?x=1", "wss://ownio.example.com:8001/connector/legacy",
    "wss://127.0.0.1:8001/connector", "wss://10.0.0.1:8001/connector",
    "wss://ownio.example.com:8000/connector", "wss://OWNIO.example.com:8001/connector",
    "wss://ownio.example.com:8001/connector#", "wss://ownio.local:8001/connector"])
def test_invalid_remote_endpoint(url):
    with pytest.raises(ValueError):
        endpoint(url, remote=True)


def test_retarget_preserves_credential_and_models(tmp_path):
    lan, remote, machine = (tmp_path / n for n in ("lan", "remote", "machine"))
    old = provision(lan, "127.0.0.1", 8001)
    new = provision(remote, "127.0.0.1", 8001, advertise="ownio.example.com")
    assert listener(remote) == ("127.0.0.1", 8001)
    url = "wss://ownio.example.com:8001/connector"
    assert endpoint(url, remote=True) == url
    with pytest.raises(ValueError):
        endpoint(url)
    enroll(machine, "wss://127.0.0.1:8001/connector", lan / "ca.pem", old, SERVER, approved=["qwen3.5-2b"])
    state = (machine / "enrollment.json").read_bytes()
    with pytest.raises(ValueError):
        retarget(machine, url, remote / "ca.pem", old, remote=True)
    assert (machine / "enrollment.json").read_bytes() == state
    retarget(machine, url, remote / "ca.pem", new, remote=True)
    new_url, tls, token = load(machine)
    assert new_url == url and token == SERVER and tls.check_hostname
    from connector.config import approved_models
    assert approved_models(machine) == ["qwen3.5-2b"]
    with pytest.raises(ValueError):
        provision(remote, "127.0.0.1", 8001, advertise="ownio.example.com")


@pytest.mark.asyncio
async def test_remote_tls_and_reconnect_on_loopback(tmp_path):
    root, other = tmp_path / "remote", tmp_path / "other"
    provision(root, "127.0.0.1", 8001, advertise="ownio.example.com")
    provision(other, "127.0.0.1", 8001, advertise="other.example.com")
    tls = client_tls((root / "ca.pem").read_bytes())
    async def handshake(ws, req):
        if req.path != "/connector" or req.headers.get("Authorization") != f"Bearer {SERVER}":
            return ws.respond(403, "denied")
    async def handler(ws):
        await ws.send("synthetic")
    async with serve(handler, "127.0.0.1", 0, ssl=server_tls(root),
                     subprotocols=[PROTOCOL], process_request=handshake) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"wss://ownio.example.com:{port}/connector"
        # Explicit transport override maps synthetic DNS to isolated loopback;
        # TLS still verifies the advertised DNS SAN, not the bind address.
        for _ in range(2):
            async with connect(url, host="127.0.0.1", port=port, ssl=tls, proxy=None,
                               subprotocols=[PROTOCOL], additional_headers={"Authorization": f"Bearer {SERVER}"}) as ws:
                assert ws.subprotocol == PROTOCOL and await ws.recv() == "synthetic"
        with pytest.raises(ssl.SSLCertVerificationError):
            async with connect(url.replace("ownio.", "other."), host="127.0.0.1", port=port, ssl=tls, proxy=None):
                pass
        with pytest.raises(ssl.SSLCertVerificationError):
            async with connect(url, host="127.0.0.1", port=port, ssl=client_tls((other / "ca.pem").read_bytes()), proxy=None):
                pass
        with pytest.raises(InvalidStatus):
            async with connect(url, host="127.0.0.1", port=port, ssl=tls, proxy=None,
                               subprotocols=[PROTOCOL], additional_headers={"Authorization": "Bearer bad"}):
                pass
        with pytest.raises(ValueError):
            socket(url, tls, SERVER, "/arbitrary")


@pytest.mark.asyncio
async def test_tls_loopback_proxy_stream_and_disconnect(tmp_path, app):
    """A representative test-only reverse proxy; no public socket or nginx install."""
    import socket as sockets
    import uvicorn
    from starlette.background import BackgroundTask

    stopped = asyncio.Event()
    @app.post("/fixture/stream")
    async def stream(request: Request):
        assert request.url.scheme == "https"
        async def chunks():
            try:
                yield "event: snapshot\ndata: {}\n\n"
                await asyncio.sleep(0.2)
                yield "event: update\ndata: {}\n\n"
                await asyncio.sleep(30)
            finally:
                stopped.set()
        return StreamingResponse(chunks(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    # Bound sockets are exclusively loopback, allocated by OS.
    def bound():
        sock = sockets.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        return sock
    backend_sock, proxy_sock = bound(), bound()
    backend_port = backend_sock.getsockname()[1]
    port = proxy_sock.getsockname()[1]
    root = tmp_path / "proxy-tls"
    provision(root, "127.0.0.1", 8001)
    proxy = FastAPI()
    client = httpx.AsyncClient(timeout=3, trust_env=False)
    @proxy.post("/{path:path}")
    async def forward(request: Request, path: str):
        # Equivalent to template: overwrite forwarding/proxy headers and retain
        # official origin/CSRF/cookie metadata, never buffer response body.
        headers = {k: v for k, v in request.headers.items()
                   if k in ("origin", "x-ownio-csrf", "sec-fetch-site", "cookie", "content-type", "authorization")}
        response = await client.send(client.build_request(
            "POST", f"http://127.0.0.1:{backend_port}/{path}",
            headers={**headers, **FORWARD}, content=await request.body()), stream=True)
        return StreamingResponse(response.aiter_raw(), status_code=response.status_code,
                                 headers={k: v for k, v in response.headers.items()
                                          if k in ("content-type", "cache-control", "x-accel-buffering", "set-cookie")},
                                 background=BackgroundTask(response.aclose))
    servers = [
        uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False, log_level="critical")),
        uvicorn.Server(uvicorn.Config(proxy, proxy_headers=False, access_log=False, log_level="critical",
                       ssl_keyfile=str(root / "server.key"), ssl_certfile=str(root / "server.crt"))),
    ]
    tasks = [asyncio.create_task(s.serve(sockets=[sock])) for s, sock in zip(servers, (backend_sock, proxy_sock))]
    try:
        async with asyncio.timeout(5):
            while not all(s.started for s in servers):
                await asyncio.sleep(0.02)
        async with httpx.AsyncClient(verify=client_tls((root / "ca.pem").read_bytes()),
                                     timeout=3, trust_env=False) as browser:
            destination = f"https://127.0.0.1:{port}"
            login = await browser.post(destination + "/account/browser/login",
                                       json={"username": "demo", "password": "fixture"},
                                       headers={**CSRF, "X-Forwarded-Proto": "http", "X-Ownio-Proxy": "invalid"})
            assert login.status_code == 200 and "Secure" in login.headers["set-cookie"]
            for _ in range(2):
                stopped.clear()
                async with browser.stream("POST", destination + "/fixture/stream", json={}) as reply:
                    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
                    lines = reply.aiter_lines()
                    assert await anext(lines) == "event: snapshot"
                    assert await anext(lines) == "data: {}"
                    assert await anext(lines) == ""
                    assert await anext(lines) == "event: update"
                await asyncio.wait_for(stopped.wait(), 3)
    finally:
        await client.aclose()
        for server in servers:
            server.should_exit = True
        await asyncio.wait_for(asyncio.gather(*tasks), 8)


def test_cloud_launch_requires_all_verified_tls_dsns(monkeypatch):
    names = ("OWNIO_DATABASE_URL", "OWNIO_AUTH_DATABASE_URL", "OWNIO_WORKER_DATABASE_URL",
             "OWNIO_REGISTRY_DATABASE_URL", "OWNIO_CLEANUP_DATABASE_URL")
    for name in names:
        monkeypatch.setenv(name, "host=database.example.com dbname=fixture sslmode=verify-full")
    CloudConfig.verify_database_config()
    monkeypatch.setenv(names[-1], "host=127.0.0.1 dbname=fixture sslmode=require")
    with pytest.raises(ValueError):
        CloudConfig.verify_database_config()


def test_public_ipv4_san_and_listener_mismatch(tmp_path):
    from cryptography import x509
    from ipaddress import IPv4Address
    from gateway.state import atomic, lock
    import json
    root = tmp_path / "public-ip"
    # Synthetic certificate only; no connection to the advertised address.
    advertised = "8.8.8.8"
    provision(root, "127.0.0.1", 8001, advertise=advertised)
    leaf = x509.load_pem_x509_certificate((root / "server.crt").read_bytes())
    assert x509.IPAddress(IPv4Address(advertised)) in leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    server_tls(root)
    atomic(root / "listener.json", json.dumps({"host": "127.0.0.1", "port": 8001, "advertise": "ownio.example.com"}).encode())
    with pytest.raises(ValueError):
        server_tls(root)
    machine = tmp_path / "machine"
    fingerprint = provision(tmp_path / "lan", "127.0.0.1", 8001)
    ca = tmp_path / "lan" / "ca.pem"
    enroll(machine, "wss://127.0.0.1:8001/connector", ca, fingerprint, SERVER)
    state = (machine / "enrollment.json").read_bytes()
    with lock(machine, "instance"):
        with pytest.raises(BlockingIOError):
            retarget(machine, "wss://127.0.0.1:8001/connector", ca, fingerprint)
    assert (machine / "enrollment.json").read_bytes() == state


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.1", "8.8.8.8",
    "100.128.0.1", "100.100.100.100", "100.100.0.1", "desktop.ts.net",
    "desktop.example.com", "DESKTOP.fixture.ts.net"])
def test_tailnet_rejects_non_device_endpoints(host):
    with pytest.raises(ValueError):
        endpoint(f"wss://{host}:8001/connector", tailnet=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", ["desktop.fixture.ts.net", "100.64.12.34"])
async def test_tailnet_trust_and_stopped_retarget(tmp_path, advertised):
    root, machine = tmp_path / "central", tmp_path / "machine"
    digest = provision(root, "100.64.12.34", 8001, advertise=advertised, tailnet=True)
    assert listener(root) == ("100.64.12.34", 8001)
    with pytest.raises(ValueError):
        provision(tmp_path / "invalid", "100.64.12.34", 8001,
                  advertise="100.64.12.35", tailnet=True)
    url = f"wss://{advertised}:8001/connector"
    assert endpoint(url, tailnet=True) == url
    with pytest.raises(ValueError):
        endpoint(url)
    with pytest.raises(ValueError):
        endpoint(url, remote=True, tailnet=True)
    enroll(machine, url, root / "ca.pem", digest, SERVER, approved=["qwen3.5-2b"], tailnet=True)
    assert load(machine)[0] == url and load(machine)[2] == SERVER
    # Real TLS/SAN verification, but the socket is only on isolated loopback.
    async def handler(ws):
        await ws.send("verified")
    async with serve(handler, "127.0.0.1", 0, ssl=server_tls(root)) as server:
        port = server.sockets[0].getsockname()[1]
        async with connect(f"wss://{advertised}:{port}/connector",
                           host="127.0.0.1", port=port, ssl=load(machine)[1], proxy=None) as ws:
            assert await ws.recv() == "verified"
        with pytest.raises(ssl.SSLCertVerificationError):
            async with connect(f"wss://wrong.fixture.ts.net:{port}/connector",
                               host="127.0.0.1", port=port, ssl=load(machine)[1], proxy=None):
                pass
    # Retarget retains the credential and model allowlist; never changes hardware identity.
    old = (machine / "enrollment.json").read_bytes()
    with pytest.raises(ValueError):
        retarget(machine, url, root / "ca.pem", "0" * 64, tailnet=True)
    assert (machine / "enrollment.json").read_bytes() == old
    retarget(machine, url, root / "ca.pem", digest, tailnet=True)
    assert load(machine)[2] == SERVER
    from connector.config import approved_models
    assert approved_models(machine) == ["qwen3.5-2b"]
    assert CloudConfig("https://desktop.fixture.ts.net", SECRET).host == "desktop.fixture.ts.net"
