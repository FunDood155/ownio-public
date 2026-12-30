"""Task 008. All backend termination targets belong to the guarded ownio_test fixture."""

import asyncio
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest

from central.managed import control, db
from central.managed.control import Control
from central.managed.db import LOCK, Store
from central.managed.service import BUDGET, action, digest, login, register
from gateway.keys import Fault
from tests.phase04 import test_fleet as fleet
from tests.phase05.test_managed import URL, call, data, owner
from tests.phase05.test_managed import store as store

pytestmark = pytest.mark.asyncio


def idle():
    return SimpleNamespace(closing=False, reserved={}, recovery=False, changed=lambda: None)


def terminate(observer, pid):
    assert observer.execute("SELECT pg_terminate_backend(%s,2000)", (pid,)).fetchone()[0]


def holders(observer):
    return observer.execute(
        "SELECT pid FROM pg_locks WHERE locktype='advisory' AND objid=%s AND granted", (LOCK,)
    ).fetchall()


async def test_real_idle_heartbeat_and_loss(store, monkeypatch):
    monkeypatch.setattr(control, "PROBE_INTERVAL", 0.15)
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 0.03)
    monkeypatch.setattr(control, "retry_delay", lambda n: 0.4)
    c = Control(Store(URL))
    with psycopg.connect(URL, autocommit=True) as observer:
        async with c.lifecycle(idle()):
            pid = c.store.pid

            def activity():
                return observer.execute(
                    "SELECT state_change FROM pg_stat_activity WHERE pid=%s", (pid,)
                ).fetchone()[0]

            first = activity()
            transactions = c.store.pool.get_stats()["requests_num"]
            await fleet.until(lambda: activity() > first)
            # The observer can see the probe before the monitor starts its next
            # pool checkout. Require both events without assuming their order.
            await fleet.until(lambda: c.store.pool.get_stats()["requests_num"] > transactions)
            assert holders(observer) == [(pid,)]
            terminate(observer, pid)
            await fleet.until(lambda: not c.online)
            assert holders(observer) == []
            await fleet.until(lambda: c.online and c.store.pid != pid)
            assert holders(observer) == [(c.store.pid,)]
            # One unlock must release the lock, even after repeated probes.
            async with c.refresh_lock:
                await asyncio.to_thread(c.store.probe)
                assert c.store.leader.execute("SELECT pg_advisory_unlock(%s)", (LOCK,)).fetchone()[0]
                assert not holders(observer)
        assert not holders(observer)


async def test_stalled_probe_and_cancellation(store, monkeypatch):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 60)
    c = Control(Store(URL))
    hub = idle()
    async with c.lifecycle(hub):
        c.store.leader.io_timeout = 0.2
        c.store.last_probe = 0
        monkeypatch.setattr(
            db, "HOLDER", db.HOLDER.replace("SELECT a.pid", "SELECT pg_sleep(0.8), a.pid")
        )
        start = time.monotonic()
        op = asyncio.create_task(c.tick(hub))
        await asyncio.sleep(0.03)
        assert not op.done()
        await asyncio.wait_for(op, 2)
        assert time.monotonic() - start < 2 and not c.online and c.store.lost.is_set()
        assert c.store.leader.closed
    # The server can retain the session lock until it notices the closed socket.
    with psycopg.connect(URL, autocommit=True) as observer:
        await fleet.until(lambda: not holders(observer))


async def test_transient_pool_failure_and_redaction(store, monkeypatch, caplog):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 60)
    c = Control(Store(URL))
    hub = idle()
    async with c.lifecycle(hub):
        pid = c.store.pid
        with c.store.tx() as conn:
            stale = conn.info.backend_pid
        with psycopg.connect(URL, autocommit=True) as observer:
            terminate(observer, stale)
        await c.tick(hub)
        assert not c.online and not c.store.lost.is_set()
        await c.tick(hub)
        assert c.online and c.store.pid == pid
        raw = c.read

        def query_failure(watch):
            raise RuntimeError("sensitive-prompt-marker " + URL)

        for _ in range(3):
            monkeypatch.setattr(c, "read", query_failure)
            await c.tick(hub)
            assert not c.online
            monkeypatch.setattr(c, "read", raw)
            await c.tick(hub)
            assert c.online and c.store.pid == pid
        assert caplog.text.count("state=pool_or_query_unavailable") == 1
        assert "sensitive-prompt-marker" not in caplog.text and URL not in caplog.text


async def test_exclusive_competitor_and_backoff_shutdown(store, monkeypatch):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 60)
    c = Control(Store(URL))
    hub = idle()
    with psycopg.connect(URL, autocommit=True) as observer:
        async with c.lifecycle(hub):
            terminate(observer, c.store.pid)
            competitor = Store(URL)
            competitor.open()
            try:
                await c.tick(hub)
                assert not c.online
                c.retry_at = 0.01
                await asyncio.gather(*(c.tick(hub) for _ in range(8)))
                assert c.attempts == 2 and c.state == "lock_occupied"
                assert holders(observer) == [(competitor.pid,)]
                with pytest.raises(Fault):
                    with c.store.tx():
                        pytest.fail("lost authority")
                assert all(1 <= control.retry_delay(i) <= 30 for i in range(1, 100))
            finally:
                competitor.close()
            start = time.monotonic()
        assert time.monotonic() - start < 2 and not holders(observer)


