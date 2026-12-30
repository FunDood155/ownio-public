"""Opt-in. Only a disposable loopback ownio_test database may be used."""

import asyncio
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import psycopg
import pytest

from central.managed.control import Control
from central.managed.db import Store, migrate
from central.managed.service import BUDGET, action, digest, login, register
from gateway.keys import Fault
from tests.phase04 import test_fleet as fleet
from tests.phase04.test_fleet import MODEL, OTHER, Fleet, headers, until

URL = os.getenv("OWNIO_TEST_DATABASE")
PASSWORD = secrets.token_urlsafe(24)


def data(name):
    return {"username": name, "display_name": name, "password": PASSWORD, "confirmation": PASSWORD}


@pytest.fixture
def store():
    if not URL:
        pytest.skip("disposable PostgreSQL required")
    cfg = psycopg.conninfo.conninfo_to_dict(URL)
    if (
        cfg.get("host") != "127.0.0.1"
        or cfg.get("dbname") != "ownio_test"
        or set(cfg) - {"host", "dbname", "user", "password", "port"}
    ):
        pytest.fail("unsafe fixture configuration")
    with psycopg.connect(URL) as conn:
        assert conn.execute("SELECT current_database(),inet_server_addr()::text").fetchone() == (
            "ownio_test",
            "127.0.0.1/32",
        )
    migrate(URL)
    migrate(URL)
    s = Store(URL)
    s.pool.open()
    try:
        with s.tx() as db:
            db.execute("TRUNCATE accounts CASCADE")
            db.execute(
                "UPDATE controls SET registration=true, paused=false, maintenance=false, disabled='{}'"
            )
        yield s
    finally:
        s.close()


def call(s, t, op, **d):
    return action(s, t, op, d, None)


def owner(s):
    register(s, data("ab"), True)
    return login(s, data("ab"))["session"]


