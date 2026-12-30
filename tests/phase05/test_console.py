"""Opt-in, same gated disposable database and synthetic TLS fleet as Phase 05."""

import asyncio
import csv
import io
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql

from central.managed import reports
from central.managed.__main__ import cleanup, manage
from central.managed.control import Control
from central.managed.db import Store, migrate
from central.managed.service import BUDGET, action, digest, login, register
from gateway.keys import Fault
from tests.gateway.test_api import BODY
from tests.phase04 import test_fleet as fleet
from tests.phase04.test_fleet import MODEL, OTHER, Fleet, until
from tests.phase05.test_managed import PASSWORD, URL, call, data, owner
from tests.phase05.test_managed import store as store  # noqa: PLC0414

BASE = "http://127.0.0.1:8000"
CSRF = {"Origin": BASE, "X-Ownio-CSRF": "1"}


def test_upgrade(store, monkeypatch):
    # The store fixture first verifies the opt-in host/database and creates the cluster role.
    name = "ownio_test_" + uuid4().hex
    url = psycopg.conninfo.make_conninfo(URL, dbname=name)
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            v1 = Path("central/managed/migrations/001_core.sql").read_text()
            with psycopg.connect(url) as db:
                db.execute(v1.replace("CREATE ROLE ownio_runtime NOLOGIN;", ""))
                uid, kid, sid, rid = [uuid4() for _ in range(4)]
                db.execute(
                    "INSERT INTO accounts(id,username,display_name,password_hash,status,role) VALUES(%s,'ab','A','fixture','active','owner')",
                    (uid,),
                )
                db.execute(
                    "INSERT INTO credentials(id,account,label,verifier) VALUES(%s,%s,'old',%s)",
                    (kid, uid, digest("fixture")),
                )
                db.execute(
                    "INSERT INTO servers(id,account,binding,models,state) VALUES(%s,%s,%s,%s,'enabled')",
                    (sid, uid, digest("server"), [MODEL]),
                )
                db.execute("INSERT INTO limits(account,rpm) VALUES(%s,9)", (uid,))
                db.execute(
                    """INSERT INTO requests(id,account,key_id,server_id,model,ended,outcome,charged,provenance)
                         VALUES(%s,%s,%s,%s,%s,now(),'completed',6,'measured')""",
                    (rid, uid, kid, sid, MODEL),
                )
                db.execute("ALTER TABLE requests ADD COLUMN source text")
            with pytest.raises(Fault) as err:
                Store(url).open()
            assert err.value.code == "wrong_schema"
            with pytest.raises(psycopg.errors.DuplicateColumn):
                migrate(url)
            with psycopg.connect(url) as db:
                assert db.execute("SELECT max(version) FROM ownio.migrations").fetchone() == (1,)
                db.execute("ALTER TABLE ownio.requests DROP COLUMN source")
            monkeypatch.setenv("OWNIO_MIGRATION_URL", url)
            monkeypatch.setenv("OWNIO_DATABASE_URL", url)
            manage("migrate")
            manage("migrate")
            manage("check")
            with psycopg.connect(url) as db:
                db.execute("SET LOCAL search_path=ownio,pg_catalog")
                assert db.execute("""SELECT r.id,r.source,r.finish_reason,r.charged,r.server_id,k.id,k.last_inference_at,
                k.verifier,a.id,a.role,l.rpm FROM requests r JOIN credentials k ON k.id=r.key_id
                JOIN accounts a ON a.id=r.account JOIN limits l ON a.id=l.account""").fetchone() == (
                    rid,
                    "api",
                    None,
                    6,
                    sid,
                    kid,
                    None,
                    digest("fixture"),
                    uid,
                    "owner",
                    9,
                )
                other = db.execute(
                    "INSERT INTO accounts(username,display_name,password_hash) VALUES('other','O','fixture') RETURNING id"
                ).fetchone()[0]
                for change, args in [
                    ("source='playground'", ()),
                    ("key_id=NULL", ()),
                    ("source='other'", ()),
                    ("account=%s", (other,)),
                ]:
                    with pytest.raises(psycopg.IntegrityError), db.transaction():
                        db.execute("UPDATE requests SET " + change, args)
                db.execute("INSERT INTO migrations(version) VALUES(3)")
            with pytest.raises(Fault):
                migrate(url)
            with pytest.raises(Fault):
                manage("check")
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@asynccontextmanager
async def console(store, tmp_path, monkeypatch):
    f = Fleet(tmp_path, [[MODEL, OTHER]])
    t = owner(store)
    uid = call(store, t, "me")["id"]
    action(
        store, t, "adopt", {"id": UUID(f.identity(0)), "account": uid, "models": [MODEL, OTHER]}, f.root
    )
    register(store, data("tester"))
    dev = call(store, t, "accounts")[1]["id"]
    call(store, t, "review", id=dev, status="active")
    user = login(store, data("tester"))["session"]
    orig = fleet.Hub

    def managed(*a, **kw):
        hub = orig(*a, **kw)
        hub.control = Control(Store(URL))
        return hub

    monkeypatch.setattr(fleet, "Hub", managed)
    async with f.open():

        async def browser(op, body=None, headers=CSRF, base=BASE):
            return await f.client.post(
                base + "/account/browser/" + op, headers=headers, json=body or {}
            )

        yield f, t, user, browser