async def test_unfinished_database_work_blocks_recovery(store, monkeypatch):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 60)
    token = owner(store)
    key = call(store, token, "key-create", label="synthetic")
    c = Control(Store(URL))
    hub = idle()
    async with c.lifecycle(hub):
        row = {"id": uuid4().hex, "model": fleet.MODEL}
        c.admit(digest(key["secret"]), row)
        c.store.leader.close()
        await c.tick(hub)
        c.retry_at = 0.01
        await c.tick(hub)
        assert c.failed and not c.online
        history = call(store, token, "history")
        assert len(history) == 1 and history[0]["ended"] is None and history[0]["charged"] == BUDGET


async def test_uncertain_settlement_latches(store, monkeypatch):
    token = owner(store)
    key = call(store, token, "key-create", label="synthetic")
    c = Control(Store(URL))
    hub = idle()
    async with c.lifecycle(hub):
        row = {
            "id": uuid4().hex,
            "model": fleet.MODEL,
            "key_id": key["id"].hex,
            "reserved": True,
            "outcome": "completed",
            "dispatched": True,
            "prompt_tokens": 2,
            "completion_tokens": 3,
        }
        c.admit(digest(key["secret"]), row)
        finish = c.finish

        def lost_ack(record):
            finish(record)
            raise Fault(503, "database_unavailable")

        monkeypatch.setattr(c, "finish", lost_ack)
        await c.settle(row)
        await c.tick(hub)
        assert c.failed and not c.online
        finish(dict(row, outcome="failed", prompt_tokens=20))
        assert call(store, token, "usage")["used"]["tokens"] == 5


@pytest.mark.parametrize("busy", [False, True])
async def test_managed_tls_loss(store, tmp_path, monkeypatch, busy):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 60)
    f = fleet.Fleet(tmp_path, [[fleet.MODEL]])
    t = owner(store)
    uid = call(store, t, "me")["id"]
    action(
        store, t, "adopt", {"id": UUID(f.identity(0)), "account": uid, "models": [fleet.MODEL]}, f.root
    )
    f.keys[0] = call(store, t, "key-create", label="owner")
    register(store, data("reader"))
    call(store, t, "review", id=call(store, t, "accounts")[1]["id"], status="active")
    user = login(store, data("reader"))["session"]
    f.keys[1] = call(store, user, "key-create", label="reader")
    original = fleet.Hub
    c = Control(Store(URL))

    def factory(*args, **kwargs):
        hub = original(*args, **kwargs)
        hub.control = c
        return hub

    monkeypatch.setattr(fleet, "Hub", factory)
    async with f.open():

        async def health():
            return (await f.client.get("/health")).json()

        assert (await health())["ready"]
        if busy:
            f.fakes[0].resume.clear()
            first = asyncio.create_task(f.post())
            await asyncio.wait_for(f.fakes[0].started.wait(), 4)
            queued = asyncio.create_task(f.post(1))
            await fleet.until(lambda: f.app.state.scheduler.waiting == 1)
        with psycopg.connect(URL, autocommit=True) as observer:
            terminate(observer, c.store.pid)
        await c.tick(f.hub)
        state = await health()
        assert state["alive"] and not state["database"] and not state["ready"]
        assert (await f.post()).status_code == 503
        if busy:
            responses = await asyncio.wait_for(asyncio.gather(first, queued), 6)
            assert all(r.status_code == 503 for r in responses)
            assert c.failed and f.marker(0).exists()
            await c.tick(f.hub)
            assert not c.online
            assert sum(path == "/api/chat" for path, _ in f.fakes[0].calls) == 1
            for token in (user, t):
                rows = call(store, token, "history")
                assert len(rows) == 1 and rows[0]["ended"] is None
                assert rows[0]["charged"] == BUDGET
        else:
            await f.stop(0)
            call(store, t, "control", field="paused", value=True)
            c.retry_at = 0.01
            await c.tick(f.hub)
            assert c.online and not c.serving and not (await health())["ready"]
            call(store, t, "control", field="paused", value=False)
            await c.tick(f.hub)
            assert c.serving and not (await health())["ready"]
            await f.start(0)
            assert (await health())["ready"]
            assert (await f.post()).status_code == 200
            assert call(store, t, "usage")["used"]["tokens"] == 5


async def test_loss_during_dispatch_rolls_back(store, monkeypatch):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 60)
    c = Control(Store(URL))
    hub = idle()
    async with c.lifecycle(hub):
        with psycopg.connect(URL, autocommit=True) as observer:
            with pytest.raises(Fault) as error:
                with c.store.tx(verify_end=True) as conn:
                    conn.execute("UPDATE controls SET paused=true")
                    terminate(observer, c.store.pid)
            assert error.value.code == "central_lease_lost"
            assert not c.online
            assert not observer.execute("SELECT paused FROM ownio.controls").fetchone()[0]
            with pytest.raises(Fault):
                c.dispatch("invalid", {}, None)


async def test_shutdown_during_real_backoff(store, monkeypatch):
    monkeypatch.setattr(control, "MONITOR_INTERVAL", 0.04)
    monkeypatch.setattr(control, "retry_delay", lambda attempt: 30)
    c = Control(Store(URL))
    with psycopg.connect(URL, autocommit=True) as observer:
        async with c.lifecycle(idle()):
            terminate(observer, c.store.pid)
            await fleet.until(lambda: c.attempts == 1)
            assert not c.online
            start = time.monotonic()
        assert time.monotonic() - start < 2
        assert not holders(observer)