@pytest.mark.asyncio
async def test_fleet_managed(store, tmp_path, monkeypatch, caplog):
    f = Fleet(tmp_path, [[MODEL], [OTHER, MODEL]])
    original = fleet.Hub
    control = Control(Store(URL))

    def factory(*args, **kw):
        hub = original(*args, **kw)
        hub.control = control
        return hub

    monkeypatch.setattr(fleet, "Hub", factory)
    t = owner(store)
    async with f.open(connect_servers=False):

        async def api(op, token=t, expected=200, **d):
            r = await f.client.post(
                "/account/" + op, headers={"Authorization": "Bearer " + token}, json=d
            )
            assert r.status_code == expected, r.json().get("error") if r.status_code >= 400 else op
            return r.json()

        assert (await f.post()).status_code == 401
        with pytest.raises(fleet.InvalidStatus):
            await f.socket(0)
        uid = (await api("me"))["id"]
        await api("register", **data("Tester"))
        creds = {"username": "tester", "password": PASSWORD}
        await api("login", expected=401, **creds)
        dev = (await api("accounts"))[1]["id"]
        await api("review", id=dev, status="active")
        user = (await api("login", **creds))["session"]
        await api("history", user, 403, id=uid)
        await api("apply", user)
        await api("contribution", id=dev, approve=True)
        for i in range(2):
            await api("adopt", id=f.identity(i), account=[uid, dev][i], models=[[MODEL], [OTHER]][i])
            await f.start(i)
        assert len(await api("my-servers", user)) == 1
        await api("server", user, 403, id=f.identity(0), state="disabled")
        for i, token in enumerate((t, user, user)):
            f.keys[i] = await api("key-create", token, label="demo")
        assert await f.model_ids() == [MODEL, OTHER]
        assert (await f.client.get("/v1/status", headers=headers(f.keys[1]))).status_code == 403
        for fake in f.fakes:
            fake.resume.clear()
        jobs = [
            asyncio.create_task(f.post(i, m, stream=True, stream_options={"include_usage": True}))
            for i, m in enumerate((MODEL, OTHER))
        ]
        await asyncio.wait_for(asyncio.gather(*(fake.started.wait() for fake in f.fakes)), 3)
        assert (await f.post(2)).status_code == 429
        assert (await f.status())["active_count"] == 2
        await api("control", field="paused", value=True)
        assert not (await f.client.get("/health")).json()["ready"]
        for fake in f.fakes:
            fake.resume.set()
        for r in await asyncio.gather(*jobs):
            assert r.text.endswith("data: [DONE]\n\n") and '"total_tokens":5' in r.text
        await api("control", field="paused", value=False)
        assert (await api("usage", user))["used"]["tokens"] == 5
        f.fakes[0].resume.clear()
        f.fakes[0].started.clear()
        first = asyncio.create_task(f.post())
        await asyncio.wait_for(f.fakes[0].started.wait(), 3)
        queued = asyncio.create_task(f.post(2))
        await until(lambda: f.app.state.scheduler.waiting == 1)
        await api("key-revoke", user, id=f.keys[2]["id"])
        assert (await queued).status_code == 401
        f.fakes[0].resume.set()
        assert (await first).status_code == 200
        assert (await api("history", user))[0]["charged"] == 0
        await api("model", model=OTHER, enabled=False)
        assert await f.model_ids() == [MODEL]
        await api("server", id=f.identity(0), state="draining")
        assert await f.model_ids() == []
        await api("server", id=f.identity(0), state="revoked")
        await api("server", t, 403, id=f.identity(0), state="enabled")
        assert not list(f.root.glob("requests-*.jsonl"))
        evidence = (
            caplog.text
            + str(await api("audit"))
            + str(await api("history", user))
            + str(await api("keys", user))
        )
        with store.tx() as db:
            for table in ("accounts", "sessions", "credentials", "audit", "requests", "servers"):
                evidence += str(db.execute("SELECT * FROM " + table).fetchall())
        for sentinel in [
            PASSWORD,
            t,
            user,
            "private prompt",
            "private answer",
            f.tokens[0]["secret"],
            f.keys[1]["secret"],
        ]:
            assert sentinel not in evidence
        await api("contribution", id=dev, approve=False)
        await api("my-servers", user, 403)
        assert next(r for r in await api("fleet") if r["account"] == dev)["state"] == "disabled"
        control.store.leader.close()
        await control.refresh(f.hub)
        assert not (await f.client.get("/health")).json()["database"]
        await api("me", t, 503)


def race(fn, n):
    def wrapped(i):
        try:
            return fn(i)
        except Fault as e:
            return e.code

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(wrapped, range(n)))


def test_races_and_reconciliation(store):
    from central.managed.__main__ import cleanup

    results = race(lambda i: register(store, data("a" + str(i)), True), 2)
    assert results.count("conflict") == 1
    t = login(store, data("a" + str(1 - results.index("conflict"))))["session"]
    uid = call(store, t, "me")["id"]
    keys = race(lambda i: call(store, t, "key-create", label=str(i)), 8)
    assert keys.count("key_limit") == 3
    keys = [k for k in keys if isinstance(k, dict)]
    c = Control(store)
    rows = [{"id": uuid4().hex, "model": MODEL} for k in keys]
    runs = race(lambda i: c.admit(digest(keys[i]["secret"]), rows[i]), 5)
    assert runs.count("account_busy") == 4
    row = rows[runs.index(2)]
    assert call(store, t, "usage")["used"]["tokens"] == BUDGET
    c.finish(dict(row, dispatched=True, outcome="completed", prompt_tokens=2, completion_tokens=3))
    c.finish(dict(row, dispatched=True, outcome="failed"))
    assert call(store, t, "usage")["used"]["tokens"] == 5
    v = digest(keys[0]["secret"])

    def admit():
        c.admit(v, {"id": uuid4().hex, "model": MODEL})

    for field, limit in [("daily", 1), ("tokens", BUDGET), ("rpm", 1)]:
        call(store, t, "quota", id=uid, **{field: limit})
        with pytest.raises(Fault) as exc:
            admit()
        assert exc.value.code == "quota_" + field
    with store.tx() as db:
        db.execute("UPDATE requests SET admitted=now()-interval '61 seconds'")
    admit()
    s = Store(URL)
    s.open()
    try:
        other = Store(URL)
        with pytest.raises(Fault):
            other.open()
        assert call(store, t, "history")[0]["provenance"] == "released"
    finally:
        s.close()
    with store.tx() as db:
        db.execute(
            "UPDATE requests SET admitted=current_date-interval '31 days',ended=now()-interval '31 days'"
        )
        db.execute("UPDATE audit SET at=now()-interval '91 days'")
    assert call(store, t, "usage")["used"]["daily"] == 0
    admit()
    with store.tx() as db:
        db.execute("UPDATE requests SET outcome='running' WHERE ended IS NULL")
        counts = cleanup(db)
        assert counts[0] == 2 and counts[1] > 0
    s = Store(URL)
    s.open()
    s.close()
    assert call(store, t, "history")[0]["provenance"] == "conservative"
    assert call(store, t, "usage")["used"]["tokens"] == BUDGET


