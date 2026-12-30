"""Actual TLS/WebSocket links; synthetic credentials and mocked Ollama only."""
import asyncio
import json
import os
import ssl
from contextlib import asynccontextmanager, suppress

import httpx
import httpx2
import openai
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, ConnectionClosed

from central.config import provision, server_tls, client_tls, endpoint
from central.hub import Hub
from central.protocol import (Hello, Heartbeat, Inventory, Ack, Job, Welcome, Text, Pong,
                              WS_OPTIONS, receive, send, ProtocolError, HEARTBEAT_SECONDS,
                              OFFLINE_SECONDS)
from connector.agent import run_session, retry_delay
from connector.config import enroll, load
from gateway.keys import manage
from gateway.main import create_app, local_runtime
from gateway.schemas import MODELS
from gateway.state import lock, ensure_root, atomic, private, read_private
from tests.gateway.test_api import Fake, BODY, URL, headers, MODEL, TAG

pytestmark = pytest.mark.asyncio


async def until(condition, timeout=4):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(.01)


class Setup:
    def __init__(self, tmp_path):
        self.root = tmp_path / "central"
        self.runtime = tmp_path / "runtime"
        ensure_root(self.root)
        ensure_root(self.runtime)
        self.fake = Fake()
        self.keys = [manage(self.root, "create", f"test {i}", i == 0) for i in range(6)]
        self.server = manage(self.root, "create", "lab server", kind="server")
        self.fingerprint = provision(self.root, "127.0.0.1", 8001)
        self.tls = client_tls((self.root / "ca.pem").read_bytes())

    @asynccontextmanager
    async def open(self, *, agent=True, offline=1, heartbeat=.08, **limits):
        hub = Hub(self.root, "127.0.0.1", 0, server_tls(self.root), offline=offline)
        app = create_app(self.root, remote=hub, **limits)
        async with app.router.lifespan_context(app):
            self.url = f"wss://127.0.0.1:{hub.server.sockets[0].getsockname()[1]}/connector"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                    base_url="http://127.0.0.1") as client:
                self.client, self.app, self.hub = client, app, hub
                with lock(self.runtime, "instance"):
                    async with local_runtime(self.runtime, httpx.MockTransport(self.fake)) as runtime:
                        self.local = runtime
                        task = self.start(heartbeat, offline) if agent else None
                        try:
                            if task:
                                await until(lambda: hub.current and hub.current.heartbeat)
                            yield self
                        finally:
                            if task:
                                task.cancel()
                                await asyncio.gather(task, return_exceptions=True)

    def start(self, heartbeat=.08, offline=1):
        return asyncio.create_task(run_session(self.url, self.tls, self.server["secret"],
                                   self.local, heartbeat=heartbeat, offline=offline))

    def socket(self, token=None, url=None, tls=None):
        return connect(url or self.url, ssl=tls or self.tls, proxy=None,
                       additional_headers=headers(token or self.server), **WS_OPTIONS)

    async def post(self, i=0, **body):
        return await self.client.post(URL, headers=headers(self.keys[i]), json=dict(BODY, **body))


async def test_sdk_full_link(tmp_path):
    s = Setup(tmp_path)
    async with s.open():
        h = (await s.client.get("/health")).json()
        assert h == dict(alive=True, reachable=True, connected=True, ready=True, busy=False, recovery=False)
        assert (await s.client.get("/docs")).is_success
        async with openai.AsyncOpenAI(api_key=s.keys[0]["secret"], base_url="http://127.0.0.1/v1",
                max_retries=0, http_client=httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=s.app), trust_env=False)) as sdk:
            assert [m.id for m in (await sdk.models.list()).data] == list(MODELS)
            result = await sdk.chat.completions.create(**BODY)
            assert result.choices[0].message.content == "private answer"
            assert result.usage.total_tokens == 5
            stream = await sdk.chat.completions.create(**BODY, stream=True, extra_body={"think": True},
                                                       stream_options={"include_usage": True})
            chunks = [c async for c in stream]
            assert len({c.id for c in chunks}) == 1
            assert chunks[0].choices[0].delta.role == "assistant"
            assert chunks[1].choices[0].delta.reasoning_content == "private thought"
            assert chunks[-1].usage.total_tokens == 5
        result = await s.post(stream=True)
        assert result.text.endswith("data: [DONE]\n\n")
        assert not (s.root / "remote-inflight").exists()
        assert not (s.runtime / "inflight").exists()
        assert (await s.post(model="qwen3.5-4b")).is_success
        actions = [body["keep_alive"] for p, body in s.fake.calls if p == "/api/generate"]
        assert actions == ["5m", 0, "5m"]
        response = await s.client.get("/v1/status", headers=headers(s.keys[0]))
        status = response.json()
        assert status["snapshot"]["connection"]["server_id"] == s.server["id"]
        assert status["totals"]["completed"] == 4
        logs = (s.root / "requests-0.jsonl").read_text()
        for value in ("private prompt", "private thought", "private answer", s.server["secret"], s.keys[0]["secret"]):
            assert value not in response.text + logs
        assert s.server["id"] in logs


