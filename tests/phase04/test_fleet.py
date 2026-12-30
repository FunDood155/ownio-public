"""Phase 04: distinct isolated mock runtimes using actual local TLS WSS."""
import asyncio
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from types import SimpleNamespace
from time import monotonic

import httpx
import httpx2
import openai
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, ConnectionClosed

from central.config import provision, client_tls, server_tls
from central.hub import Hub
from central.limits import Limits, load_limits, save_limits
from central.protocol import (Ack, Heartbeat, Hello, Inventory, Pong, Job, Text, Resources,
                              Welcome, FLEET_SUBPROTOCOL, WS_OPTIONS, send, receive, ProtocolError)
from central.recovery import Recovery, recover
from connector.agent import run_session, inventory
from connector.config import enroll, load, approved_models
from connector.telemetry import Sampler, sample
from gateway.keys import manage, read_keys, authorize, credential, Fault
from gateway.main import create_app, local_runtime
from gateway.schemas import MODELS
from gateway.state import ensure_root, lock, atomic, private, read_private
from tests.gateway.test_api import Fake, BODY, URL, MODEL, TAG, headers
from tests.phase03.test_platform import until

pytestmark = pytest.mark.asyncio
OTHER = "qwen3.5-4b"


class Fleet:
    def __init__(self, tmp_path, model_sets, *, limit=4):
        self.root = tmp_path / "central"
        ensure_root(self.root)
        self.paths, self.fakes, self.keys, self.tokens = [], [], [], []
        self.limit = limit
        self.fingerprint = provision(self.root, "127.0.0.1", 8001)
        self.tls = client_tls((self.root / "ca.pem").read_bytes())
        self.keys = [manage(self.root, "create", f"dev {i}", i == 0) for i in range(10)]
        for i, models in enumerate(model_sets):
            path = tmp_path / f"runtime-{i}"
            ensure_root(path)
            self.paths.append(path)
            fake = Fake()
            fake.tags = [{"name": MODELS[m]} for m in models]
            self.fakes.append(fake)
            self.tokens.append(manage(self.root, "create", f"server {i}", kind="server",
                                      server_limit=limit))
        self.tasks = {}
        self.runtimes = {}

    @asynccontextmanager
    async def open(self, *, connect_servers=True, models_per_server=20, **limits):
        self.hub = Hub(self.root, "127.0.0.1", 0, server_tls(self.root), offline=1.0,
                       max_servers=self.limit, models_per_server=models_per_server)
        self.app = create_app(self.root, remote=self.hub, **limits)
        async with self.app.router.lifespan_context(self.app), AsyncExitStack() as stack:
            self.url = f"wss://127.0.0.1:{self.hub.server.sockets[0].getsockname()[1]}/connector"
            self.client = await stack.enter_async_context(httpx.AsyncClient(
                base_url="http://127.0.0.1", transport=httpx.ASGITransport(app=self.app)))
            self.tasks = {}
            try:
                for i, path in enumerate(self.paths):
                    stack.enter_context(lock(path, "instance"))
                    self.runtimes[i] = await stack.enter_async_context(local_runtime(
                        path, httpx.MockTransport(self.fakes[i])))
                    if connect_servers:
                        await self.start(i)
                yield self
            finally:
                for task in self.tasks.values():
                    task.cancel()
                await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    async def start(self, i):
        sampler = SimpleNamespace(snapshot=lambda: Resources(sampled_at=10, age_s=.1, os="Linux",
            cpu_percent=15.0, ram_total=200, ram_used=80))
        self.tasks[i] = asyncio.create_task(run_session(self.url, self.tls, self.tokens[i]["secret"],
            self.runtimes[i], heartbeat=.06, offline=1, sampler=sampler))
        await until(lambda: self.identity(i) in self.hub.sessions and self.hub.sessions[self.identity(i)].heartbeat)

    async def stop(self, i):
        self.tasks[i].cancel()
        await asyncio.gather(self.tasks.pop(i), return_exceptions=True)
        await until(lambda: self.identity(i) not in self.hub.sessions)

    def identity(self, i):
        return self.tokens[i]["id"]

    def session(self, i):
        return self.hub.sessions[self.identity(i)]

    async def post(self, i=0, model=MODEL, **body):
        return await self.client.post(URL, headers=headers(self.keys[i]), json=dict(BODY, model=model, **body))

    async def status(self):
        return (await self.client.get("/v1/status", headers=headers(self.keys[0]))).json()

    async def model_ids(self):
        response = await self.client.get("/v1/models", headers=headers(self.keys[0]))
        return [row["id"] for row in response.json()["data"]]

    def marker(self, i):
        return self.root / ("remote-inflight-" + self.identity(i))

    def socket(self, i, **kwargs):
        return connect(self.url, ssl=self.tls, proxy=None, additional_headers=headers(self.tokens[i]), **WS_OPTIONS, **kwargs)


