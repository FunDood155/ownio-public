"""Synthetic disposable policy integration. Execute through the shell guard only."""

import os
import sys
from pathlib import Path
from uuid import uuid4, UUID
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
import psycopg
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from central.managed.identity import verify_v3
from gateway.keys import Fault


def failure(kind, value, tb):
    import traceback

    traceback.print_tb(tb)
    print(kind.__name__, getattr(value, "sqlstate", None), getattr(value, "code", None))


sys.excepthook = failure


def url(name):
    return make_conninfo(host="127.0.0.1", port=56309, dbname="ownio_policy_test", user=name)


def connect(name="agent"):
    return psycopg.connect(url(name), autocommit=True, connect_timeout=3)


with connect() as db:
    data = os.environ["OWNIO_V3_TEST_DATA"]
    assert data.startswith("/tmp/ownio-v3.") and data.endswith("/data")
    assert db.execute("SHOW data_directory").fetchone() == (data,)
    assert db.execute(
        "SELECT current_database(),inet_server_addr()::text,to_regnamespace('ownio') IS NULL"
    ).fetchone() == ("ownio_policy_test", "127.0.0.1/32", True)
    for file in sorted((ROOT / "central/managed/migrations").glob("00[1234567]*.sql")):
        with db.transaction():
            db.execute(file.read_text())
    verify_v3(db)
    for name in ("runtime", "auth", "worker", "registry", "bootstrap", "cleanup"):
        role = "ownio_runtime" if name == "runtime" else "ownio_v3_" + name
        db.execute(f"CREATE ROLE test_{name} LOGIN INHERIT")
        db.execute(f"GRANT {role} TO test_{name}")
for name in ("runtime", "worker", "registry"):
    with connect("test_" + name) as db:
        for query in (
            "SELECT verifier FROM ownio.credentials",
            "SELECT ownio.v3_request_actor(NULL,'api')",
            "SELECT ownio.v3_eligible(NULL,NULL,NULL,NULL)",
            "SELECT authorization_verifier FROM ownio.requests",
        ):
            try:
                db.execute(query)
            except psycopg.errors.InsufficientPrivilege:
                continue
            raise AssertionError("unexpected authority")
        if name == "worker":
            db.execute(
                "SELECT id,account,key_id,configuration_id,route_scope,quota_scope,intended_server FROM ownio.requests"
            )
            db.execute("SELECT * FROM ownio.server_model_policies")
print("PASS restricted bearer/helper denials and worker attribution projection")

import asyncio
import secrets
import threading
import time
from unittest.mock import patch
from fastapi.testclient import TestClient
from central.config import provision, server_tls, client_tls
from central.managed.registry import PolicyStore
from central.managed.fleet import PolicyHub, Setup
from central.managed.service import HASH, digest
from connector.policy import register, session, prove_legacy
from gateway.main import create_app
from gateway.schemas import MODELS
from playgrounds.terminal.session import Stats

pw = secrets.token_urlsafe(24)
with connect("test_bootstrap") as db:
    db.execute("SELECT ownio.v3_register('ow','Owner',%s,true)", (HASH.hash(pw),))

alias = "qwen3.5-2b"
tag = MODELS[alias]
artifact = "sha256:" + "a" * 64


class MockRuntime:
    recovery = False
    managed = None
    approved = [alias]
    fail = False
    delay = 0
    fail_after_text = False

    async def metadata(self, path, payload=None):
        if self.fail:
            raise ValueError
        if path == "/api/tags":
            return {"models": [{"name": tag, "digest": artifact}]}
        return {"thinking": {"values": [False, True]}}

    async def resident(self):
        return None

    async def run(self, chat, record, reply, recheck):
        await asyncio.sleep(self.delay)
        await reply.text("content", "synthetic")
        if self.fail_after_text:
            raise ValueError
        await reply.finish(Stats(alias, 0.001, None, None, None, 7, 2, None, None, "stop"))