async def test_auth_and_tls(tmp_path):
    s = Setup(tmp_path)
    other = tmp_path / "other"
    provision(other, "127.0.0.1", 8001)
    async with s.open(agent=False):
        for key, url, code in [(s.keys[0], s.url, 401),
                ({"secret": "ownio_srv_" + "a"*43}, s.url, 401),
                (s.server, s.url.replace("/connector", "/docs"), 403)]:
            with pytest.raises(InvalidStatus) as exc:
                async with s.socket(key, url):
                    pytest.fail("unauthorized")
            assert exc.value.response.status_code == code
        with pytest.raises(ssl.SSLCertVerificationError):
            async with s.socket(tls=client_tls((other / "ca.pem").read_bytes())):
                pytest.fail("untrusted")
        # Same CA but the server's IP SAN isn't the supplied hostname.
        with pytest.raises(ssl.SSLCertVerificationError):
            async with s.socket(url=s.url.replace("127.0.0.1", "localhost")):
                pytest.fail("wrong identity")
        assert (await s.client.get("/v1/models", headers=headers(s.server))).status_code == 401
        assert (await s.client.get("/v1/status", headers=headers(s.keys[1]))).status_code == 403
        with pytest.raises(ValueError):
            manage(s.root, "create", "duplicate", kind="server")
        task = s.start()
        try:
            await until(lambda: s.hub.current and s.hub.current.heartbeat)
            with pytest.raises(InvalidStatus) as exc:
                async with s.socket():
                    pytest.fail("duplicate")
            assert exc.value.response.status_code == 409
            manage(s.root, "revoke", s.server["id"], kind="server")
            await until(lambda: s.hub.current is None)
            with pytest.raises(InvalidStatus):
                async with s.socket():
                    pytest.fail("revoked")
            assert (await s.post()).status_code == 503
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_fifo_and_heartbeat(tmp_path):
    s = Setup(tmp_path)
    async with s.open(wait=2, deadline=3):
        s.fake.resume.clear()
        active = asyncio.create_task(s.post())
        await s.fake.started.wait()
        seq = s.hub.current.heartbeat.seq
        tasks = []
        for i in range(1, 4):
            tasks.append(asyncio.create_task(s.post(i, messages=[{"role":"user","content":f"job {i}"}])))
            await until(lambda: len(s.app.state.scheduler.pending) == i + 1)
        assert (await s.post(4)).status_code == 503
        assert (await s.post(1)).status_code == 429
        await until(lambda: s.hub.current.heartbeat.seq >= seq + 2)
        assert (await s.client.get("/health")).json()["busy"]
        s.fake.resume.set()
        result = await asyncio.gather(active, *tasks)
        assert all(r.status_code == 200 for r in result), [r.text for r in result]
        assert [r["messages"][0]["content"] for p,r in s.fake.calls if p == "/api/chat"] == [
            "private prompt", "job 1", "job 2", "job 3"]


async def test_disconnect_restart_no_replay(tmp_path):
    s = Setup(tmp_path)
    async with s.open(agent=False):
        task = s.start()
        await until(lambda: s.hub.current and s.hub.current.heartbeat)
        s.fake.resume.clear()
        active = asyncio.create_task(s.post())
        await s.fake.started.wait()
        await s.hub.current.ws.close()
        result = await active
        assert result.status_code == 503
        await asyncio.gather(task, return_exceptions=True)
        assert (s.root / "remote-inflight").exists()
        assert (s.runtime / "inflight").exists()
    async with s.open():
        assert (await s.client.get("/health")).json()["recovery"]
        assert (await s.post()).status_code == 503
        assert len([p for p,_ in s.fake.calls if p == "/api/chat"]) == 1


async def test_timeout_and_revocation_waiters(tmp_path):
    s = Setup(tmp_path)
    async with s.open(wait=.35, deadline=1.3):
        s.fake.resume.clear()
        active = asyncio.create_task(s.post())
        await s.fake.started.wait()
        waiter = asyncio.create_task(s.post(1))
        await until(lambda: len(s.app.state.scheduler.pending) == 2)
        manage(s.root, "revoke", s.keys[1]["id"])
        assert (await waiter).status_code == 401
        assert (await s.post(2)).status_code == 504
        result = await active
        assert result.status_code == 504
        assert s.hub.recovery
        assert (await s.post(3)).status_code == 503