async def test_replica_discovery_and_owner_status(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [MODEL, OTHER], []])
    async with f.open():
        assert await f.model_ids() == [MODEL, OTHER]
        health = (await f.client.get("/health")).json()
        assert health == dict(alive=True, reachable=True, connected=True, ready=True, busy=False, recovery=False)
        status = await f.status()
        rows = status["snapshot"]["servers"]
        assert len(rows) == 3 and sum(row["ready"] for row in rows) == 2
        assert all(row["protocol"] == 2 for row in rows)
        assert all(row["resources"]["cpu_percent"] == 15.0 for row in rows)
        assert rows[2]["resources"]["gpu_temperature_c"] is None
        assert (await f.client.get("/v1/status", headers=headers(f.keys[1]))).status_code == 403
        await f.stop(0)
        assert await f.model_ids() == [MODEL, OTHER]
        await f.stop(1)
        assert await f.model_ids() == []
        status = await f.status()
        assert not status["health"]["ready"]
        assert sum(row["stale"] for row in status["snapshot"]["servers"]) == 2
        await f.start(1)
        assert await f.model_ids() == [MODEL, OTHER]


async def test_independent_concurrent_sdk_and_metrics(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open():
        for fake in f.fakes:
            fake.resume.clear()
        one = asyncio.create_task(f.post(0, MODEL, stream=True, stream_options={"include_usage": True}))
        two = asyncio.create_task(f.post(1, OTHER, stream=True, stream_options={"include_usage": True}))
        await asyncio.wait_for(asyncio.gather(*(fake.started.wait() for fake in f.fakes)), 3)
        assert f.app.state.scheduler.active_count == 2
        assert (await f.post(0, OTHER)).status_code == 429
        status = await f.status()
        assert status["active_count"] == 2 and status["waiting"] == 0
        assert sum(row["busy"] for row in status["snapshot"]["servers"]) == 2
        assert f.marker(0).exists() and f.marker(1).exists()
        for fake in f.fakes:
            fake.resume.set()
        for response in await asyncio.gather(one, two):
            assert response.text.endswith("data: [DONE]\n\n") and '"total_tokens":5' in response.text
        assert f.app.state.scheduler.active_count == 0
        assert not f.marker(0).exists() and not f.marker(1).exists()
        async with openai.AsyncOpenAI(api_key=f.keys[2]["secret"], base_url="http://127.0.0.1/v1",
                max_retries=0, http_client=httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=f.app), trust_env=False)) as sdk:
            stream = await sdk.chat.completions.create(**dict(BODY, model=OTHER), stream=True,
                                                      stream_options={"include_usage": True})
            chunks = [chunk async for chunk in stream]
            assert chunks[-1].usage.total_tokens == 5
            assert len({c.id for c in chunks}) == 1
        status = await f.status()
        assert status["totals"]["completed"] == 3
        assert status["per_server"][f.identity(0)]["completed"] == 1
        assert status["per_server"][f.identity(1)]["completed"] == 2
        logs = (f.root / "requests-0.jsonl").read_text()
        for value in ("private prompt", "private answer", f.tokens[0]["secret"], f.keys[0]["secret"]):
            assert value not in logs + json.dumps(status)


