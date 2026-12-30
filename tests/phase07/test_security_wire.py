"""Synthetic peers only: reject ambiguous JSON before identity or runtime effects."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from central.managed.fleet import PolicyHub
from connector import policy


class Socket:
    subprotocol = policy.PROTOCOL

    def __init__(self, *frames):
        self.frames = iter(frames)
        self.sent = []
        self.closed = False

    async def recv(self):
        return next(self.frames)

    async def send(self, value):
        self.sent.append(value)

    async def close(self, **kwargs):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.mark.asyncio
async def test_enrollment_rejects_duplicate_identity():
    hub = PolicyHub.__new__(PolicyHub)
    accepted = []
    hub.consume = lambda proof, setup: accepted.append(setup) or {"ok": True}
    hardware = str(uuid4())
    body = json.dumps({"hardware": hardware, "specs": {}, "models": []})
    valid = Socket(body)
    valid.setup = "synthetic"
    await hub.handler(valid)
    assert len(accepted) == 1 and valid.sent and not valid.closed
    ambiguous = Socket(body.replace('"hardware":', '"hardware":"other","hardware":'))
    ambiguous.setup = "synthetic"
    await hub.handler(ambiguous)
    assert ambiguous.closed and not ambiguous.sent
    assert len(accepted) == 1


@pytest.mark.asyncio
async def test_connector_rejects_ambiguous_enrollment_reply(monkeypatch, tmp_path):
    server, enrollment = uuid4(), uuid4()
    body = json.dumps({"server": str(server), "enrollment": str(enrollment)})
    monkeypatch.setattr(policy, "hardware", lambda *args: str(uuid4()))
    monkeypatch.setattr(policy, "socket", lambda *args: Socket(body))
    token = "ownio_enroll_" + "a"*43
    assert await policy.register(tmp_path, "fixture", None, token, []) == (server, enrollment)
    monkeypatch.setattr(policy, "socket", lambda *args: Socket(body.replace('"server":', '"server":"other","server":')))
    with pytest.raises(ValueError):
        await policy.register(tmp_path, "fixture", None, token, [])


@pytest.mark.asyncio
async def test_connector_rejects_duplicate_job_before_ack(monkeypatch, tmp_path):
    session = "a"*32
    job = json.dumps({"session": session, "job": "b"*32, "chat": {
        "model": "qwen3.5-2b", "messages": [{"role": "user", "content": "fixture"}]},
        "runtime_tag": "fixture:tag", "artifact_digest": "sha256:"+"c"*64})
    ws = Socket(session, job.replace('"job":', '"job":"other","job":'))
    monkeypatch.setattr(policy, "hardware", lambda *args: str(uuid4()))
    monkeypatch.setattr(policy, "socket", lambda *args, **kwargs: ws)
    async def inventory(*args, **kwargs):
        return []
    monkeypatch.setattr(policy, "inventory", inventory)
    runtime = SimpleNamespace(approved=["qwen3.5-2b"])
    with pytest.raises(ValueError):
        await policy.session(tmp_path, "fixture", None, "synthetic", runtime)
    assert len(ws.sent) == 2  # Hardware proof and heartbeat only, no ACK or runtime entry.


@pytest.mark.asyncio
async def test_legacy_reconciliation_rejects_duplicate_challenge():
    hub = PolicyHub.__new__(PolicyHub)
    applied = []
    hub.reconcile_legacy = lambda *args: applied.append(args)
    ws = Socket('{"hardware":"fixture","challenge":"one","challenge":"two"}')
    ws.legacy = True
    await hub.handler(ws)
    assert ws.closed and not ws.sent and not applied


@pytest.mark.asyncio
async def test_duplicate_heartbeat_does_not_update_registry_or_presence():
    hub = PolicyHub.__new__(PolicyHub)
    sid = uuid4()
    peer = SimpleNamespace(sid=sid, session="a"*32, managed=False, closed=False, seq=-1)
    hub.identify = lambda *args: peer
    hub.sessions, hub.manual_recovery = {}, {}
    hub.max_servers = 1
    hub.changed = lambda: None
    observed = []
    hub.observe = lambda *args: observed.append(args) or ({}, False)
    ws = Socket(str(uuid4()), '{"seq":99,"seq":0,"reachable":true,"idle":true,"artifacts":[]}')
    ws.legacy = False
    await hub.handler(ws)
    assert ws.closed and peer.closed and not observed
    assert peer.seq == -1 and not hub.sessions