def test_authority(store):
    t = owner(store)
    owner_id = call(store, t, "me")["id"]
    for name in ("xy", "ADMIN", "foo bar"):
        with pytest.raises(Fault):
            register(store, data(name))
    with pytest.raises(Fault):
        register(store, dict(data("short"), password="abc", confirmation="abc"))
    for name in ("manager", "member", "denied"):
        register(store, data(name))
    with pytest.raises(Fault):
        register(store, data("MANAGER"))
    for account in call(store, t, "accounts")[1:]:
        call(
            store,
            t,
            "review",
            id=account["id"],
            status="rejected" if account["username"] == "denied" else "active",
        )
    with pytest.raises(Fault):
        login(store, data("denied"))
    manager = login(store, data("manager"))["session"]
    mid = call(store, manager, "me")["id"]
    call(store, t, "admin", id=mid, enabled=True, permissions=["accounts"])
    with pytest.raises(Fault):
        call(store, manager, "me")
    manager = login(store, data("manager"))["session"]
    for op, body in [
        ("global", {}),
        ("quota", {"id": mid, "rpm": 20}),
        ("review", {"id": owner_id, "status": "suspended"}),
        ("admin", {"id": mid, "enabled": True, "permissions": ["usage"]}),
    ]:
        with pytest.raises(Fault):
            call(store, manager, op, **body)
    assert len(call(store, manager, "accounts")) == 4
    u = login(store, data("member"))["session"]
    uid = call(store, u, "me")["id"]
    call(store, u, "key-create", label="short", days=1)
    with store.tx() as db:
        db.execute("UPDATE credentials SET expires=now()-interval '1 minute'")
        assert (
            db.execute("SELECT password_hash FROM accounts LIMIT 1")
            .fetchone()["password_hash"]
            .startswith("$argon2id$")
        )
    assert call(store, u, "usage")["used"]["keys"] == 0
    call(store, u, "key-create", label="other")
    call(store, manager, "review", id=uid, status="suspended")
    with pytest.raises(Fault):
        call(store, u, "me")
    call(store, manager, "review", id=uid, status="active")
    u = login(store, data("member"))["session"]
    assert call(store, u, "usage")["used"]["keys"] == 0
    new = secrets.token_urlsafe(24)
    call(store, t, "reset", id=uid, password=new, confirmation=new)
    with pytest.raises(Fault):
        login(store, data("member"))
    with pytest.raises(Fault):
        call(store, u, "me")
    call(store, t, "control", field="registration", value=False)
    with pytest.raises(Fault):
        register(store, data("closed"))
    call(store, t, "logout")
    with pytest.raises(Fault):
        call(store, t, "me")
    with store.tx() as db:
        db.execute("UPDATE sessions SET expires=now()")
        db.execute("SET LOCAL ROLE ownio_runtime")
        assert db.execute("SELECT count(*) n FROM accounts").fetchone()["n"] == 4
        assert not db.execute(
            "SELECT has_schema_privilege(current_user,'ownio','CREATE') allowed"
        ).fetchone()["allowed"]
        assert not db.execute(
            "SELECT has_table_privilege(current_user,'accounts','DELETE') allowed"
        ).fetchone()["allowed"]
    with pytest.raises(Fault):
        call(store, manager, "me")