async def test_model_aware_fifo_and_global_wait_bound(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open(capacity=2, wait=3, deadline=4):
        f.fakes[0].resume.clear()
        a = asyncio.create_task(f.post(0))
        await f.fakes[0].started.wait()
        b = asyncio.create_task(f.post(1, messages=[{"role":"user","content":"first queued"}]))
        await until(lambda: f.app.state.scheduler.waiting == 1)
        c = asyncio.create_task(f.post(2, messages=[{"role":"user","content":"second queued"}]))
        await until(lambda: f.app.state.scheduler.waiting == 2)
        assert (await f.post(3)).status_code == 503
        # An unrelated model must use the free second server, even with full waiting queue.
        assert (await f.post(4, OTHER)).status_code == 200
        assert f.app.state.scheduler.waiting == 2
        f.fakes[0].resume.set()
        assert all(r.status_code == 200 for r in await asyncio.gather(a,b,c))
        calls = [data["messages"][0]["content"] for path,data in f.fakes[0].calls if path == "/api/chat"]
        assert calls == ["private prompt", "first queued", "second queued"]


async def test_warm_preference_fair_ties_and_busy_replica(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [MODEL]])
    async with f.open():
        chosen = min(range(2), key=f.identity)
        assert (await f.post()).is_success
        assert f.fakes[chosen].started.is_set()
        # Warm wins despite the other cold replica being less recently assigned.
        assert (await f.post(1)).is_success
        assert len([p for p,_ in f.fakes[chosen].calls if p == "/api/chat"]) == 2
        f.fakes[chosen].resume.clear()
        f.fakes[chosen].started.clear()
        request = asyncio.create_task(f.post(2))
        await f.fakes[chosen].started.wait()
        assert (await f.post(3)).is_success
        other = 1 - chosen
        assert f.fakes[other].started.is_set()
        f.fakes[chosen].resume.set()
        assert (await request).is_success
        # Both warm -> least recently assigned, which was the formerly busy server.
        expected = min(f.hub.sessions.values(), key=lambda s: (s.assigned, s.key_id)).key_id
        assert f.hub.choose(MODEL, False).key_id == expected