def creds(name="tester"):
    return {"username": name, "password": PASSWORD}


@pytest.mark.asyncio
async def test_browser(store, tmp_path, monkeypatch):
    async with console(store, tmp_path, monkeypatch) as (f, t, u, b):
        for bad in (
            {},
            {"Origin": BASE},
            {**CSRF, "Origin": "https://example.invalid"},
            {**CSRF, "Sec-Fetch-Site": "cross-site"},
        ):
            assert (await b("login", creds(), bad)).status_code == 403
        assert (await b("login", creds(), CSRF, "http://localhost:8000")).status_code == 403
        r = await b("login", creds())
        assert r.json() == {"expires_in": 43200}
        assert all(
            x in r.headers["set-cookie"].lower()
            for x in ("httponly", "samesite=strict", "path=/account/browser", "max-age=43200")
        )
        assert "secure" not in r.headers["set-cookie"].lower()
        assert (await b("me")).json()["username"] == "tester"
        assert (await b("me", headers={**CSRF, "Authorization": "Bearer " + u})).status_code == 403
        assert (await b("accounts")).status_code == 403
        assert (await b("logout", headers={})).status_code == 403
        assert (await b("profile", {"username": "renamed"})).status_code == 400
        assert (await b("profile", {"display_name": "  "})).status_code == 400
        assert (await b("profile", {"display_name": "Updated"})).is_success
        assert (await b("me")).json()["display_name"] == "Updated"
        foreign = call(store, t, "key-create", label="foreign")
        assert (
            await b("key-rename", {"id": str(foreign["id"]), "label": "attempt"})
        ).status_code == 404
        key = (await b("key-create", {"label": "test", "days": 1})).json()
        assert "secret" in key
        assert (await b("key-rename", {"id": key["id"], "label": "updated"})).is_success
        keys = await b("keys")
        assert keys.json()[0]["label"] == "updated" and key["secret"] not in keys.text
        new = secrets.token_urlsafe(20)
        change = {"password": new, "confirmation": new, "current": "incorrect"}
        assert (await b("password", change)).status_code == 403
        assert (await b("password", {**change, "current": PASSWORD})).is_success
        with pytest.raises(Fault):
            call(store, u, "me")
        assert (await b("me")).status_code == 200
        f.keys[0] = key
        assert await f.model_ids()
        assert (await b("keys")).json()[0]["last_inference_at"] is None
        assert (await b("key-revoke", {"id": key["id"]})).is_success
        assert (await f.post()).status_code == 401
        assert (await b("logout")).is_success
        r = await b("me")
        assert r.status_code == 401 and r.headers["cache-control"] == "no-store"
        secure = BASE.replace("http:", "https:")
        r = await b("login", creds("ab"), {**CSRF, "Origin": secure}, secure)
        assert "secure" in r.headers["set-cookie"].lower()
        assert (await b("me")).status_code == 401
        with store.tx() as db:
            db.execute("UPDATE sessions SET expires=now()")
        assert (await b("me", headers={**CSRF, "Origin": secure}, base=secure)).status_code == 401


