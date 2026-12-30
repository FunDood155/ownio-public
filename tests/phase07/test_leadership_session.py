"""Deterministic session-pooler model: closing a client retains its backend/lock."""
from types import SimpleNamespace

import pytest

from central.managed.db import BoundedConnection, LOCK, Store
from central.managed.identity import IdentityStore
from gateway.keys import Fault


class Backend:
    def __init__(self, pid, *, label="Supavisor"):
        self.identity = (pid, label, 42, "fixture")
        self.depth = 0
        self.ignore_label = False
        self.change_pid = False
        self.bad_holder = False
        self.fail_unlock = False
        self.unlocks = 0
        self.attempts = 0
        self.commands = []


class Session:
    def __init__(self, backend, cluster):
        self.backend, self.cluster = backend, cluster
        self.closed = False

    def execute(self, sql, args=()):
        b = self.backend
        assert not self.closed
        b.commands.append(sql)
        if sql.startswith("SET statement_timeout"):
            row = None
        elif "set_config('application_name'" in sql:
            if not b.ignore_label:
                pid, _, oid, name = b.identity
                b.identity = (pid + int(b.change_pid), args[0], oid, name)
            row = (b.identity[1],)
        elif "pg_advisory_unlock(" in sql:
            # Conditional unlock must match this session's exact holder.
            if "CASE" in sql and (not b.depth or tuple(args[1:5]) != b.identity):
                row = (None,)
            else:
                b.unlocks += 1
                if b.fail_unlock:
                    raise RuntimeError("synthetic unlock failure")
                b.depth -= 1
                row = (True,)
        elif "pg_try_advisory_lock(" in sql:
            if "CASE" in sql and (tuple(args[:4]) != b.identity or b.depth):
                row = (None,)
            else:
                b.attempts += 1
                if any(x.depth for x in self.cluster if x is not b):
                    row = (False,)
                else:
                    b.depth += 1
                    row = (True,)
        elif "pg_catalog.pg_locks" in sql:
            row = b.identity if b.depth else None
            if row and b.bad_holder:
                row = (row[0], "unexpected", *row[2:])
        elif "pg_catalog.pg_stat_activity" in sql:
            row = b.identity
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)

    def close(self):
        self.closed = True  # Deliberately does not release backend session locks.


@pytest.fixture
def model(monkeypatch):
    cluster = [Backend(100), Backend(200), Backend(300)]
    choices = iter(cluster)
    def connect(url, **kwargs):
        assert kwargs["autocommit"] and kwargs["connect_timeout"] == 4
        return Session(next(choices), cluster)
    monkeypatch.setattr(BoundedConnection, "connect", connect)
    return cluster


def new_store():
    return Store("host=127.0.0.1 dbname=fixture")


def test_pooler_startup_label_and_retained_backend(model):
    first, second, third = model
    a, b, c = new_store(), new_store(), new_store()
    try:
        a._claim()
        assert a.identity == first.identity
        assert a.identity[1].startswith("ownio-leader-")
        assert first.depth == 1
        assert next(i for i,s in enumerate(first.commands) if "set_config" in s) < next(i for i,s in enumerate(first.commands) if "pg_try_advisory_lock" in s)
        for _ in range(3):
            a.probe()
        assert first.attempts == 1
        with pytest.raises(Fault) as exc:
            b._claim()
        assert exc.value.code == "central_already_running"
        b.close()
        assert second.unlocks == 0 and first.depth == 1
        a.close()
        assert first.depth == 0 and first.unlocks == 1 and a.lost.is_set()
        c._claim()
        assert c.identity[1] != a.identity[1] and third.depth == 1
    finally:
        a.close(); b.close(); c.close()
    assert first.unlocks == third.unlocks == 1


@pytest.mark.parametrize("field", ["ignore_label", "change_pid"])
def test_unstable_session_refused_before_lock(model, field):
    setattr(model[0], field, True)
    s = new_store()
    with pytest.raises(Fault) as exc:
        s._claim()
    assert exc.value.code == "identity_changed"
    assert model[0].attempts == model[0].unlocks == 0
    s.close()


def test_retained_lock_never_recursively_acquired(model):
    first = model[0]
    first.depth = 1
    s = new_store()
    with pytest.raises(Fault):
        s._claim()
    s.close()
    assert first.identity[1] == "Supavisor"
    assert first.depth == 1 and first.attempts == first.unlocks == 0


def test_failed_candidate_releases_owned_lock(model, monkeypatch):
    base = "host=127.0.0.1 dbname=fixture user="
    s = IdentityStore(*(base + name for name in ("runtime", "auth", "worker")))
    def fail():
        raise Fault(503, "unfinished_work")
    monkeypatch.setattr(s, "verify_candidate", fail)
    with pytest.raises(Fault) as exc:
        s.open()
    assert exc.value.code == "unfinished_work"
    assert s.lost.is_set() and model[0].depth == 0 and model[0].unlocks == 1
    s.close()
    assert model[0].unlocks == 1


@pytest.mark.parametrize("changed", ["label", "pid", "database", "dbname", "absent", "closed"])
def test_loss_never_unlocks_unverified_session(model, changed, caplog):
    s = new_store(); s._claim(); b = model[0]
    pid, label, oid, name = b.identity
    if changed == "label": b.identity = (pid, "wrong", oid, name)
    if changed == "pid": b.identity = (pid+1, label, oid, name)
    if changed == "database": b.identity = (pid, label, oid+1, name)
    if changed == "dbname": b.identity = (pid, label, oid, "other")
    if changed == "absent": b.depth = 0
    if changed == "closed": s.leader.close()
    with pytest.raises(Fault) as exc:
        s.probe()
    assert exc.value.code == "central_lease_lost" and s.lost.is_set()
    s.close()
    assert b.unlocks == 0
    assert "release unconfirmed" in caplog.text