async def test_failure_isolation_and_restart(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open():
        f.fakes[0].resume.clear()
        active = asyncio.create_task(f.post())
        await f.fakes[0].started.wait()
        await f.hub.sessions[f.identity(0)].ws.close()
        assert (await active).status_code == 503
        await until(lambda: f.runtimes[0].recovery)
        assert f.marker(0).exists() and (f.paths[0] / "inflight").exists()
        assert (await f.post(1, OTHER)).is_success
        h = (await f.client.get("/health")).json()
        assert h["ready"] and h["recovery"]
        assert (await f.post(2)).status_code == 503
    # Simulate expiry on the independent healthy runtime before restart.
    f.fakes[1].loaded = None
    async with f.open():
        assert f.hub.ledger.quarantined(f.identity(0))
        assert not f.hub.ledger.quarantined(f.identity(1))
        assert (await f.post(3, OTHER)).is_success
        assert (await f.post(4)).status_code == 503
        assert len([p for p,_ in f.fakes[0].calls if p == "/api/chat"]) == 1
    with lock(f.root, "instance"):
        recover(f.root, f.identity(0))
    assert not f.marker(0).exists() and (f.paths[0] / "inflight").exists()


async def test_revocation_independent_and_live_policy(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open():
        with pytest.raises(InvalidStatus) as error:
            async with f.socket(0):
                pytest.fail("duplicate")
        assert error.value.response.status_code == 409
        f.fakes[0].resume.clear()
        request = asyncio.create_task(f.post())
        await f.fakes[0].started.wait()
        manage(f.root, "revoke", f.identity(0), kind="server", server_limit=4)
        assert (await request).status_code == 503
        await until(lambda: f.identity(0) not in f.hub.sessions)
        with pytest.raises(InvalidStatus):
            async with f.socket(0):
                pytest.fail("revoked")
        assert (await f.post(1, OTHER)).is_success
        manage(f.root, "models", f.identity(1), kind="server", models=[], server_limit=4)
        await until(lambda: f.session(1).approved == [])
        assert await f.model_ids() == []
        assert (await f.post(2, OTHER)).status_code == 503


async def test_queue_timeout_and_cancelled_waiter(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open(wait=.15, deadline=1.0):
        f.fakes[0].resume.clear()
        active = asyncio.create_task(f.post())
        await f.fakes[0].started.wait()
        queued = asyncio.create_task(f.post(1))
        await until(lambda: f.app.state.scheduler.waiting == 1)
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        assert f.app.state.scheduler.waiting == 0
        assert (await f.post(2)).status_code == 504
        assert (await f.post(3, OTHER)).is_success
        assert (await active).status_code == 504
        assert f.marker(0).exists()
        assert not f.marker(1).exists()


async def test_registry_legacy_migration_and_limits(tmp_path):
    f = Fleet(tmp_path, [[MODEL]], limit=2)
    old = json.loads((f.root / "servers.json").read_text())
    assert "models" not in old[0]
    before = read_private(f.root / "servers.json", 65536)
    assert authorize(f.root, credential("Bearer " + f.tokens[0]["secret"], "server"), "server").id == f.identity(0)
    atomic(f.root / "remote-inflight", b"a"*32)
    ledger = Recovery(f.root)
    ledger.load()
    assert f.marker(0).exists() and not (f.root / "remote-inflight").exists()
    assert ledger.quarantined(f.identity(0)) and not ledger.global_block
    assert read_private(f.root / "servers.json", 65536) == before
    second = manage(f.root, "create", "other", kind="server", server_limit=2, models=[OTHER])
    assert not ledger.quarantined(second["id"])
    with pytest.raises(ValueError):
        manage(f.root, "create", "too many", kind="server", server_limit=2)
    assert len(read_keys(f.root, "server")) == 2
    assert f.tokens[0]["secret"] not in (f.root / "servers.json").read_text()
    assert load_limits(f.root) == Limits()
    save_limits(f.root, Limits(servers=2, waiting=7, models_per_server=1))
    assert load_limits(f.root).waiting == 7
    with pytest.raises(ValueError):
        Limits(servers=17)
    atomic(f.root / "remote-inflight", b"b"*32)
    ledger.load()
    assert ledger.global_block  # ambiguous old identity, never guess
    recover(f.root)
    ledger.load()
    assert ledger.quarantined(f.identity(0)) and not ledger.quarantined(second["id"])
    atomic(f.root / "remote-inflight-foreign", b"c"*32)
    with pytest.raises(ValueError):
        ledger.load()


async def test_model_policy_caps_incompatible_and_external(tmp_path):
    f = Fleet(tmp_path, [[MODEL, OTHER], [MODEL]])
    f.fakes[1].tags = [{"name": TAG, "remote_host": "not-local"},
                      {"name": MODELS[OTHER] + "-other"}]
    async with f.open(models_per_server=1):
        assert await f.model_ids() == []
        rows = (await f.status())["snapshot"]["servers"]
        assert rows[0]["inventory_issue"] == "inventory_limit"
        assert rows[1]["last_inventory"]["models"] == []
        assert not (await f.client.get("/health")).json()["ready"]
        assert (await f.post()).status_code == 503
        assert all(not fake.started.is_set() for fake in f.fakes)
    # Raw inventory limit does not claim completeness or trigger a download.
    f.fakes[0].tags = [{"name": f"unapproved:{i}"} for i in range(257)]
    async with f.open():
        assert f.session(0).heartbeat.inventory.issue == "inventory_limit"


async def test_v1_compatibility_and_malformed_v2_isolated(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open(connect_servers=False):
        await f.start(1)
        async with f.socket(0) as ws:  # old Phase 03 peer, no subprotocol
            welcome = await receive(ws)
            assert welcome.v == 1
            guard = asyncio.Lock()
            await send(ws, Hello(session=welcome.session), guard)
            await send(ws, Heartbeat(session=welcome.session, seq=0, busy=False,
                                    inventory=Inventory(reachable=True, ready=True, models=[MODEL])), guard)
            assert isinstance(await receive(ws), Pong)
            assert await f.model_ids() == [MODEL, OTHER]
            # A v1 peer must not sneak v2 fields into its heartbeat.
            await ws.send(json.dumps({"v":1,"type":"heartbeat","session":welcome.session,"seq":1,
                "busy":False,"inventory":{"reachable":True},"inventory_age_s":0.0}))
            with pytest.raises(ConnectionClosed):
                await ws.recv()
        assert (await f.post(1, OTHER)).is_success
        with pytest.raises(InvalidStatus):
            async with f.socket(0, subprotocols=["ownio.unknown"]):
                pytest.fail("unsupported protocol")


async def test_telemetry_missing_invalid_stale_and_private(tmp_path, monkeypatch):
    import connector.telemetry as telemetry
    def denied(*_, **__):
        raise PermissionError
    monkeypatch.setattr(telemetry.psutil, "cpu_percent", denied)
    monkeypatch.setattr(telemetry.psutil, "virtual_memory", denied)
    monkeypatch.setattr(telemetry.psutil, "disk_usage", denied)
    result = sample(tmp_path, first=True)
    assert result.cpu_percent is None and result.ram_total is None and result.disk_used is None
    assert result.gpu_percent is None
    with pytest.raises(ValueError):
        Resources(sampled_at=1, age_s=0, os="Linux", ram_total=100, ram_used=101)
    with Sampler(tmp_path, interval=.05) as sampler:
        await until(lambda: sampler.snapshot() is not None)
        assert sampler.snapshot().ram_used is None
    assert not sampler.thread.is_alive()
    f = Fleet(tmp_path, [[MODEL]])
    async with f.open(connect_servers=False):
        async with f.socket(0, subprotocols=[FLEET_SUBPROTOCOL]) as ws:
            welcome = await receive(ws)
            guard = asyncio.Lock()
            await send(ws, Hello(session=welcome.session), guard)
            await send(ws, Heartbeat(session=welcome.session, seq=0, busy=False,
                inventory=Inventory(reachable=True, ready=True, models=[MODEL], installed=[MODEL],
                    approved=[MODEL], capabilities={MODEL:[False,True]}),
                inventory_age_s=60, resources=Resources(sampled_at=1, age_s=60, os="Windows")), guard)
            assert isinstance(await receive(ws), Pong)
            status = await f.status()
            assert status["snapshot"]["servers"][0]["resources"]["stale"]
            assert status["snapshot"]["servers"][0]["stale"]
            assert not status["health"]["ready"]
            assert await f.model_ids() == []
            assert (await f.post()).status_code == 503


async def test_native_foreground_central_interrupt_restarts(tmp_path):
    """Real isolated launcher; actual signals on this OS, no runtime or real state."""
    home = tmp_path / "home"
    home.mkdir()
    root = home / ".ownio-central"
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8000))
        except OSError:
            pytest.skip("REST port in use")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    provision(root, "127.0.0.1", port)
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    for _ in range(2):
        process = subprocess.Popen([sys.executable, "-m", "central"], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=creationflags)
        try:
            async with asyncio.timeout(15):
                async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", trust_env=False) as client:
                    while True:
                        assert process.poll() is None
                        try:
                            assert (await client.get("/health")).is_success
                            break
                        except httpx.ConnectError:
                            await asyncio.sleep(.05)
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            output, _ = process.communicate(timeout=15)
            assert process.returncode == 0, output
            assert "Central started." in output and "Central stopping..." in output
            assert output.rstrip().endswith("Central stopped.")
            assert "Traceback" not in output and "CancelledError" not in output
            for check_port in (8000, port):
                with socket.socket() as probe:
                    probe.settimeout(.3)
                    assert probe.connect_ex(("127.0.0.1", check_port)) != 0
            with lock(root, "instance"):
                pass
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=3)


async def test_capability_filter_real_v1_and_v2(tmp_path):
    from connector.agent import Connection
    f = Fleet(tmp_path, [[MODEL], [MODEL]])
    # v2 peer advertises only non-thinking capability.
    async def no_think(request):
        if request.url.path == "/api/show":
            return httpx.Response(200,json={"thinking":{"values":[False]}})
        return await f.fakes[0](request)
    async with f.open(connect_servers=False), local_runtime(
            f.paths[0], httpx.MockTransport(no_think)) as runtime:
        f.runtimes[0] = runtime
        await f.start(0)
        assert (await f.post(think=True)).status_code == 400
        async def old_peer():
            async with f.socket(1) as ws:
                assert ws.subprotocol is None
                await Connection(ws, f.runtimes[1], .06, 1).run()
        f.tasks[1] = asyncio.create_task(old_peer())
        await until(lambda: f.identity(1) in f.hub.sessions and f.session(1).heartbeat)
        result = await f.post(1, think=True, stream=True, stream_options={"include_usage":True})
        assert result.text.endswith("data: [DONE]\n\n")
        assert '"reasoning_content"' in result.text
        assert f.fakes[1].started.is_set() and not f.fakes[0].started.is_set()
        assert (await f.status())["snapshot"]["servers"][1]["protocol"] == 1


async def test_local_approval_and_enrollment_migration(tmp_path):
    from connector.config import set_models
    f = Fleet(tmp_path, [[MODEL, OTHER]])
    config = tmp_path / "config"
    url = "wss://127.0.0.1:8001/connector"
    enroll(config, url, f.root / "ca.pem", f.fingerprint, f.tokens[0]["secret"])
    assert approved_models(config) == list(MODELS)
    before = load(config)
    set_models(config, [MODEL])
    after = load(config)
    assert after[0] == before[0] and after[2] == before[2]
    assert after[1].check_hostname and approved_models(config) == [MODEL]
    private(config / "enrollment.json")
    async with local_runtime(f.paths[0], httpx.MockTransport(f.fakes[0]), approved=[MODEL]) as runtime:
        info = await inventory(runtime, fleet=True)
        assert info.installed == [MODEL, OTHER] and info.models == [MODEL]
        assert info.approved == [MODEL]
    set_models(config, [])
    assert approved_models(config) == []


async def test_malformed_result_isolates_other_server(tmp_path):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open(connect_servers=False):
        await f.start(1)
        async with f.socket(0) as ws:
            welcome = await receive(ws)
            guard = asyncio.Lock()
            await send(ws, Hello(session=welcome.session), guard)
            await send(ws, Heartbeat(session=welcome.session, seq=0, busy=False,
                inventory=Inventory(reachable=True,ready=True,models=[MODEL])), guard)
            assert isinstance(await receive(ws), Pong)
            request = asyncio.create_task(f.post())
            job = await receive(ws)
            assert isinstance(job, Job)
            await send(ws, Ack(session=welcome.session, job=job.job, seq=0), guard)
            # A result correlated to another request can never complete this one.
            await send(ws, Text(session=welcome.session, job="0"*32, seq=1,field="content",text="bad"), guard)
            assert (await request).status_code == 503
            assert f.marker(0).exists()
            assert (await f.post(1, OTHER)).is_success
            assert not f.marker(1).exists()


async def test_real_connector_foreground_interrupt_preserves_runtime(tmp_path):
    """Actual subprocess signal and real WSS; Ollama entirely mocked inside child."""
    f = Fleet(tmp_path, [[MODEL]])
    config = tmp_path / "connector"
    # Create synthetic enrollment only in the temporary directory.
    async with f.open(connect_servers=False):
        enroll(config, f.url, f.root / "ca.pem", f.fingerprint, f.tokens[0]["secret"], approved=[MODEL])
        # Release the test fixture's runtime lease by using another distinct private
        # state directory for the child process (no simultaneous local runtime).
        child_runtime = tmp_path / "child-runtime"
        ensure_root(child_runtime)
        script = """
import asyncio, sys
from pathlib import Path
import httpx
from connector.__main__ import foreground
from connector.config import load
from connector.agent import run_session
from gateway.main import local_runtime
from gateway.state import lock
from tests.gateway.test_api import Fake
config, root = map(Path, sys.argv[1:])
url, tls, token = load(config)
async def main():
    fake = Fake()
    fake.resume.clear()
    with lock(config, 'instance'), lock(root, 'instance'):
        async with local_runtime(root, httpx.MockTransport(fake)) as runtime:
            await foreground(run_session(url, tls, token, runtime, heartbeat=.06, offline=1))
asyncio.run(main())
print('Connector stopped.', flush=True)
"""
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        process = subprocess.Popen([sys.executable, "-c", script, str(config), str(child_runtime)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=flags)
        try:
            await until(lambda: f.identity(0) in f.hub.sessions and f.session(0).heartbeat, timeout=10)
            request = asyncio.create_task(f.post())
            await until(lambda: (child_runtime / "inflight").exists(), timeout=5)
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            output, _ = await asyncio.to_thread(process.communicate, timeout=10)
            assert process.returncode == 0, output
            assert "Connector stopped." in output and "Traceback" not in output
            assert (await request).status_code == 503
            assert (child_runtime / "inflight").exists() and f.marker(0).exists()
            with lock(child_runtime, "instance"):
                pass
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=3)


async def test_central_active_interrupt_durable_marker_and_port_release(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    root = home / ".ownio-central"
    runtime_root = tmp_path / "runtime"
    ensure_root(runtime_root)
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8000))
        except OSError:
            pytest.skip("REST port in use")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    provision(root, "127.0.0.1", port)
    key = manage(root, "create", "synthetic owner", True)
    server = manage(root, "create", "synthetic server", kind="server", server_limit=4)
    tls = client_tls((root / "ca.pem").read_bytes())
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen([sys.executable, "-m", "central"], stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, env=dict(os.environ, HOME=str(home), USERPROFILE=str(home)),
        creationflags=flags)
    fake = Fake()
    fake.resume.clear()
    task = request = None
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", trust_env=False, timeout=20) as client:
            async with asyncio.timeout(15):
                while True:
                    assert process.poll() is None
                    try:
                        await client.get("/health")
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(.05)
            with lock(runtime_root, "instance"):
                async with local_runtime(runtime_root, httpx.MockTransport(fake)) as runtime:
                    task = asyncio.create_task(run_session(f"wss://127.0.0.1:{port}/connector",
                        tls, server["secret"], runtime, heartbeat=.1, offline=1))
                    async with asyncio.timeout(5):
                        while not (await client.get("/health")).json()["ready"]:
                            await asyncio.sleep(.05)
                    request = asyncio.create_task(client.post(URL, headers=headers(key), json=BODY))
                    await asyncio.wait_for(fake.started.wait(), 4)
                    process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                    output, _ = await asyncio.to_thread(process.communicate, timeout=20)
                    assert process.returncode == 0, output
                    assert output.rstrip().endswith("Central stopped.") and "Traceback" not in output
                    result = (await asyncio.gather(request, return_exceptions=True))[0]
                    assert isinstance(result, Exception) or result.status_code >= 400
                    await asyncio.gather(task, return_exceptions=True)
                    assert (runtime_root / "inflight").exists() and runtime.recovery
                    assert (root / ("remote-inflight-" + server["id"])).exists()
        for check_port in (8000, port):
            with socket.socket() as probe:
                assert probe.connect_ex(("127.0.0.1", check_port)) != 0
        with lock(root, "instance"):
            pass
    finally:
        for pending in (task, request):
            if pending and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=3)