with TemporaryDirectory() as tmp, TemporaryDirectory() as device:
    root, device = Path(tmp), Path(device)
    provision(root, "127.0.0.1", 56319)
    tls = client_tls((root / "ca.pem").read_bytes())
    store = PolicyStore(*(url("test_" + name) for name in ("runtime", "auth", "worker", "registry", "cleanup")))
    hub = PolicyHub(root, "127.0.0.1", 0, server_tls(root), store, max_servers=3)
    if os.environ.get("OWNIO_CHROMIUM"):
        assert (ROOT / "frontend/dist/index.html").is_file()
    app = create_app(root, remote=hub, capacity=2)
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50101)) as client:
        address = "wss://127.0.0.1:" + str(hub.server.sockets[0].getsockname()[1]) + "/connector"

        def post(op, token=None, expected=200, **body):
            result = client.post(
                "/account/" + op,
                json=body,
                headers={"Authorization": "Bearer " + token} if token else {},
            )
            if result.status_code != expected:
                print(op, result.status_code, expected, result.json().get("error", {}).get("code"))
                raise AssertionError
            return result.json()

        def login(name):
            return post("login", username=name, password=pw)["session"]

        owner = login("ow")

        def user(name):
            post("register", username=name, display_name=name, password=pw, confirmation=pw)
            uid = next(x["id"] for x in post("accounts", owner) if x["username"] == name)
            post("review", owner, id=uid, **{"status": "active"})
            return uid, login(name)

        uid, person = user("contributor1")
        other, developer = user("developer1")
        post(
            "admin",
            owner,
            id=other,
            enabled=True,
            permissions=["contributors.view", "contributors.review"],
        )
        developer = login("developer1")
        post("enroll-issue", developer, 403, label="Denied")
        post("apply", person)
        post("contribution", owner, id=uid, approve=True)

        def issue():
            return post("enroll-issue", person, label="Test")

        setup = Setup(
            hardware=str(uuid4()),
            specs=dict(os="Linux", cpu="Mock", ram_mib=4096, connector_version="3"),
            models=[tag],
        )
        issued = issue()

        def consume(_):
            try:
                return hub.consume(digest(issued["token"]), setup)
            except Fault as exc:
                assert exc.status == 403

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(consume, range(2)))
        assert results.count(None) == 1
        post("enroll-review", person, 403, id=issued["id"], approve=True)
        post("enroll-review", owner, id=issued["id"], approve=False)
        issued = issue()
        post("enroll-cancel", person, id=issued["id"])
        assert not consume(0)
        issued = issue()
        with connect() as db:
            db.execute(
                "UPDATE ownio.server_enrollments SET issued_at=issued_at-interval '16 minutes',expires_at=expires_at-interval '16 minutes' WHERE id=%s",
                (issued["id"],),
            )
        assert not consume(0)
        issued = issue()
        try:
            hub.consume(digest(issued["token"]), setup)
        except Fault as exc:
            assert exc.status == 409
        else:
            raise AssertionError
        post("enroll-cancel", person, id=issued["id"])
        issued = issue()
        sid, en = asyncio.run(register(device, address, tls, issued["token"], [tag]))
        assert str(en) == issued["id"]

        def registry(kind, status=200):
            return post("registry", person, status, server=str(sid), operation=kind)

        registry("provision", 403)
        post("enroll-review", developer, 403, id=str(en), approve=True)
        post("admin", owner, id=other, enabled=False, permissions=[])
        developer = login("developer1")
        post("enroll-review", owner, id=str(en), approve=True)
        assert any(x["state"] == "approved" for x in post("enrollment-status", person))
        secret = registry("provision")["secret"]
        print(
            "PASS enrollment races, expiry, cancellation, rejection, duplicate hardware, WSS setup, approval and provision"
        )

        def create(token, personal, name=alias, sha=artifact):
            return post(
                "model-create",
                token,
                personal=personal,
                alias=name,
                artifact_digest=sha,
                runtime_tag=tag,
                model_version="1",
                quantization="Q4",
                parameter_count=2000000000,
                supports_thinking=True,
                context_limit=4096,
                output_limit=1024,
                license_identifier="Test",
                license_reference="https://example.invalid",
                capabilities=["chat", "streaming", "thinking"],
            )["id"]

        cid = create(owner, False)
        private = create(person, True, "experiment")
        private2 = create(owner, True, "experiment")
        assert private != private2 and not any(
            m["id"] == private2 for m in post("configurations", person)
        )
        post("model-review", person, 403, id=cid, decision="approved")
        post("model-review", owner, id=cid, decision="approved")
        req = post("model-submit", person, id=private)["id"]
        post("model-decision", owner, id=req, global_id=cid)
        x = create(person, True, "extra", "sha256:" + "b" * 64)
        req = post("model-submit", person, id=x)["id"]
        post("model-decision", owner, 403, id=req, global_id=cid)
        post("model-decision", owner, id=req, global_id=None)
        post(
            "model-policy",
            person,
            403,
            server=str(sid),
            configuration=private,
            personal=True,
            shared=True,
        )
        post("model-policy", person, server=str(sid), configuration=cid, personal=True, shared=True)
        post("model-policy", person, server=str(sid), configuration=x, personal=True, shared=False)
        post("model-policy", person, server=str(sid), configuration=private, personal=True, shared=False)

        def preference(mode):
            post(
                "server-preference",
                person,
                server=str(sid),
                mode=mode,
                desired="enabled",
                local_opt_in=True,
            )
            registry("reconcile")

        preference("shared")
        with connect() as db:
            db.execute(
                "UPDATE ownio.servers SET hardware_digest=NULL,provisioning_state='reconciling',state='disabled',pre_reconciliation_state='enabled' WHERE id=%s",
                (sid,),
            )
        prior = hub.registry.machine(sid)
        post("legacy-challenge", owner, 403, server=str(sid), label="Migrated")
        challenge = post("legacy-challenge", person, server=str(sid), label="Migrated")["challenge"]
        asyncio.run(prove_legacy(device, address, tls, secret, challenge))
        after = hub.registry.machine(sid)
        assert (
            prior["binding"] == after["binding"]
            and after["hardware_digest"]
            and after["state"] == "disabled"
        )
        print(
            "PASS legacy credential, independent hardware proof, owner isolation and preserved binding"
        )
        post("inventory", developer, 403, server=str(sid))
        print(
            "PASS scoped configurations, review link, changed digest refusal, personal isolation and shared preference"
        )
        runtime = MockRuntime()
        runtime.marker = device / "inflight"

        def start(offline=False):
            future = asyncio.run_coroutine_threadsafe(
                session(device, address, tls, secret, runtime, ["experiment=" + tag]), hub.loop
            )
            for _ in range(150):
                if future.done():
                    future.result()
                    raise AssertionError
                if (
                    hub.sessions.get(sid)
                    and hub.sessions[sid].seq >= 0
                    and hub.sessions[sid].idle != offline
                ):
                    return future
                time.sleep(0.04)
            raise AssertionError("No ready peer")

        def stop(future):
            future.cancel()
            for _ in range(100):
                if sid not in hub.sessions:
                    return
                time.sleep(0.03)
            raise AssertionError

        peer = start()
        assert post("catalog", developer)["models"][0]["state"] == "available"
        assert post("catalog", person)["models"][0]["state"] == "offline"
        assert any(
            m["installed"] and m["ready"] and not m["loaded"]
            for m in post("inventory", person, server=str(sid))
        )
        key = post("key-create", developer, label="Test")["secret"]
        ownkey = post("key-create", person, label="Local")["secret"]

        def chat(token, personal=False, stream=False, expected=200, model=alias):
            headers = {"Authorization": "Bearer " + token}
            if personal:
                headers["X-Ownio-Server"] = str(sid)
            api = token.startswith("ownio_sk_")
            r = client.post(
                "/v1/chat/completions" if api else "/account/playground",
                headers=headers,
                json=dict(model=model, messages=[dict(role="user", content="synthetic")], stream=stream),
            )
            if r.status_code != expected:
                print("chat", r.status_code, expected, r.json()["error"]["code"])
                raise AssertionError
            if expected == 200:
                assert ("[DONE]" if stream else "synthetic") in r.text
            else:
                return r.json()["error"]["code"]

        def read(path, secret, expected=200, server=None):
            headers = {"Authorization": "Bearer " + secret}
            if server:
                headers["X-Ownio-Server"] = str(server)
            response = client.get("/v1/" + path, headers=headers)
            assert response.status_code == expected, (path, response.status_code, expected)
            assert response.headers["cache-control"] == "no-store"
            assert secret not in response.text and digest(secret) not in response.text
            return response.json()

        owner_key = post("key-create", owner, label="Status")["secret"]
        expired = post("key-create", developer, label="Expired")
        revoked = post("key-create", developer, label="Revoked")
        with connect() as db:
            db.execute(
                "UPDATE ownio.credentials SET expires=now()-interval '1 second' WHERE id=%s",
                (expired["id"],),
            )
        assert read("models", revoked["secret"])["data"]
        post("key-revoke", developer, id=revoked["id"])
        for invalid in (expired["secret"], revoked["secret"], "ownio_sk_" + secrets.token_urlsafe(32)):
            for path in ("models", "status"):
                assert read(path, invalid, 401)["error"]["code"] == "invalid_key"
            assert chat(invalid, expected=401) == "invalid_key"
        with connect("test_runtime") as rt, rt.transaction():
            rt.execute("SET TRANSACTION READ ONLY")
            result = rt.execute("SELECT * FROM ownio.v3_api_scope(%s)", (digest(key),))
            assert [c.name for c in result.description] == ["id", "is_owner", "is_contributor"]
            identity, privileged, contributor = result.fetchone()
            assert str(identity) == str(other) and not privileged and not contributor
        # Isolate the account gate from the normal suspension workflow's key revocation.
        with connect() as db:
            db.execute("UPDATE ownio.accounts SET status='suspended' WHERE id=%s", (other,))
            try:
                read("models", key, 401)
                read("status", key, 401)
                assert chat(key, expected=401) == "invalid_key"
            finally:
                db.execute("UPDATE ownio.accounts SET status='active' WHERE id=%s", (other,))
        assert read("models", key)["data"] == [
            dict(id=alias, object="model", owned_by="ownio", created=0)
        ]
        assert read("models", ownkey)["data"] == []
        assert read("status", key, 403)["error"]["code"] == "forbidden"
        status = read("status", owner_key)
        assert status["health"]["ready"] and status["snapshot"]["scope"] == "shared"
        assert "experiment" not in str(status) and str(sid) not in str(status)
        with connect() as db:
            assert db.execute("SELECT count(*) FROM ownio.requests").fetchone() == (0,)
            assert db.execute(
                "SELECT count(*) FROM ownio.credentials WHERE last_inference_at IS NOT NULL"
            ).fetchone() == (0,)
            db.execute("REVOKE EXECUTE ON FUNCTION ownio.v3_api_scope(text) FROM ownio_runtime")
            try:
                read("models", key, 503)
                read("status", owner_key, 503)
                chat(key, expected=503)
            finally:
                db.execute("GRANT EXECUTE ON FUNCTION ownio.v3_api_scope(text) TO ownio_runtime")
        asyncio.run_coroutine_threadsafe(hub.control.refresh(hub), hub.loop).result(8)
        assert hub.control.online
        print(
            "PASS read-only discovery and privileged status, invalid/expired/revoked keys and authority loss"
        )
        # Exercise final authorization even when a credential changes after lookup.
        racing = post("key-create", developer, label="Revocation race")
        original = hub.control.admit_route

        def revoke_before_admit(*args):
            with connect("test_runtime") as rt:
                rt.execute("SELECT ownio.v3_key(%s,'revoke',%s)", (digest(developer), racing["id"]))
            return original(*args)

        with patch.object(hub.control, "admit_route", revoke_before_admit):
            assert chat(racing["secret"], expected=401) == "invalid_key"
        with connect() as db:
            # Synthetic occupied slots from 32 independent accounts.
            busy = db.execute("""WITH actors AS (
                INSERT INTO ownio.accounts(username,display_name,password_hash,status)
                SELECT 'capacity'||i,'Capacity','unused','active' FROM generate_series(1,32) i RETURNING id
            ) INSERT INTO ownio.requests(id,account,model,source,outcome,charged,provenance)
              SELECT gen_random_uuid(),id,'synthetic','playground','queued',5120,'reserved'
              FROM actors RETURNING account""").fetchall()
            ids = [r[0] for r in busy]
            assert len(ids) == 32
            assert chat(key, expected=503) == "queue_full"
            db.execute("DELETE FROM ownio.requests WHERE account=ANY(%s)", (ids,))
            db.execute("DELETE FROM ownio.accounts WHERE id=ANY(%s)", (ids,))
            assert db.execute("SELECT count(*) FROM ownio.requests").fetchone() == (0,)
        print("PASS final admission revalidation and SQL global capacity denial")
        chat(key)
        chat(developer, stream=True)
        assert chat(person, expected=503) == "model_unavailable"
        chat(ownkey, True)
        chat(owner, True, expected=403)
        chat(owner)
        assert read("models", key)["data"]
        assert read("status", owner_key)["health"]["database"]
        with connect() as db:
            records = db.execute(
                "SELECT source,quota_scope,charged,provenance,key_id IS NULL FROM ownio.requests ORDER BY admitted"
            ).fetchall()
            assert records == [
                ("api", "standard", 9, "measured", False),
                ("playground", "standard", 9, "measured", True),
                ("api", "personal_exempt", 9, "measured", False),
                ("playground", "owner_exempt", 9, "measured", True),
            ]
        assert len(post("policy-history", person)) == 1
        assert post("usage", owner)["remaining"]["daily"] is None
        assert post("usage", developer)["remaining"]["daily"] == 48
        assert post("analytics", developer)["totals"]["requests"] == 2
        from datetime import datetime, timezone
        day=datetime.now(timezone.utc).date().isoformat()
        activity=dict(start=day,end=day,server=str(sid))
        shared=post("fleet-activity",owner,view="shared",**activity)
        assert sum(x["requests"] for x in shared)==3 and sum(x["charged"] for x in shared)==27
        own=post("fleet-activity",person,view="own",**activity)
        assert sum(x["requests"] for x in own)==4
        post("fleet-activity",developer,403,view="shared",**activity)
        post("fleet-activity",person,403,view="private",**activity)
        assert sum(x["requests"] for x in post("fleet-activity",owner,view="shared",source="api",model=alias,**activity))==1
        print("PASS explicit Shared versus own fleet daily counts and filter/authority boundaries")
        assert not post("requests", developer, model="experiment")["items"]
        ref = post("requests", developer)["items"][0]["id"]
        assert post("request", developer, id=ref)["total_tokens"] == 9
        post("request", person, 404, id=ref)
        csv = client.post("/account/export", headers={"Authorization": "Bearer " + developer}, json={})
        assert csv.status_code == 200 and ref in csv.text and "synthetic" not in csv.text
        print(
            "PASS real gateway and mock Connector API/Playground streaming, route pinning, attribution, settlement and scoped history"
        )
        stop(peer)
        preference("private")
        assert not post("fleet-activity",owner,view="shared",**activity)
        private=post("fleet-activity",owner,view="private",**activity)
        assert sum(x["requests"] for x in private)==4 and all(x["charged"] is None for x in private)
        post("fleet-activity",owner,400,view="private",source="api",**activity)
        assert sum(x["requests"] for x in post("fleet-activity",person,view="own",**activity))==4
        print("PASS current Private transition excludes historical Shared projection; spectator counts only")
        peer = start()
        assert not post("servers", developer)
        assert "account" not in next(r for r in post("servers", owner) if r["id"] == str(sid))
        chat(person, True, model="experiment")
        chat(owner, True, model="experiment", expected=403)
        post("registry", owner, 403, server=str(sid), operation="revoke")
        chat(developer, model="experiment", expected=403)
        assert read("models", key)["data"] == []
        assert "experiment" in {m["id"] for m in read("models", ownkey, server=sid)["data"]}
        for secret in (key, owner_key):
            assert read("models", secret, 403, sid) == read("models", secret, 403, uuid4())
        assert read("status", owner_key, 403, sid) == read("status", owner_key, 403, uuid4())
        assert "experiment" not in str(read("status", owner_key))
        assert chat(key, expected=503) == "model_unavailable"
        print("PASS personal discovery scoped to owner and uniform private target denial")
        chat(ownkey, True)
        stop(peer)
        preference("shared")
        from gateway.state import atomic

        def interrupt(path, value):
            atomic(path, value)
            if path.name == "servers.json":
                raise OSError

        with patch("central.managed.registry.atomic", interrupt):
            registry("rotate", 503)
        assert hub.registry.pending(sid)
        assert "secret" not in registry("rotate")
        assert not hub.registry.pending(sid)
        secret = registry("rotate")["secret"]
        peer = start()
        chat(key)
        assert chat(developer, expected=429) == "quota_rpm"
        post("quota", owner, id=other, rpm=30, daily=4, tokens=5147, keys=None)
        chat(key)
        assert chat(key, expected=429) == "quota_daily"
        post("quota", owner, id=other, rpm=30, daily=100, tokens=5147, keys=None)
        assert chat(key, expected=429) == "quota_tokens"
        post("quota", owner, id=other, rpm=30, daily=100, tokens=150000, keys=None)
        with connect() as db:
            db.execute(
                "UPDATE ownio.requests SET admitted=date_trunc('day',now(),'UTC')-interval '1 second' WHERE account=%s",
                (other,),
            )
        assert post("usage", developer)["daily_used"] == 0
        with connect() as db:
            db.execute(
                "UPDATE ownio.requests SET admitted=clock_timestamp()-interval '60 seconds' WHERE account=%s",
                (other,),
            )
        assert post("usage", developer)["rpm_used"] == 0
        runtime.delay = 1
        key2 = post("key-create", developer, label="Second")["secret"]
        with ThreadPoolExecutor(3) as pool:
            running = pool.submit(chat, key2)
            for _ in range(80):
                if hub.reserved:
                    break
                time.sleep(0.04)
            assert chat(key, expected=429) == "account_busy"
            assert chat(developer, expected=429) == "account_busy"
            running.result()
        runtime.delay = 0
        print(
            "PASS rotation after lost disk acknowledgement, reservation boundary, UTC rollover and multi-key contention"
        )
        stop(peer)
        registry("deregister")
        assert hub.registry.machine(sid)["state"] == "revoked"
        print("PASS private/shared transitions, rotation, mixed RPM and deregistration")
        from gateway.keys import Key, registry as codec
        from datetime import datetime, UTC

        orphan = uuid4()
        atomic(
            hub.registry.path,
            codec.dump_json(
                [
                    Key(
                        id=orphan.hex,
                        label="Orphan",
                        owner=False,
                        created=datetime.now(UTC),
                        revoked=None,
                        verifier=digest(secrets.token_urlsafe()),
                    )
                ]
            ),
        )
        hub.registry.orphan(orphan)
        hub.registry.orphan(orphan, remove=True)
        assert not hub.registry.keys()
        print("PASS orphan fencing and verified removal")
        device = device / "second"
        device.mkdir(mode=0o700)
        sid, en = asyncio.run(register(device, address, tls, issue()["token"], [tag]))
        post("enroll-review", owner, id=str(en), approve=True)
        secret = registry("provision")["secret"]
        post("model-policy", person, server=str(sid), configuration=cid, personal=True, shared=True)
        preference("shared")
        runtime.marker = device / "inflight"
        peer = start()
        stop(peer)
        runtime.fail = True
        peer = start(offline=True)
        assert post("catalog", developer)["models"][0]["state"] == "offline"
        assert chat(key, expected=503) == "model_unavailable"
        stop(peer)
        runtime.fail = False
        peer = start()
        scheduler = app.state.scheduler
        # Saturation and expiry on an otherwise eligible, occupied machine.
        hub.sessions[sid].idle = False
        scheduler.capacity = 0
        assert chat(key, expected=503) == "queue_full"
        scheduler.capacity = 2
        scheduler.wait = 0.3
        chat(key, expected=504)
        scheduler.wait = 180
        hub.sessions[sid].idle = True
        with connect() as db:
            assert db.execute(
                "SELECT charged,provenance,code FROM ownio.requests WHERE account=%s ORDER BY admitted DESC LIMIT 2",
                (other,),
            ).fetchall() == [(0, "released", "timeout"), (0, "released", "overloaded")]
        print("PASS real offline Connector inventory, bounded queue and wait expiry")

        def reserve(token):
            row = dict(id=uuid4().hex, source="playground")
            return hub.control.admit_route(digest(token), row, UUID(cid), None)

        def deny_dispatch(q):
            try:
                hub.control.dispatch_to(q, hub.sessions[sid])
            except Fault as exc:
                assert exc.status == 403
            else:
                raise AssertionError
            result = dict(id=q["id"].hex, outcome="cancelled")
            hub.control.finish(result)
            hub.control.finish(result)

        denied = reserve(developer)
        with connect() as db:
            db.execute("UPDATE ownio.controls SET operating_mode='shared_maintenance'")
            deny_dispatch(denied)
            db.execute("UPDATE ownio.controls SET operating_mode='normal'")
        denied = reserve(developer)
        with connect() as db:
            db.execute(
                "UPDATE ownio.servers SET ready_until=clock_timestamp()-interval '1 second' WHERE id=%s",
                (sid,),
            )
            deny_dispatch(denied)
        stop(peer)
        peer = start()
        temporary = post("key-create", developer, label="Revocable")
        denied = hub.control.admit_route(
            digest(temporary["secret"]), dict(id=uuid4().hex, source="api"), UUID(cid), None
        )
        post("key-revoke", developer, id=temporary["id"])
        deny_dispatch(denied)
        denied = reserve(developer)
        post(
            "server-preference",
            person,
            server=str(sid),
            mode="private",
            desired="enabled",
            local_opt_in=True,
        )
        deny_dispatch(denied)
        stop(peer)
        preference("shared")
        peer = start()
        print(
            "PASS maintenance, key revocation, policy epoch change, queued cancellation and duplicate settlement"
        )
        dispatch = hub.control.dispatch_to

        def lose_model(q, machine):
            dispatch(q, machine)
            runtime.fail = True

        with patch.object(hub.control, "dispatch_to", lose_model):
            chat(key, expected=503)
        last = post("requests", developer)["items"][0]
        assert last["charged"] == 0 and last["provenance"] == "released"
        stop(peer)
        runtime.fail = False
        peer = start()
        print("PASS authenticated post-dispatch preflight refusal releases unused reservation")
        runtime.fail_after_text = True
        response = client.post(
            "/account/playground",
            headers={"Authorization": "Bearer " + developer},
            json=dict(model=alias, messages=[dict(role="user", content="synthetic")], stream=True),
        )
        assert (
            "synthetic" in response.text
            and "runtime_error" in response.text
            and "[DONE]" not in response.text
        )
        runtime.fail_after_text = False
        assert post("requests", developer)["items"][0]["provenance"] == "conservative"
        with patch.object(hub.control, "finish", wraps=hub.control.finish) as finish:
            actual = finish._mock_wraps

            def lost(row):
                actual(row)
                if finish.call_count == 1:
                    raise Fault(503, "database_unavailable")

            finish.side_effect = lost
            chat(key)
            assert finish.call_count == 2
        print("PASS partial stream failure, conservative charge and lost commit acknowledgement")
        if os.environ.get("OWNIO_PUBLIC_BROWSER_TEST") == "1":
            user("clouddeveloper")
            import importlib.util
            spec = importlib.util.spec_from_file_location("public_browser", ROOT / "scripts/phase08-public-browser.py")
            browser_test = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(browser_test)
            browser_test.exercise(app, hub, pw)
        elif os.environ.get("OWNIO_CHROMIUM"):
            import socket, subprocess, uvicorn

            # Attach only to our running TestClient app on its own event loop.
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", 8000))
                sock.listen()
                server = uvicorn.Server(
                    uvicorn.Config(
                        app,
                        lifespan="off",
                        host="127.0.0.1",
                        port=8000,
                        access_log=False,
                        log_level="critical",
                        proxy_headers=False,
                    )
                )
                serving = asyncio.run_coroutine_threadsafe(server.serve(sockets=[sock]), hub.loop)
                try:
                    for _ in range(100):
                        if server.started:
                            break
                        time.sleep(0.05)
                    assert server.started and not serving.done()
                    subprocess.run(
                        ["node", "tests/phase07-policy-browser.mjs"],
                        cwd=ROOT / "frontend",
                        input=pw.encode(),
                        check=True,
                        timeout=75,
                    )
                finally:
                    server.should_exit = True
                    serving.result(10)
        else:
            print("NOT RUN Chromium Playground")
        from gateway.schemas import Chat
        from central.recovery import recover

        async def cancel_running():
            row = dict(id=uuid4().hex, source="playground", outcome="cancelled")
            body = Chat(model=alias, messages=[dict(role="user", content="synthetic")])
            runtime.delay = 8
            task = asyncio.create_task(scheduler.run(digest(developer), body, row, None, None))
            async with asyncio.timeout(6):
                while not row.get("sent"):
                    if task.done():
                        await task
                    await asyncio.sleep(0.01)
                scheduler.cancel(UUID(row["id"]))
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError
                await hub.control.settle(row)
            assert hub.ledger.quarantined(sid.hex)
            return row["id"]

        ref = asyncio.run_coroutine_threadsafe(cancel_running(), hub.loop).result(9)
        assert post("request", developer, id=ref)["provenance"] == "conservative"
        peer.result(5)
        runtime.delay = 0
        recover(root, sid.hex)
        hub.ledger.load()
        peer = start()
        print("PASS cancellation after send, quarantine, verified mock stop and reconnect")
        running = reserve(owner)
        hub.control.dispatch_to(running, hub.sessions[sid])
        queued = reserve(developer)
        stop(peer)
        with connect() as db:
            db.execute(
                "UPDATE ownio.servers SET ready_until=now()-interval '1 second' WHERE id=%s", (sid,)
            )

    def fresh():
        return PolicyStore(*(url("test_" + name) for name in ("runtime", "auth", "worker", "registry", "cleanup")))

    try:
        fresh().open()
    except Fault as exc:
        assert exc.code == "unfinished_work"
    else:
        raise AssertionError
    assert fresh().recover_stopped() == 2
    assert fresh().recover_stopped() == 0
    with connect() as db:
        for row, charge, kind in [(queued, 0, "released"), (running, 5120, "conservative")]:
            assert db.execute(
                "SELECT charged,provenance,authorization_verifier IS NULL FROM ownio.requests WHERE id=%s",
                (row["id"],),
            ).fetchone() == (charge, kind, True)
    print("PASS second machine, restart refusal, offline reconciliation, retry and charge provenance")