@pytest.mark.asyncio
async def test_catalog_and_play(store, tmp_path, monkeypatch):
    async with console(store, tmp_path, monkeypatch) as (f, t, u, b):
        assert (await b("login", creds())).is_success
        assert (await b("keys")).json() == []
        assert (await f.client.get("/v1/models")).status_code == 401
        assert (await f.client.get("/docs")).is_success
        public = await f.client.get("/public/catalog")
        assert public.json()["state"] == "available"
        assert f.identity(0) not in public.text and "resources" not in public.text
        assert (await b("catalog")).json()["models"][0]["think"] == [False, True]
        assert (await b("playground", {**BODY, "source": "api"})).status_code == 400
        result = await b("playground", BODY)
        assert result.json()["usage"]["total_tokens"] == 5
        rid = result.headers["x-request-id"]
        detail = (await b("request", {"id": rid})).json()
        assert detail["source"] == "playground" and detail["finish_reason"] == "stop"
        assert detail["total_tokens"] == detail["charged"] == 5 and detail["key_id"] is None
        assert "server_id" not in detail and "private" not in str(detail)
        with pytest.raises(Fault):
            call(store, t, "request", id=UUID(rid))
        r = await b(
            "playground",
            {**BODY, "model": OTHER, "stream": True, "stream_options": {"include_usage": True}},
        )
        assert r.text.endswith("data: [DONE]\n\n") and '"total_tokens":5' in r.text
        assert (await b("keys")).json() == []
        f.keys[0] = call(store, u, "key-create", label="test")
        assert (await f.post()).is_success
        assert (await b("playground", BODY)).status_code == 429
        usage = (await b("usage")).json()
        assert usage["rpm_retry_utc"] and not usage["quota_eligible"] and usage["used"]["tokens"] == 15
        assert usage["reservation"] == BUDGET and usage["outstanding"] is None
        assert len((await b("analytics")).json()["sources"]) == 2
        assert (await b("export")).headers["content-type"].startswith("text/csv")
        assert (await b("keys")).json()[0]["last_inference_at"]
        f.hub.control.fresh_after = float("inf")
        assert (await b("catalog")).json()["state"] == "stale"
        f.hub.control.fresh_after = 0
        await f.stop(0)
        assert (await b("catalog")).json()["state"] == "offline"
        call(store, t, "model", model=MODEL, enabled=False)
        await f.hub.control.refresh(f.hub)
        assert MODEL not in (await b("catalog")).text
        assert (await b("playground", BODY)).status_code == 503
        with store.tx() as db:
            db.execute(
                "UPDATE requests SET ended=now()-interval '31 days',admitted=now()-interval '31 days'"
            )
            cleanup(db)
        assert (await b("keys")).json()[0]["last_inference_at"]
        assert not (await b("requests")).json()["items"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["logout", "expire", "suspend", "cancel"])
