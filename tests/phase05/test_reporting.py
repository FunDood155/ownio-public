"""Boundaries on real, isolated managed v2 records. Never use an owner database."""
import csv
import io
from datetime import UTC, datetime, timedelta

import pytest

from central.managed import reports
from gateway.keys import Fault
from tests.phase05.test_console import console, creds
from tests.phase05.test_managed import MODEL, call, owner
from tests.phase05.test_managed import store as store  # noqa: PLC0414


def seed(store, account, size):
    with store.tx() as db:
        db.execute(
            """INSERT INTO requests(id,account,source,admitted,ended,model,outcome,charged,
            provenance,prompt_tokens,completion_tokens,timings)
            SELECT gen_random_uuid(),%s,'playground',now(),now(),%s,'completed',3,
            'measured',1,2,'{"wall_s":0.5}' FROM generate_series(1,%s)""",
            (account, MODEL, size),
        )


def test_exact_export_and_group_bounds(store):
    token = owner(store)
    account = call(store, token, "me")["id"]
    seed(store, account, 10000)
    body, info = call(store, token, "export")
    assert len(list(csv.DictReader(io.StringIO(body)))) == 10000
    seed(store, account, 1)
    assert call(store, token, "export", as_of=info["as_of"].isoformat())[0] == body
    with pytest.raises(Fault) as err:
        call(store, token, "export")
    assert err.value.code == "narrow_export"
    with store.tx() as db:
        db.execute(
            """WITH ids AS (INSERT INTO credentials(account,label,verifier,revoked)
            SELECT %s,'archived',gen_random_uuid()::text,now() FROM generate_series(1,5001)
            RETURNING account,id)
            INSERT INTO requests(id,account,key_id,model,ended,outcome,charged,provenance)
            SELECT gen_random_uuid(),account,id,%s,now(),'rejected',0,'released' FROM ids""",
            (account, MODEL),
        )
    with pytest.raises(Fault) as err:
        call(store, token, "analytics")
    assert err.value.code == "narrow_report"
    assert call(store, token, "analytics", source="playground")["totals"]["requests"] == 10001


@pytest.mark.asyncio
async def test_owned_http_window(store, tmp_path, monkeypatch):
    async with console(store, tmp_path, monkeypatch) as (_, _, user, b):
        uid = call(store, user, "me")["id"]
        assert (await b("export")).status_code == 401
        assert (await b("login", creds())).is_success
        assert (await b("export", headers={})).status_code == 403
        assert (await b("requests")).json()["items"] == []
        count = 0
        for target in [1, 50, 51, 137]:
            seed(store, uid, target - count)
            count = target
            first = (await b("requests")).json()
            assert len(first["items"]) == min(target, 50)
            assert bool(first["next"]) == (target > 50)
        window = {"as_of": first["as_of"]}
        seed(store, uid, 1)
        rows, page = [], first
        while True:
            rows.extend(page["items"])
            if not page["next"]:
                break
            page = (await b("requests", {**window, "cursor": page["next"]})).json()
            assert page["as_of"] == window["as_of"]
        assert len(rows) == len({r["id"] for r in rows}) == 137
        rid = rows[0]["id"]
        totals = (await b("analytics", window)).json()["totals"]
        assert (totals["requests"], totals["total_tokens"], totals["charged"]) == (137, 411, 411)
        export = await b("export", window)
        assert export.headers["x-ownio-as-of"] == window["as_of"]
        assert export.headers["x-ownio-partial"] == "true"
        assert [r["id"] for r in csv.DictReader(io.StringIO(export.text))] == [r["id"] for r in rows]
        with store.tx() as db:
            db.execute("UPDATE requests SET outcome='failed' WHERE id=%s", (rid,))
        assert (await b("request", {"id": rid})).json()["outcome"] == "failed"
        assert (await b("analytics", {**window, "outcome": "failed"})).json()["totals"]["requests"] == 1
        stale = (datetime.now(UTC) - timedelta(minutes=16)).isoformat()
        assert (await b("requests", {"as_of": stale})).json()["error"]["code"] == "expired_window"
        assert (await b("logout")).is_success
        assert (await b("login", creds("ab"))).is_success
        assert (await b("request", {"id": rid})).status_code == 404
        assert len((await b("export")).text.splitlines()) == 1


def test_utf8_and_formulas():
    text = reports.export([
        dict.fromkeys(reports.CSV_FIELDS) | {"label": prefix + 'λ,"quoted"', "timings": {}}
        for prefix in ("=", " +", "-", "@")
    ])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert all(r["label"].startswith("'") and r["label"].endswith('λ,"quoted"') for r in rows)


def test_pending_settlement_same_cutoff(store):
    token = owner(store)
    account = call(store, token, "me")["id"]
    with store.tx() as db:
        rid = db.execute(
            """INSERT INTO requests(id,account,source,model,outcome,charged,provenance)
            VALUES(gen_random_uuid(),%s,'playground',%s,'queued',5120,'reserved') RETURNING id""",
            (account, MODEL),
        ).fetchone()["id"]
    queued = call(store, token, "analytics")
    cut = queued["as_of"].isoformat()
    assert queued["outcomes"][0]["outcome"] == "queued"
    assert queued["totals"]["total_tokens"] is None
    assert queued["totals"]["charged"] == 5120
    with store.tx() as db:
        db.execute("UPDATE requests SET outcome='running' WHERE id=%s", (rid,))
    assert call(store, token, "requests", as_of=cut, outcome="running")["items"][0]["id"] == rid
    with store.tx() as db:
        db.execute(
            """UPDATE requests SET outcome='completed', ended=now(), charged=0,
            provenance='measured',prompt_tokens=0,completion_tokens=0 WHERE id=%s""",
            (rid,),
        )
    done = call(store, token, "analytics", as_of=cut)
    assert done["outcomes"][0]["outcome"] == "completed"
    assert done["totals"]["total_tokens"] == done["totals"]["charged"] == 0
    assert done["totals"]["measured_samples"] == 1