@pytest.mark.parametrize("failure", ["truncated", "external", "offline"])
async def test_runtime_faults(tmp_path, failure):
    s = Setup(tmp_path)
    if failure == "external":
        s.fake.loaded = TAG
    elif failure == "offline":
        s.fake.fail = "/api/version"
    else:
        s.fake.ending = None
    async with s.open():
        response = await s.post(stream=True)
        if failure == "truncated":
            assert '"error"' in response.text and "[DONE]" not in response.text
            assert s.hub.recovery and s.local.recovery
        else:
            assert response.status_code == 503
            assert all(p not in ("/api/chat", "/api/generate") for p,_ in s.fake.calls)


async def hello(ws):
    welcome = await receive(ws)
    assert isinstance(welcome, Welcome)
    guard = asyncio.Lock()
    await send(ws, Hello(session=welcome.session), guard)
    await send(ws, Heartbeat(session=welcome.session, seq=0, busy=False,
        inventory=Inventory(reachable=True, ready=True, models=[MODEL])), guard)
    assert isinstance(await receive(ws), Pong)
    return welcome.session, guard


@pytest.mark.parametrize("bad", ["version", "duplicate", "stale", "oversize", "unexpected", "silence"])
async def test_wire_rejections(tmp_path, bad):
    s = Setup(tmp_path)
    async with s.open(agent=False, offline=.25):
        async with s.socket() as ws:
            session, guard = await hello(ws)
            valid = dict(type="heartbeat", v=1, session=session, seq=1, busy=False,
                         inventory={"reachable": False})
            if bad == "version":
                await ws.send(json.dumps(dict(valid, v=2)))
            elif bad == "duplicate":
                await ws.send(json.dumps(dict(valid, seq=0)))
            elif bad == "stale":
                await ws.send(json.dumps(dict(valid, session="0"*32)))
            elif bad == "oversize":
                await ws.send("x" * 65537)
            elif bad == "unexpected":
                await send(ws, Ack(session=session, job="0"*32, seq=0), guard)
            with pytest.raises(ConnectionClosed):
                async with asyncio.timeout(2):
                    await ws.recv()
            await until(lambda: s.hub.current is None)
            status = (await s.client.get("/v1/status", headers=headers(s.keys[0]))).json()
            assert status["snapshot"]["connection"]["stale"]
            assert not (await s.client.get("/health")).json()["connected"]


@pytest.mark.parametrize("bad", ["lost_ack", "wrong_job", "out_of_order", "revoke"])
async def test_ambiguous_job_protocol(tmp_path, bad):
    s = Setup(tmp_path)
    async with s.open(agent=False, offline=.4, deadline=1.5):
        async with s.socket() as ws:
            session, guard = await hello(ws)
            request = asyncio.create_task(s.post())
            job = await receive(ws)
            assert isinstance(job, Job)
            if bad == "wrong_job":
                await send(ws, Ack(session=session, job="0"*32, seq=0), guard)
            elif bad == "out_of_order":
                await send(ws, Text(session=session, job=job.job, seq=1,
                                    field="content", text="synthetic"), guard)
            elif bad == "revoke":
                manage(s.root, "revoke", s.server["id"], kind="server")
            result = await request
            assert result.status_code in (503, 504)
            assert (s.root / "remote-inflight").exists() and s.hub.recovery


async def test_private_enrollment_and_shared_lease(tmp_path):
    s = Setup(tmp_path)
    root = tmp_path / "enrollment"
    uri = "wss://127.0.0.1:8001/connector"
    with pytest.raises(ValueError):
        enroll(root, uri, s.root / "ca.pem", "0"*64, s.server["secret"])
    enroll(root, uri, s.root / "ca.pem", s.fingerprint, s.server["secret"])
    assert load(root)[0] == uri
    assert load(root)[1].check_hostname
    assert s.server["secret"] not in (s.root / "servers.json").read_text()
    with pytest.raises(ValueError):
        enroll(root, uri, s.root / "ca.pem", s.fingerprint, s.server["secret"])
    for bad in ("ws://127.0.0.1:8001/connector", "wss://0.0.0.0:8001/connector",
                "wss://8.8.8.8:8001/connector", uri+"?token=no"):
        with pytest.raises(ValueError):
            endpoint(bad)
    async with s.open():
        with pytest.raises(BlockingIOError):
            with lock(s.runtime, "instance"):
                pytest.fail("legacy lease bypass")
    assert HEARTBEAT_SECONDS == 10 and OFFLINE_SECONDS == 30
    assert all(0.5 <= retry_delay(i) <= 30 for i in range(20))