async def test_automatic_idle_reconnect_no_replay(tmp_path, monkeypatch):
    import connector.agent as agent
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    monkeypatch.setattr(agent, "retry_delay", lambda _: .02)
    async with f.open(connect_servers=False):
        f.tasks[0] = asyncio.create_task(agent.reconnect(f.url, f.tls, f.tokens[0]["secret"], f.runtimes[0]))
        await until(lambda: f.identity(0) in f.hub.sessions and f.session(0).heartbeat, timeout=5)
        old = f.session(0).id
        await f.session(0).ws.close()
        await until(lambda: f.identity(0) in f.hub.sessions and f.session(0).heartbeat
                    and f.session(0).id != old, timeout=5)
        assert not f.hub.recovery
        assert not f.fakes[0].started.is_set()
        assert await f.model_ids() == [MODEL]


async def test_slow_stream_does_not_block_other_server(tmp_path):
    from gateway.inference import Completion
    from gateway.schemas import Chat
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open(connect_servers=False):
        await f.start(1)
        async with f.socket(0) as ws:
            welcome = await receive(ws)
            guard = asyncio.Lock()
            await send(ws, Hello(session=welcome.session), guard)
            await send(ws, Heartbeat(session=welcome.session, seq=0, busy=False,
                inventory=Inventory(reachable=True,ready=True,models=[MODEL])), guard)
            assert isinstance(await receive(ws), Pong)
            async def slow(*_, **__):
                await asyncio.sleep(5)
            chat = Chat.model_validate(dict(BODY, stream=True))
            record = {"id": "a"*32}
            runner = asyncio.create_task(f.hub.run(chat, record, Completion(chat,record["id"],slow),lambda: None))
            try:
                job = await receive(ws)
                await send(ws, Ack(session=welcome.session, job=job.job, seq=0),guard)
                await send(ws, Text(session=welcome.session,job=job.job,seq=1,field="content",text="x"),guard)
                await asyncio.sleep(.02)
                assert (await f.post(1, OTHER)).is_success
                with suppress(ConnectionClosed):
                    for seq in range(2, 45):
                        await send(ws, Text(session=welcome.session,job=job.job,seq=seq,
                                            field="content",text="x"),guard)
                await until(lambda: f.identity(0) not in f.hub.sessions)
                assert (await f.post(2, OTHER)).is_success
            finally:
                runner.cancel()
                await asyncio.gather(runner,return_exceptions=True)
            assert f.marker(0).exists() and not f.marker(1).exists()