@pytest.mark.asyncio
@pytest.mark.parametrize("age,expected", [(0, [2, 3, 1, 0]), (16, [1, 2, 3, 0]), (31, [0, 1, 2, 3])])
async def test_priority_fifo_aging(age, expected):
    from types import SimpleNamespace

    from central.scheduler import FleetScheduler

    occupied = [True]

    def check(*args, **kwargs):
        pass

    def reserve(session, record):
        assert not occupied[0]
        occupied[0] = True

    runtime = SimpleNamespace(
        closing=False,
        check_admission=check,
        candidates=lambda *a, **k: [],
        choose=lambda *a: None if occupied[0] else 1,
        reserve=reserve,
        release=lambda record: occupied.__setitem__(0, False),
    )
    sched = FleetScheduler(runtime, capacity=4)
    order = []

    async def worker(i, rank):
        async with sched.slot({"key_id": i, "model": MODEL, "priority": rank}, check):
            order.append(i)
            await asyncio.sleep(0)

    jobs = [asyncio.create_task(worker(i, r)) for i, r in enumerate([0, 1, 2, 2])]
    await asyncio.sleep(0)
    assert not order
    for i in (0, 1):
        sched.pending[i].start -= age
    occupied[0] = False
    sched.pump()
    await asyncio.gather(*jobs)
    assert order == expected


@pytest.mark.asyncio
async def test_controls_and_abuse(store, tmp_path, monkeypatch):
    t = owner(store)
    f = Fleet(tmp_path, [[MODEL]])
    orig = fleet.Hub

    def factory(*a, **kw):
        hub = orig(*a, **kw)
        hub.control = Control(Store(URL))
        return hub

    monkeypatch.setattr(fleet, "Hub", factory)
    async with f.open(connect_servers=False):

        async def op(path, body, **extra):
            return await f.client.post(
                "/account/" + path, json=body, headers={"Authorization": "Bearer " + t, **extra}
            )

        assert (await op("register", dict(data("fake"), role="owner"))).status_code == 400
        assert (await op("me", {}, origin="https://example.invalid")).status_code == 403
        assert (await op("me", {}, Authorization="Bearer " + f.tokens[0]["secret"])).status_code == 401
        for i in range(10):
            assert (await op("register", data("xy"))).status_code == 400
        assert (await op("register", data("valid"))).status_code == 429
        for i in range(30):
            assert (await op("login", {"username": "ab", "password": "wrong"})).status_code == 401
        assert (await op("login", {"username": "ab", "password": PASSWORD})).status_code == 429
        assert (await op("control", {"field": "maintenance", "value": True})).is_success
    async with f.open(connect_servers=False):
        assert f.hub.control.flags["maintenance"]
        assert (await op("control", {"field": "maintenance", "value": False})).is_success
        assert not f.hub.control.flags["maintenance"]


@pytest.mark.asyncio
async def test_timeout_and_cancel(store, tmp_path, monkeypatch):
    f = Fleet(tmp_path, [[MODEL]])
    t = owner(store)
    call(store, t, "me")
    action(
        store,
        t,
        "adopt",
        {"id": UUID(f.identity(0)), "account": call(store, t, "me")["id"], "models": [MODEL]},
        f.root,
    )
    f.keys[0] = call(store, t, "key-create", label="owner")
    register(store, data("client"))
    call(store, t, "review", id=call(store, t, "accounts")[1]["id"], status="active")
    user = login(store, data("client"))["session"]
    f.keys[1] = call(store, user, "key-create", label="client")
    orig = fleet.Hub

    def factory(*a, **kw):
        hub = orig(*a, **kw)
        hub.control = Control(Store(URL))
        return hub

    monkeypatch.setattr(fleet, "Hub", factory)
    async with f.open(wait=0.15):
        f.fakes[0].resume.clear()
        job = asyncio.create_task(f.post(0))
        await asyncio.wait_for(f.fakes[0].started.wait(), 3)
        assert (await f.post(1)).status_code == 504
        assert call(store, user, "history")[0]["provenance"] == "released"
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert f.marker(0).exists()
        assert call(store, t, "history")[0]["provenance"] == "conservative"
        assert call(store, t, "history")[0]["outcome"] == "cancelled"
        assert (await f.post(1)).status_code == 503