async def test_mixed_queue(store, tmp_path, monkeypatch, reason):
    async with console(store, tmp_path, monkeypatch) as (f, t, u, b):
        await b("login", creds())
        f.keys[0] = call(store, t, "key-create", label="owner")
        f.keys[1] = call(store, u, "key-create", label="tester")
        f.fakes[0].resume.clear()
        job = asyncio.create_task(f.post(0))
        await asyncio.wait_for(f.fakes[0].started.wait(), 3)
        pending = asyncio.create_task(b("playground", BODY))
        await until(lambda: f.app.state.scheduler.waiting == 1)
        assert (await b("catalog")).json()["state"] == "busy"
        assert (await f.post(1)).status_code == 429
        assert (await b("usage")).json()["outstanding"]["outcome"] == "queued"
        assert (await b("keys")).json()[0]["last_inference_at"] is None
        uid = call(store, u, "me")["id"]
        if reason == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            if reason == "logout":
                assert (await b("logout")).is_success
            elif reason == "expire":
                with store.tx() as db:
                    db.execute("UPDATE sessions SET expires=now() WHERE account=%s", (uid,))
            else:
                call(store, t, "review", id=uid, status="suspended")
            await f.hub.control.refresh(f.hub)
            assert (await pending).status_code == 401
        f.fakes[0].resume.set()
        assert (await job).is_success
        rows = call(store, t, "history", id=uid)
        assert len(rows) == 1 and rows[0]["charged"] == 0 and rows[0]["provenance"] == "released"
        assert not f.hub.control.watching


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["logout", "cancel", "interrupted"])
async def test_play_loss(store, tmp_path, monkeypatch, reason):
    async with console(store, tmp_path, monkeypatch) as (f, _t, u, b):
        await b("login", creds())
        fake = f.fakes[0]
        if reason == "interrupted":
            fake.ending = None
            fake.fail = "invalid"
            r = await b("playground", {**BODY, "stream": True})
            assert "data: [DONE]" not in r.text and '"error"' in r.text
        else:
            fake.resume.clear()
            pending = asyncio.create_task(b("playground", BODY))
            await asyncio.wait_for(fake.started.wait(), 3)
            assert (await b("usage")).json()["outstanding"]["outcome"] == "running"
            if reason == "logout":
                assert (await b("logout")).is_success
                assert (await pending).status_code == 401
            else:
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
        rows = call(store, u, "history")
        assert (
            len(rows) == 1 and rows[0]["charged"] == BUDGET and rows[0]["provenance"] == "conservative"
        )
        assert len([path for path, _ in fake.calls if path == "/api/chat"]) == 1
        assert not f.hub.control.watching


def test_reports(store, monkeypatch):
    t = owner(store)
    uid = call(store, t, "me")["id"]
    register(store, data("other"))
    other = call(store, t, "accounts")[1]["id"]
    call(store, t, "review", id=other, status="active")
    u = login(store, data("other"))["session"]
    with store.tx() as db:
        db.execute(
            """WITH keys AS (INSERT INTO credentials(account,label,verifier,revoked)
            SELECT %s,' -test',gen_random_uuid()::text,now() FROM generate_series(1,81)
            RETURNING id,account)
            INSERT INTO requests(id,account,key_id,admitted,ended,model,outcome,charged,provenance,
            prompt_tokens,completion_tokens,timings)
            SELECT gen_random_uuid(),account,id,current_date-interval '1 second',now(),%s,
            'completed',5,'measured',2,3,'{"wall_s":2,"private":4}' FROM keys""",
            (uid, MODEL),
        )
        db.execute(
            """INSERT INTO requests(id,account,source,ended,model,outcome,charged,provenance)
            VALUES(gen_random_uuid(),%s,'playground',now(),%s,'failed',5120,'conservative')""",
            (uid, OTHER),
        )
    first = call(store, t, "requests", period="7d")
    assert len(first["items"]) == 50 and first["next"] and first["partial"]
    assert all("private" not in r["timings"] for r in first["items"])
    cut = first["as_of"].isoformat()
    with store.tx() as db:
        db.execute(
            """INSERT INTO requests(id,account,source,ended,model,outcome,charged,provenance)
            VALUES(gen_random_uuid(),%s,'playground',now(),%s,'failed',0,'released')""",
            (uid, OTHER),
        )
    last = call(store, t, "requests", period="7d", as_of=cut, cursor=first["next"])
    assert not last["next"] and len({r["id"] for r in first["items"] + last["items"]}) == 82
    stats = call(store, t, "analytics", as_of=cut)
    assert len(stats["keys"]) == 82 and len(stats["days"]) == 2
    assert stats["totals"]["requests"] == 82 and stats["totals"]["total_tokens"] == 405
    assert stats["totals"]["charged"] == 405 + BUDGET and stats["totals"]["avg_wall_s"] == 2
    assert stats["totals"]["wall_samples"] == stats["totals"]["measured_samples"] == 81
    assert call(store, t, "analytics", period="today")["totals"]["requests"] == 2
    yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    args = {
        "period": "custom",
        "start": yesterday,
        "end": yesterday,
        "model": MODEL,
        "outcome": "completed",
        "source": "api",
    }
    assert call(store, t, "analytics", **args)["totals"]["requests"] == 81
    kid = last["items"][0]["key_id"]
    assert call(store, t, "analytics", **args, key_id=kid)["totals"]["requests"] == 1
    assert not call(store, u, "requests", key_id=kid)["items"]
    csv_text, _ = call(store, t, "export", as_of=cut)
    records = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(records) == 82 and records[1]["label"] == "' -test"
    assert "server_id" not in csv_text and "private" not in csv_text
    assert len(call(store, u, "export")[0].splitlines()) == 1
    monkeypatch.setattr(reports, "EXPORT_LIMIT", 80)
    with pytest.raises(Fault) as exc:
        call(store, t, "export")
    assert exc.value.code == "narrow_export"
    old = (datetime.now(UTC).date() - timedelta(days=32)).isoformat()
    with pytest.raises(Fault):
        call(store, t, "analytics", period="custom", start=old, end=old)