@pytest.mark.skipif(os.name != "nt", reason="Actual Windows NTFS verification")
async def test_windows_native_state(tmp_path):
    import win32security
    from gateway.windows_state import user_sid
    root = tmp_path / "private"
    ensure_root(root)
    path = root / "record"
    atomic(path, b"one")
    atomic(path, b"two")
    assert read_private(path, 9) == b"two"
    descriptor = win32security.GetNamedSecurityInfo(str(root), win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
    assert descriptor.GetSecurityDescriptorOwner() == user_sid()
    assert descriptor.GetSecurityDescriptorDacl().GetAceCount() == 1
    with lock(root, "test"):
        with pytest.raises(BlockingIOError):
            with lock(root, "test"):
                pytest.fail("lock bypass")
    # A permissive ACL must fail closed.
    acl = descriptor.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, 1,
                            win32security.CreateWellKnownSid(win32security.WinWorldSid, None))
    win32security.SetNamedSecurityInfo(str(root), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION, None, None, acl, None)
    with pytest.raises(OSError):
        private(root)


async def test_idle_reconnect_inventory_and_no_replay(tmp_path):
    s = Setup(tmp_path)
    async with s.open(agent=False):
        first = s.start()
        await until(lambda: s.hub.current and s.hub.current.heartbeat)
        old = s.hub.current.id
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await until(lambda: s.hub.current is None)
        assert not (await s.client.get("/health")).json()["connected"]
        s.fake.tags = [{"name": TAG}]
        second = s.start()
        try:
            await until(lambda: s.hub.current and s.hub.current.heartbeat)
            assert s.hub.current.id != old
            result = await s.client.get("/v1/models", headers=headers(s.keys[0]))
            assert [m["id"] for m in result.json()["data"]] == [MODEL]
            assert (await s.post(model="qwen3.5-4b")).status_code == 503
            assert not s.fake.started.is_set()
            assert not s.hub.recovery
        finally:
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)


async def test_server_revocation_active(tmp_path):
    s = Setup(tmp_path)
    async with s.open():
        s.fake.resume.clear()
        request = asyncio.create_task(s.post())
        await s.fake.started.wait()
        manage(s.root, "revoke", s.server["id"], kind="server")
        result = await request
        assert result.status_code == 503
        await until(lambda: s.local.recovery)
        assert s.hub.recovery and (s.root / "remote-inflight").exists()
        assert (await s.post(1)).status_code == 503


async def test_slow_result_consumer_keeps_heartbeat_and_fails_closed(tmp_path):
    from gateway.inference import Completion
    s = Setup(tmp_path)
    async with s.open(agent=False, deadline=1.3, offline=.4):
        async with s.socket() as ws:
            session, guard = await hello(ws)
            async def emit(*_, **__):
                await asyncio.sleep(2)
            # Direct remote adapter test with bounded downstream delivery.
            from gateway.schemas import Chat
            chat = Chat.model_validate(dict(BODY, stream=True))
            record = {"id": "f"*32}
            runner = asyncio.create_task(s.hub.run(chat, record, Completion(chat, record["id"], emit), lambda: None))
            job = await receive(ws)
            await send(ws, Ack(session=session, job=job.job, seq=0), guard)
            await send(ws, Text(session=session, job=job.job, seq=1, field="content", text="x"), guard)
            await asyncio.sleep(.02)
            await send(ws, Heartbeat(session=session, seq=1, busy=True,
                inventory=Inventory(reachable=True, ready=True, models=[MODEL])), guard)
            assert isinstance(await receive(ws), Pong)
            with suppress(ConnectionClosed):
                for seq in range(2, 45):
                    await send(ws, Text(session=session, job=job.job, seq=seq,
                                        field="content", text="x"), guard)
            await until(lambda: s.hub.current is None)
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
            assert s.hub.recovery and (s.root / "remote-inflight").exists()