def test_unlock_failure_fenced_without_retry(model, caplog):
    s = new_store(); s._claim(); b = model[0]; b.fail_unlock = True
    s.close(); s.close()
    assert s.lost.is_set() and b.depth == 1 and b.unlocks == 1
    assert "release unconfirmed" in caplog.text


def test_failed_post_acquire_verification_releases(model, monkeypatch):
    s = new_store(); b = model[0]
    original = s._holder
    def fail_after_acquire():
        original()
        return None
    monkeypatch.setattr(s, "_holder", fail_after_acquire)
    with pytest.raises(Fault) as exc:
        s._claim()
    assert exc.value.code == "identity_changed"
    assert s.lost.is_set() and b.depth == 0 and b.unlocks == 1
    s.close()
    assert b.unlocks == 1


def test_disposable_v7_restricted_session_pooler(monkeypatch):
    """Opt-in: fresh loopback cluster, real V7 logins, simulated client close."""
    import os
    from pathlib import Path
    import psycopg
    from central.managed.db import HOLDER
    from central.managed.identity import verify_v3
    from central.managed.registry import PolicyStore

    port = os.getenv("OWNIO_LEADERSHIP_TEST_PORT")
    directory = os.getenv("OWNIO_LEADERSHIP_TEST_DATA")
    if not port or not directory:
        pytest.skip("fresh disposable leadership cluster required")
    assert port.isdecimal() and Path(directory).parent.name.startswith("ownio-leadership.")
    base = f"host=127.0.0.1 port={port} dbname=ownio_leadership_test"
    roles = ("runtime", "auth", "worker", "registry", "cleanup")
    urls = [base + " user=leader_test_" + name for name in roles]
    with psycopg.connect(base, user="agent", autocommit=True) as admin:
        assert admin.execute("SHOW data_directory").fetchone() == (directory,)
        assert admin.execute("SELECT current_database(), inet_server_addr()::text, to_regnamespace('ownio') IS NULL").fetchone() == ("ownio_leadership_test", "127.0.0.1/32", True)
        migrations = Path(__file__).resolve().parents[2] / "central/managed/migrations"
        for path in sorted(migrations.glob("00[1-7]*.sql")):
            with admin.transaction():
                admin.execute(path.read_text())
        verify_v3(admin)
        for name in roles:
            capability = "ownio_runtime" if name == "runtime" else "ownio_v3_" + name
            admin.execute(f"CREATE ROLE leader_test_{name} LOGIN INHERIT")
            admin.execute(f"GRANT {capability} TO leader_test_{name}")

    original = BoundedConnection.connect
    backends = []
    class RetainedClient:
        def __init__(self, backend):
            self.backend = backend
            self.client_closed = False
        @property
        def closed(self):
            return self.client_closed or self.backend.closed
        @property
        def io_timeout(self):
            return self.backend.io_timeout
        @io_timeout.setter
        def io_timeout(self, value):
            self.backend.io_timeout = value
        def execute(self, *args):
            assert not self.closed
            return self.backend.execute(*args)
        def close(self):
            self.client_closed = True  # Keep real PostgreSQL backend alive.
    def connect(url, **kwargs):
        if kwargs.get("autocommit") and "application_name" in kwargs:
            kwargs["application_name"] = "Supavisor"
            backend = original(url, **kwargs)
            backends.append(backend)
            return RetainedClient(backend)
        return original(url, **kwargs)
    monkeypatch.setattr(BoundedConnection, "connect", connect)

    def holders():
        with psycopg.connect(urls[0], autocommit=True) as observer:
            return observer.execute(HOLDER, (LOCK,)).fetchall()
    a, b, c, rejected = (PolicyStore(*urls) for _ in range(4))
    try:
        a.open(); old = a.identity
        assert holders() == [old]
        for url in urls:
            with psycopg.connect(url, autocommit=True) as observer:
                assert observer.execute(HOLDER, (LOCK,)).fetchall() == [old]
        # Session lock must survive a real transaction and arbitrary probes.
        with backends[0].transaction():
            a.probe()
        assert holders() == [old]
        with pytest.raises(Fault) as exc:
            b.open()
        assert exc.value.code == "central_already_running" and holders() == [old]
        a.lost.set(); a.recover_idle()
        assert a.identity != old and not a.lost.is_set() and holders() == [a.identity]
        assert not backends[0].closed  # Prior backend retained, but lock released.
        # Stale candidate cannot authorize a transaction on a valid new leader.
        with psycopg.connect(urls[0]) as observer, pytest.raises(Fault) as exc:
            a._guard(observer, old)
        assert exc.value.code == "central_lease_lost"
        a.close(); assert holders() == []
        assert not backends[0].closed
        c.open(); assert holders() == [c.identity]
        c.close(); assert holders() == []
        # A failure after the actual five-role check must release even while
        # the underlying backend remains connected.
        verify = rejected.verify_candidate
        def reject_after_verification():
            verify()
            raise Fault(503, "unfinished_work")
        monkeypatch.setattr(rejected, "verify_candidate", reject_after_verification)
        with pytest.raises(Fault) as exc:
            rejected.open()
        assert exc.value.code == "unfinished_work" and rejected.lost.is_set()
        assert holders() == [] and not backends[-1].closed
    finally:
        for store in (a, b, c, rejected):
            store.close()
        for backend in backends:
            backend.close()