def test_runtime_role_and_invalid_measurement(store):
    from psycopg.conninfo import make_conninfo

    restricted = Store(make_conninfo(URL, options="-c role=ownio_runtime"))
    restricted.open()
    try:
        t = owner(restricted)
        key = call(restricted, t, "key-create", label="minimal")
        row = {"id": uuid4().hex, "model": MODEL}
        c = Control(restricted)
        c.admit(digest(key["secret"]), row)
        c.finish(dict(row, dispatched=True, outcome="failed", prompt_tokens=2**48, completion_tokens=10))
        record = call(restricted, t, "history")[0]
        assert record["charged"] == BUDGET and record["prompt_tokens"] is None
        with pytest.raises(Fault):
            with restricted.tx() as db:
                db.execute("DELETE FROM accounts WHERE false")
    finally:
        restricted.close()


def test_probe_redaction(monkeypatch):
    import httpx

    from central.managed import probe

    marker = secrets.token_urlsafe(32)

    def handler(request):
        if request.url.path.endswith("login"):
            return httpx.Response(200, json={"session": marker})
        if request.url.path.endswith("key-create"):
            return httpx.Response(200, json={"secret": marker})
        assert request.headers["authorization"] == "Bearer " + marker
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"sample"}}]}\n\ndata: {"usage":{"total_tokens":5}}\n\ndata: [DONE]\n\n',
        )

    monkeypatch.setattr(probe.getpass, "getpass", lambda: marker)
    monkeypatch.setattr(probe, "_session", None)
    monkeypatch.setattr(probe, "_keys", {})
    with httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(probe, "_client", client)
        assert probe.account("login", username="user") == {}
        assert probe.account("key-create", label="test") == {}
        assert probe.probe() == {"content": True, "done": True, "usage": {"total_tokens": 5}}


def test_operator_recovery(store, tmp_path, monkeypatch):
    from central.managed import __main__ as cli

    monkeypatch.setattr(cli, "ROOT", tmp_path / "state")
    monkeypatch.setenv("OWNIO_DATABASE_URL", URL)
    monkeypatch.setattr("builtins.input", lambda _: "ab")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: PASSWORD)
    cli.manage("check")
    cli.manage("bootstrap")
    assert (cli.ROOT / "managed").exists()
    t = login(store, data("ab"))["session"]
    call(store, t, "key-create", label="owner")
    new = secrets.token_urlsafe(24)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: new)
    cli.manage("recover-owner")
    with pytest.raises(Fault):
        call(store, t, "me")
    t = login(store, dict(data("ab"), password=new))["session"]
    assert call(store, t, "usage")["used"]["keys"] == 0
    monkeypatch.setenv("OWNIO_DATABASE_URL", "host=example.invalid dbname=demo sslmode=require")
    with pytest.raises(ValueError):
        cli.manage("check")


def policy_data(name, size):
    # Guaranteed diversity, with a fresh synthetic suffix for each test.
    value = "aB3#xZ" + secrets.token_urlsafe(size)[: size - 6]
    return dict(data(name), password=value, confirmation=value)


@pytest.mark.parametrize("owner_flow", [False, True])
def test_policy_boundaries(owner_flow):
    from central.managed.service import password

    limit = policy_data("sample", 128)["password"]
    assert password(limit, limit, owner=owner_flow).startswith("$argon2id$")
    for bad in (limit + "x", " " + limit[:15], limit[:15] + " ", "abcde" * 3, "PASSWORD123456"):
        with pytest.raises(Fault):
            password(bad, bad, owner=owner_flow)
    with pytest.raises(Fault):
        password(limit, limit.swapcase(), owner=owner_flow)