def test_self_policy(store):
    t = owner(store)
    new = secrets.token_urlsafe(10)[:13]
    call(store, t, "password", current=PASSWORD, password=new, confirmation=new)
    assert call(store, t, "me")["role"] == "owner"
    register(store, data("other"))
    other = call(store, t, "accounts")[1]["id"]
    call(store, t, "review", id=other, status="active")
    u = login(store, data("other"))["session"]
    with pytest.raises(Fault):
        call(store, u, "password", current=PASSWORD, password=new, confirmation=new)


def test_simultaneous_sources(store):
    from tests.phase05.test_managed import race

    token = owner(store)
    key = call(store, token, "key-create", label="api")
    control = Control(store)
    rows = [{"id": uuid4().hex, "model": MODEL, "source": kind} for kind in ("api", "playground")]
    refs = [digest(key["secret"]), digest(token)]
    results = race(lambda i: control.admit(refs[i], rows[i]), 2)
    assert results.count("account_busy") == 1
    row = rows[results.index(2)]
    control.finish({**row, "outcome": "cancelled"})
    control.finish({**row, "outcome": "failed", "dispatched": True})
    assert call(store, token, "usage")["used"]["tokens"] == 0
    assert call(store, token, "history")[0]["outcome"] == "cancelled"


@pytest.mark.asyncio
async def test_browser_scope_and_reporting(store, tmp_path, monkeypatch):
    async with console(store, tmp_path, monkeypatch) as (f, t, u, b):
        assert (await b("register", data("pending"))).json() == {"status": "pending"}
        assert (await b("login", creds("pending"))).status_code == 401
        assert (await b("login", creds("ab"))).is_success
        foreign = call(store, u, "key-create", label="foreign")
        assert (await b("key-revoke", {"id": str(foreign["id"])})).status_code == 403
        assert (await b("usage", {"id": str(call(store, u, "me")["id"])})).status_code == 403
        assert (await b("control", {"field": "paused", "value": True})).status_code == 403
        assert (
            await b("requests", {"period": "custom", "start": "invalid", "end": "invalid"})
        ).status_code == 400
        assert (await b("analytics", {"source": "other"})).status_code == 400
        assert (await b("requests", {"cursor": "bad"})).status_code == 400
        f.keys[0] = foreign
        assert (await f.post()).is_success
        assert not (await b("requests")).json()["items"]
        assert (await b("logout")).is_success
        legacy = {"Authorization": "Bearer " + u}
        assert (await f.client.post("/account/playground", headers=legacy, json=BODY)).is_success
        assert (await f.client.get("/v1/models", headers=legacy)).status_code == 401
        f.hub.control.failed = True
        assert (await f.client.get("/public/catalog")).status_code == 503
        assert (
            await f.client.post("/account/playground", headers=legacy, json=BODY)
        ).status_code == 503