@pytest.mark.parametrize("bad", ["oversized", "stale_epoch", "wrong_direction"])
async def test_invalid_v2_peer_does_not_disrupt_independent_server(tmp_path, bad):
    f = Fleet(tmp_path, [[MODEL], [OTHER]])
    async with f.open(connect_servers=False):
        await f.start(1)
        async with f.socket(0, subprotocols=[FLEET_SUBPROTOCOL]) as ws:
            welcome = await receive(ws)
            guard = asyncio.Lock()
            await send(ws, Hello(session=welcome.session), guard)
            await send(ws, Heartbeat(session=welcome.session, seq=0, busy=False,
                inventory=Inventory(reachable=True,ready=True,models=[MODEL],installed=[MODEL],
                                    approved=[MODEL],capabilities={MODEL:[False,True]}),
                inventory_age_s=0), guard)
            assert isinstance(await receive(ws), Pong)
            if bad == "oversized":
                await ws.send("x"*65537)
            elif bad == "stale_epoch":
                await send(ws, Heartbeat(session="0"*32,seq=1,busy=False,
                    inventory=Inventory(),inventory_age_s=0), guard)
            else:
                await send(ws,Pong(session=welcome.session,seq=1),guard)
            with pytest.raises(ConnectionClosed):
                await ws.recv()
        assert (await f.post(1, OTHER)).is_success
        assert not f.marker(1).exists()


async def test_genuine_listener_failure_is_nonzero(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    root = home / ".ownio-central"
    with socket.socket() as blocked:
        blocked.bind(("127.0.0.1",0))
        blocked.listen(1)
        port = blocked.getsockname()[1]
        provision(root, "127.0.0.1", port)
        result = await asyncio.to_thread(subprocess.run, [sys.executable,"-m","central"],
            env=dict(os.environ,HOME=str(home),USERPROFILE=str(home)),
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=15)
        assert result.returncode != 0
        assert "startup failed" in result.stdout and "Central stopped." not in result.stdout
    with lock(root, "instance"):
        pass


async def test_health_connection_distinct_from_developer_registry(tmp_path):
    f = Fleet(tmp_path, [[MODEL]])
    async with f.open():
        (f.root / "keys.json").unlink()
        health = (await f.client.get("/health")).json()
        assert health["connected"] and health["reachable"] and not health["ready"]
        assert (await f.post()).status_code == 503