@pytest.mark.parametrize("size", [13, 14])
def test_policy_local_cli(store, tmp_path, monkeypatch, capsys, size):
    import sys

    from central.managed import __main__ as cli

    monkeypatch.setattr(cli, "ROOT", tmp_path / "state")
    monkeypatch.setenv("OWNIO_DATABASE_URL", URL)

    def run(command, fields, error=None):
        monkeypatch.setattr(sys, "argv", ["central.managed", command])
        monkeypatch.setattr("builtins.input", lambda _: fields["username"])
        answers = iter([fields["password"], fields["confirmation"]])
        monkeypatch.setattr(cli.getpass, "getpass", lambda _: next(answers))
        if error:
            with pytest.raises(SystemExit) as exc:
                cli.legacy_main()
            assert exc.value.code and error in str(exc.value)
            print(exc.value, file=sys.stderr)
        else:
            cli.legacy_main()
        out, err = capsys.readouterr()
        if not error:
            assert out == "Operation complete.\n" and not err
        for private in (*fields.values(), URL, "$argon2", "Traceback"):
            assert private not in out + err

    original = policy_data(" Qz ", size)
    run("bootstrap", policy_data(" Qz ", 12), "13 to 128")
    run("bootstrap", dict(original, confirmation=PASSWORD), "do not match")
    run("bootstrap", dict(original, password="a" * 14, confirmation="a" * 14), "six distinct")
    run("bootstrap", policy_data("invalid name", 14), "non-reserved username")
    with store.tx() as db:
        assert not db.execute("SELECT id FROM accounts").fetchone()
    run("bootstrap", original)
    run("bootstrap", policy_data("another", size), "Operation failed")
    token = login(store, dict(original, username="qZ"))["session"]
    assert len(call(store, token, "accounts")) == 1
    run("recover-owner", policy_data(" Qz ", 12), "13 to 128")
    assert login(store, original)["session"]
    updated = policy_data(" Qz ", 13)
    run("recover-owner", updated)
    with pytest.raises(Fault):
        call(store, token, "me")
    with pytest.raises(Fault):
        login(store, original)
    assert login(store, updated)["session"]
    monkeypatch.setenv("OWNIO_DATABASE_URL", "invalid=" + PASSWORD)
    run("bootstrap", dict(original, confirmation=PASSWORD), "Operation failed")


def test_policy_ordinary_accounts(store):
    t = owner(store)
    for fields in (policy_data(" xy ", 14), dict(policy_data("abc", 13), role="owner", owner=True)):
        with pytest.raises(Fault):
            register(store, fields)
    ordinary = policy_data(" AbC ", 14)
    register(store, ordinary)
    uid = call(store, t, "accounts")[1]["id"]
    call(store, t, "review", id=uid, status="active")
    assert login(store, dict(ordinary, username="ABC"))["session"]

    def reset(token, size):
        values = policy_data("abc", size)
        call(
            store,
            token,
            "reset",
            id=uid,
            password=values["password"],
            confirmation=values["confirmation"],
        )
        return values

    with pytest.raises(Fault):
        reset(t, 13)
    assert login(store, ordinary)["session"]
    register(store, data("manager"))
    mid = call(store, t, "accounts")[2]["id"]
    call(store, t, "review", id=mid, status="active")
    call(store, t, "admin", id=mid, enabled=True, permissions=["reset"])
    admin = login(store, data("manager"))["session"]
    with pytest.raises(Fault):
        reset(admin, 13)
    updated = reset(admin, 14)
    assert login(store, updated)["session"]

    # An anomalous active row cannot use the owner-only short username.
    with store.tx() as db:
        db.execute("UPDATE accounts SET username='xy' WHERE id=%s", (uid,))
        db.execute("DELETE FROM sessions WHERE account=%s", (uid,))
    with pytest.raises(Fault) as exc:
        login(store, dict(updated, username=" Xy ", role="owner"))
    assert (exc.value.status, exc.value.code) == (401, "invalid_credentials")
    with store.tx() as db:
        assert not db.execute("SELECT 1 FROM sessions WHERE account=%s", (uid,)).fetchone()