async def test_connector_rejects_overlapping_jobs(tmp_path):
    from websockets.asyncio.server import serve
    from gateway.schemas import Chat
    s = Setup(tmp_path)
    session = "a" * 32
    guard = asyncio.Lock()
    observed = asyncio.Event()
    async def malicious(ws):
        await send(ws, Welcome(session=session), guard)
        assert isinstance(await receive(ws), Hello)
        assert isinstance(await receive(ws), Heartbeat)
        await send(ws, Pong(session=session, seq=0), guard)
        chat = Chat.model_validate(BODY)
        await send(ws, Job(session=session, job="b"*32, ordinal=1, chat=chat), guard)
        await s.fake.started.wait()
        await send(ws, Job(session=session, job="c"*32, ordinal=2, chat=chat), guard)
        observed.set()
        await ws.wait_closed()

    s.fake.resume.clear()
    async with serve(malicious, "127.0.0.1", 0, ssl=server_tls(s.root), **WS_OPTIONS) as server:
        url = f"wss://127.0.0.1:{server.sockets[0].getsockname()[1]}/connector"
        async with local_runtime(s.runtime, httpx.MockTransport(s.fake)) as runtime:
            with pytest.raises(ProtocolError):
                async with asyncio.timeout(3):
                    await run_session(url, s.tls, s.server["secret"], runtime, heartbeat=.1, offline=1)
            assert observed.is_set()
            assert runtime.recovery and (s.runtime / "inflight").exists()
            assert len([p for p,_ in s.fake.calls if p == "/api/chat"]) == 1


async def test_transport_schemas_trust_and_redaction(tmp_path):
    from central.protocol import receive
    class FakeWS:
        def __init__(self, raw):
            self.raw = raw
        async def recv(self):
            return self.raw
    for raw in ('{"type":"hello","v":1,"v":1,"session":"' + "a"*32 + '"}',
                '{"type":"hello","session":"' + "a"*32 + '"}',
                b"binary", " " * 65537):
        with pytest.raises(ProtocolError):
            await receive(FakeWS(raw))
    s = Setup(tmp_path)
    pem = (s.root / "ca.pem").read_bytes()
    with pytest.raises(ValueError):
        client_tls(pem + pem)
    async with s.open():
        for args in (dict(think=1), dict(tools=[]), dict(max_tokens=1025), dict(stream_options={"include_usage": True})):
            assert (await s.post(**args)).status_code == 400
        assert not s.fake.started.is_set()


async def test_central_launcher_actual_loopback(tmp_path):
    """Real foreground launcher with isolated synthetic home, not owner config."""
    import socket
    import subprocess
    import sys
    home = tmp_path / "home"
    home.mkdir()
    root = home / ".ownio-central"
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8000))
        except OSError:
            pytest.skip("Loopback REST port 8000 is already in use")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    provision(root, "127.0.0.1", port)
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
    process = subprocess.Popen([sys.executable, "-m", "central"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with asyncio.timeout(15):
            async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", trust_env=False) as client:
                while True:
                    assert process.poll() is None, "Central exited before serving"
                    try:
                        response = await client.get("/health")
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(.05)
                assert response.json() == dict(alive=True, connected=False, reachable=False,
                                               ready=False, busy=False, recovery=False)
                assert (await client.get("/docs")).is_success
        # WSS real listener rejects synthetic unauthorized enrollment.
        from connector.check_link import check
        await check(f"wss://127.0.0.1:{port}/connector", client_tls((root / "ca.pem").read_bytes()))
    finally:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


async def test_client_disconnect_waiting_and_active(tmp_path):
    s = Setup(tmp_path)
    async with s.open():
        s.fake.resume.clear()
        signals = []
        async def direct(key):
            scope = dict(type="http", method="POST", path=URL, query_string=b"",
                         headers=[(b"authorization", headers(key)["Authorization"].encode())])
            events = asyncio.Queue()
            signals.append(events)
            events.put_nowait(dict(type="http.request", body=json.dumps(BODY).encode()))
            async def send_response(event):
                pytest.fail("Response after disconnect")
            await s.app(scope, events.get, send_response)
        first = asyncio.create_task(direct(s.keys[0]))
        await s.fake.started.wait()
        second = asyncio.create_task(direct(s.keys[1]))
        await until(lambda: len(s.app.state.scheduler.pending) == 2)
        signals[1].put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(second, 2)
        assert len(s.app.state.scheduler.pending) == 1
        signals[0].put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(first, 4)
        await until(lambda: s.local.recovery)
        assert s.hub.recovery and not s.app.state.scheduler.pending
        assert (s.root / "remote-inflight").exists()


async def test_metadata_rotation_and_corrupt_server_registry(tmp_path):
    from gateway.metrics import Metrics
    s = Setup(tmp_path)
    metrics = Metrics(s.root, 220)
    for i in range(75):
        metrics.record(dict(id=str(i), outcome="rejected"))
    files = list(s.root.glob("requests-*.jsonl"))
    assert len(files) == 5
    for path in files:
        private(path)
        assert path.stat().st_size <= 220
    async with s.open():
        atomic(s.root / "servers.json", b"[]")
        await until(lambda: s.hub.current is None)
        assert not (await s.client.get("/health")).json()["ready"]
        assert (await s.post()).status_code == 503
