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

        # Real TLS/WSS handlers + actual restricted logins, mocked local effect.
        cid=post("model-create",owner,personal=False,alias=alias,artifact_digest=artifact,
            runtime_tag=tag,model_version="1",quantization="Q4",parameter_count=2000000000,
            supports_thinking=True,context_limit=4096,output_limit=1024,license_identifier="Test",
            license_reference="https://example.invalid",capabilities=["chat","streaming","thinking"])["id"]
        post("model-review",owner,id=cid,decision="approved")
        post("model-policy",person,server=str(sid),configuration=cid,personal=True,shared=True)
        post("server-preference",person,server=str(sid),mode="shared",desired="enabled",local_opt_in=True)
        registry("reconcile")
        from connector.management import Journal
        from types import SimpleNamespace
        from gateway.state import ensure_root
        from connector.recovery import Recovery
        class MockGate:
            task=None
            routine=False
            recovery_block=False
            job=None
            def idle(self): return self.task is None or self.task.done()
            def available(self): return not self.routine and not self.recovery_block and not self.journal.fenced()
            def attach(self,job,task):
                assert self.available() and self.task is None
                self.job,self.task=str(UUID(job)),task
            def detach(self,task):
                if self.task is task: self.job=self.task=None
            def active_allowed(self,job): assert self.job==str(UUID(job))
        class MockState:
            root=device
            def read(self): return {"consent":True,"stopped":False,"service_stop":False,"emergency":False}
        class MockSupervisor:
            status="stopped"
            restarts=0
            identity=0
            fail_restart=False
            def observe(self): return self.status
            def record(self): return {"identity":{"synthetic":self.identity}}
            async def start(self, runtime, before, recheck):
                await before()
                self.restarts+=1
                if self.fail_restart:
                    raise ValueError("synthetic restart failure")
                self.status="running"
                runtime.fail=False
                return {"verified":True,"idle":True}
            async def verify(self,runtime):
                assert self.status=="running" and not runtime.fail
                return {"verified":True,"idle":True}
        class MockAdapter:
            gate = MockGate()
            supervisor=MockSupervisor()
            count = 0
            progress = None
            def capacity(self): return {"disk_free":10**10,"memory_available":10**10}
            async def reconciliation_evidence(self,op):
                return {"idle":True,"runtime":self.supervisor.status,"operation":op.id}
            def check_consent(self, operation):
                assert operation in ("runtime.start","runtime.stop","runtime.restart","model.load","model.unload","model.delete","model.download","inference.cancel")
            async def perform(self, op, before_effect, recheck):
                await before_effect()
                self.count += 1
                if self.count==1:
                    self.progress={"id":op.id,"phase":"executing","operation":op.operation}
                    await asyncio.sleep(3)
                    self.progress=None
                if op.operation=="inference.cancel":
                    task=self.gate.task
                    assert task and self.gate.job==op.job
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                    assert task.cancelled()
                if op.operation in ("runtime.start","runtime.restart"):
                    self.supervisor.status="running"
                    runtime.fail=False
                elif op.operation=="runtime.stop":
                    self.supervisor.status="stopped"
                    runtime.fail=True
                await recheck()
                return {"verified": True, "idle": True, **(
                    {"observed_digest":artifact} if op.operation=="model.download" else {})}
        runtime = MockRuntime()
        runtime.marker = device / "mock-marker"
        runtime.fail = True
        adapter = MockAdapter()
        journal = Journal(device)
        journal.recover()
        adapter.gate.journal=journal
        adapter.runtime=runtime
        recovery=Recovery(MockState(),adapter.supervisor,runtime,adapter.gate)
        thread_error = []
        async def serve():
            await session(device, address, tls, secret, runtime,gate=adapter.gate, adapter=adapter, journal=journal,recovery=recovery)
        def remote():
            try:
                asyncio.run(serve())
            except Exception as e:
                thread_error.append(type(e).__name__)
        t = threading.Thread(target=remote, daemon=True)
        t.start()
        def until(fn, seconds=15):
            end = time.monotonic()+seconds
            while time.monotonic()<end:
                result=fn()
                if result: return result
                time.sleep(.1)
            raise AssertionError("Timed out")
        until(lambda: hub.operations.initialized and hub.sessions.get(sid) and hub.sessions[sid].fresh())
        body = dict(id=str(uuid4()), server=str(sid), operation="runtime.start",
                    configuration=None, job=None, runtime_tag=None,
                    artifact_digest=None, expected_bytes=None, confirmed=True)
        post("operation-submit", owner, 403, **body)
        post("operation-submit", developer, 403, **body)
        accepted = post("operation-submit", person, **body)
        assert accepted["accepted"]
        progress=until(lambda:next((r["progress"] for r in post("distributed-snapshot",person)["operations"]
            if r["id"]==body["id"] and r["progress"]),None))
        assert progress["phase"]=="executing"
        private_view=post("distributed-snapshot",owner)
        assert not private_view["operations"]
        scoped=post("distributed-snapshot",person)
        assert scoped["queue"]=={"waiting":0,"active":0}
        assert any(s["id"]==str(sid) and "inventory" in s for s in scoped["fleet"])
        result = until(lambda: next((r for r in post("operation-list", person)
            if r["id"] == body["id"] and r["ended_at"]), None))
        assert result["state"] == "succeeded" and result["verified"] and adapter.count == 1, result["state"]
        assert post("operation-submit", person, **body)["state"] == "succeeded"
        post("operation-submit", person, 409, **{**body, "operation":"runtime.stop"})
        assert adapter.count == 1
        for kind in ("runtime.restart","model.load","model.unload","model.download","model.delete","runtime.stop"):
            payload={**body,"id":str(uuid4()),"operation":kind}
            if kind.startswith("model."):
                payload.update(configuration=cid,runtime_tag=tag,artifact_digest=artifact)
            if kind=="model.download":
                payload.update(configuration=None,artifact_digest=None,expected_bytes=1024)
            post("operation-submit",person,**payload)
            result=until(lambda:next((r for r in post("operation-list",person)
                if r["id"]==payload["id"] and r["ended_at"]),None))
            assert result["state"]=="succeeded", (kind,result["state"])
            if kind=="model.download":
                assert result["observed_artifact_digest"]==artifact
        assert adapter.count==7
        bad={**body,"id":str(uuid4()),"operation":"model.download",
             "runtime_tag":tag,"artifact_digest":"sha256:"+"b"*64,"expected_bytes":1024}
        post("operation-submit",person,**bad)
        uncertain=until(lambda:next((r for r in post("operation-list",person) if r["id"]==bad["id"] and r["state"]=="uncertain"),None))
        assert uncertain["ended_at"] is None and journal.fenced()
        post("operation-reconcile",owner,403,id=bad["id"],confirmed=True)
        post("operation-reconcile",person,id=bad["id"],confirmed=True)
        repaired=until(lambda:next((r for r in post("operation-list",person) if r["id"]==bad["id"] and r["ended_at"]),None))
        assert repaired["state"]=="failed" and not journal.fenced() and adapter.count==8
        print("PASS observed digest mismatch stays uncertain, explicit same-account reconciliation only to failed")
        payload={**body,"id":str(uuid4())}
        post("operation-submit",person,**payload)
        until(lambda:next((r for r in post("operation-list",person) if r["id"]==payload["id"] and r["ended_at"]),None))
        until(lambda: hub.sessions.get(sid) and hub.sessions[sid].reachable and hub.sessions[sid].configs,seconds=25)
        adapter.supervisor.status="crashed"
        runtime.fail=True
        incident=asyncio.run(recovery.detect())
        assert incident["state"]=="waiting"
        time.sleep(3)
        assert adapter.supervisor.restarts==0
        until(lambda: recovery.read()["state"]=="resolved",seconds=20)
        assert adapter.supervisor.restarts==1
        with connect("test_worker") as db:
            assert db.execute("SELECT state,outcome FROM ownio.runtime_recovery_incidents WHERE id=%s",(incident["id"],)).fetchone()==("resolved","automatic_recovered")
        print("PASS real WSS coordination and durable single automatic recovery after five-second delay")

        # A second crash from a different process identity must suppress an
        # automatic cycle until a real manual health/inventory observation.
        def recover_state(rid, state):
            with connect("test_worker") as db:
                return db.execute("SELECT state FROM ownio.runtime_recovery_incidents WHERE id=%s",(rid,)).fetchone()==(state,)
        adapter.supervisor.identity+=1
        adapter.supervisor.status="crashed"; runtime.fail=True
        manual=asyncio.run(recovery.detect())
        assert manual["state"]=="suppressed"
        until(lambda:recover_state(manual["id"],"suppressed"))
        post("incident-resolve",owner,403,id=manual["id"],confirmed=True)
        post("incident-resolve",developer,403,id=manual["id"],confirmed=True)
        assert adapter.supervisor.restarts==1
        # Failed manual observation cannot dismiss incident.
        post("incident-resolve",person,id=manual["id"],confirmed=True)
        time.sleep(1)
        assert recover_state(manual["id"],"suppressed") and adapter.gate.recovery_block
        # The failed local observation never sends a final frame, grant is
        # bounded; reconnect clears obsolete grant rather than waiting 30s.
        hub.fence(sid); t.join(10); assert not t.is_alive()
        t=threading.Thread(target=remote,daemon=True); t.start()
        until(lambda:hub.sessions.get(sid) and hub.sessions[sid].fresh())
        adapter.supervisor.status="running"; runtime.fail=False
        post("incident-resolve",person,id=manual["id"],confirmed=True)
        until(lambda:recovery.read()["state"]=="resolved")
        assert recover_state(manual["id"],"resolved") and recovery.read()["outcome"]=="manual_recovered"
        assert adapter.supervisor.restarts==1 and not adapter.gate.recovery_block
        # A new crash after a genuine manual reset attempts once, then fails.
        adapter.supervisor.identity+=1
        adapter.supervisor.status="crashed"; adapter.supervisor.fail_restart=True; runtime.fail=True
        critical=asyncio.run(recovery.detect())
        assert critical["state"]=="waiting"
        until(lambda:recover_state(critical["id"],"critical"),seconds=25)
        assert adapter.supervisor.restarts==2 and recovery.read()["state"]=="critical"
        hub.fence(sid); t.join(10); assert not t.is_alive()
        t=threading.Thread(target=remote,daemon=True); t.start()
        until(lambda:hub.sessions.get(sid) and hub.sessions[sid].fresh())
        assert any(r["id"]==critical["id"] and r["state"]=="critical"
                   for r in post("distributed-snapshot",person)["incidents"])
        assert not post("distributed-snapshot",developer)["incidents"]
        adapter.supervisor.status="running"; adapter.supervisor.fail_restart=False; runtime.fail=False
        post("incident-resolve",person,id=critical["id"],confirmed=True)
        until(lambda:recovery.read()["state"]=="resolved")
        assert recover_state(critical["id"],"resolved") and recovery.read()["outcome"]=="manual_recovered"
        assert adapter.supervisor.restarts==2 and not adapter.gate.recovery_block
        print("PASS suppressed and failed-restart critical incident manual resolution over WSS, reconnect persistence and wrong-actor denial")
        until(lambda: hub.sessions.get(sid) and hub.sessions[sid].idle and hub.sessions[sid].configs,seconds=25)
        api=post("key-create",developer,label="Synthetic cancellation")["secret"]
        runtime.delay=10
        response=[]
        def infer():
            response.append(client.post("/v1/chat/completions",headers={"Authorization":"Bearer "+api},
                json={"model":alias,"messages":[{"role":"user","content":"synthetic"}],"stream":False}).status_code)
        generation=threading.Thread(target=infer,daemon=True); generation.start()
        job=until(lambda:adapter.gate.job)
        cancel={**body,"id":str(uuid4()),"operation":"inference.cancel","job":job}
        post("operation-submit",person,**cancel)
        cancelled=until(lambda:next((r for r in post("operation-list",person) if r["id"]==cancel["id"] and r["ended_at"]),None))
        generation.join(10)
        assert cancelled["state"]=="succeeded" and response==[499]
        with connect("test_worker") as db:
            assert db.execute("SELECT outcome FROM ownio.requests WHERE id=%s",(job,)).fetchone()==("cancelled",)
        runtime.delay=0
        print("PASS targeted inference cancel with actual terminal settlement, independent of management result")

        # Fault injection at the real durable SQL and WSS boundaries. The
        # adapter's side-effect counter is independent of Central receipts.
        import json
        from central.management_wire import Outcome
        from connector.remote_management import RemoteLink
        from gateway.state import atomic
        from central.managed import operations as operations_module

        def status(ident):
            return next(r for r in post("operation-list",person) if r["id"]==ident)
        def settle_uncertain(ident, count):
            until(lambda:status(ident)["state"]=="uncertain")
            assert status(ident)["ended_at"] is None and adapter.count==count
            assert hub.operations.intent_paths(UUID(ident))[1].is_file()
            post("operation-reconcile",person,id=ident,confirmed=True)
            until(lambda:status(ident)["ended_at"])
            assert status(ident)["state"]=="failed" and adapter.count==count

        count=adapter.count
        lost={**body,"id":str(uuid4())}
        armed=threading.Event()
        dropped=threading.Event()
        actual_step=hub.operations.step
        peer=hub.sessions[sid]
        actual_send=peer.ws.send
        def arm_after_claim(op, step, *args):
            result=actual_step(op,step,*args)
            if op.id==lost["id"] and step=="execute":
                armed.set()
            return result
        async def drop_claim_reply(raw):
            data=json.loads(raw)
            if (armed.is_set() and not dropped.is_set() and data.get("type")=="management.authority_reply"
                    and data.get("id")==lost["id"] and data.get("allowed")):
                dropped.set()
                return
            await actual_send(raw)
        with patch.object(hub.operations,"step",side_effect=arm_after_claim), patch.object(peer.ws,"send",side_effect=drop_claim_reply):
            post("operation-submit",person,**lost)
            until(dropped.is_set)
            until(lambda:status(lost["id"])["state"]=="uncertain")
        settle_uncertain(lost["id"],count)
        assert post("operation-submit",person,**lost)["state"]=="failed"

        interrupted={**body,"id":str(uuid4())}
        def interrupt_execute(op, step, *args):
            if op.id==interrupted["id"] and step=="execute":
                raise OSError("synthetic loss between acknowledged and execution claim")
            return actual_step(op,step,*args)
        with patch.object(hub.operations,"step",side_effect=interrupt_execute):
            post("operation-submit",person,**interrupted)
            until(lambda:status(interrupted["id"])["state"]=="uncertain")
        settle_uncertain(interrupted["id"],count)
        print("PASS lost execution-authority acknowledgement and interrupted SQL claim never repeat side effects")

        # Pause policy after SQL execution claim but before local effect.
        during={**body,"id":str(uuid4())}
        armed.clear(); dropped.clear(); proceed=threading.Event()
        def arm_maintenance(op,step,*args):
            result=actual_step(op,step,*args)
            if op.id==during["id"] and step=="execute": armed.set()
            return result
        async def hold_claim_reply(raw):
            data=json.loads(raw)
            if armed.is_set() and not dropped.is_set() and data.get("type")=="management.authority_reply" and data.get("id")==during["id"]:
                dropped.set()
                await asyncio.to_thread(proceed.wait,3)
            await actual_send(raw)
        with patch.object(hub.operations,"step",side_effect=arm_maintenance),patch.object(peer.ws,"send",side_effect=hold_claim_reply):
            post("operation-submit",person,**during)
            until(dropped.is_set)
            post("maintenance",owner,confirmed=True,mode="shared_maintenance")
            proceed.set()
            until(lambda:status(during["id"])["state"] in ("failed","uncertain"))
        assert adapter.count==count
        post("maintenance",owner,confirmed=True,mode="normal")
        if status(during["id"])["state"]=="uncertain":
            settle_uncertain(during["id"],count)
        print("PASS maintenance transition between database claim and local effect prevents execution")

        # Lose a successful local outcome before Central receives it, then
        # destroy the real disposable PG leadership session. Expire only the
        # readiness lease in the fixture, modelling its normal 30s timeout.
        lost_result={**body,"id":str(uuid4())}
        frames=[]
        actual_emit=RemoteLink.emit
        async def drop_outcome(link,frame):
            if isinstance(frame,Outcome) and frame.id==lost_result["id"]:
                frames.append(frame)
                return
            await actual_emit(link,frame)
        with patch.object(RemoteLink,"emit",drop_outcome):
            post("operation-submit",person,**lost_result)
            until(lambda:frames)
        assert frames[0].state=="succeeded" and adapter.count==count+1
        assert status(lost_result["id"])["state"]=="executing"
        # A rejected competing SQL submission must not allocate a file.
        rejected={**body,"id":str(uuid4())}
        result=client.post("/account/operation-submit",json=rejected,
                           headers={"Authorization":"Bearer "+person})
        assert result.status_code in (403,409)
        assert not any(p.exists() for p in hub.operations.intent_paths(UUID(rejected["id"])))
        old_leader=store.identity
        hub.fence(sid); t.join(10); assert not t.is_alive()
        with connect() as db:
            assert db.execute("SELECT pg_terminate_backend(%s)",(old_leader[0],)).fetchone()==(True,)
            db.execute("UPDATE ownio.servers SET ready_until=clock_timestamp()-interval '1 second' WHERE id=%s",(sid,))
        until(lambda:store.identity is not old_leader and hub.control.online and hub.operations.initialized,seconds=40)
        until(lambda:status(lost_result["id"])["state"]=="uncertain")
        assert adapter.count==count+1
        # Rejected offline submissions and old orphan writes consume no slot.
        before=set(root.glob("management-intent-*"))
        for _ in range(4):
            post("operation-submit",person,503,**{**body,"id":str(uuid4())})
        assert set(root.glob("management-intent-*"))==before
        orphan=uuid4()
        paths=hub.operations.intent_paths(orphan)
        atomic(paths[0],b"0"*64); atomic(paths[1],b"{}")
        with patch.object(operations_module,"TERMINAL_RETAIN",2),patch.object(operations_module,"INTENT_LIMIT",4):
            hub.operations.cleanup()
            assert not any(p.exists() for p in paths)
            assert all(p.exists() for p in hub.operations.intent_paths(UUID(lost_result["id"])))
            assert len(list(root.glob("management-intent-*")))<=3
            post("operation-submit",person,409,**body)
            assert post("operation-status",person,id=body["id"])["state"]=="succeeded"
            post("operation-status",owner,403,id=body["id"])
        assert adapter.count==count+1

        links=[]
        original_reader=RemoteLink.reader
        async def capture_reader(link):
            links.append((link,asyncio.get_running_loop()))
            await original_reader(link)
        with patch.object(RemoteLink,"reader",capture_reader):
            t=threading.Thread(target=remote,daemon=True); t.start()
            until(lambda:links and hub.sessions.get(sid) and hub.sessions[sid].fresh())
        link,loop=links[0]
        fresh_peer=hub.sessions[sid]
        # A duplicate terminal report on a replacement session has no grant.
        late=frames[0].model_copy(update={"session":link.session})
        asyncio.run_coroutine_threadsafe(link.emit(late),loop).result(5)
        time.sleep(.3)
        assert status(lost_result["id"])["state"]=="uncertain" and hub.sessions.get(sid) is fresh_peer
        settle_uncertain(lost_result["id"],count+1)
        asyncio.run_coroutine_threadsafe(link.emit(late),loop).result(5)
        time.sleep(.3)
        assert status(lost_result["id"])["state"]=="failed" and hub.sessions.get(sid) is fresh_peer
        print("PASS actual PostgreSQL leadership replacement, Connector reconnect, late outcome rejection, retired ID dedup and bounded intent reclamation")
        assert not post("operation-list", owner) and not post("operation-list", developer)
        snap = post("distributed-snapshot", person)
        assert any(r["id"] == body["id"] for r in snap["operations"])
        assert not post("distributed-snapshot", developer)["operations"]
        post("maintenance", developer, 403, mode="shared_maintenance", registration=True, paused=False, confirmed=True)
        post("maintenance", owner, mode="shared_maintenance", registration=True, paused=False, confirmed=True)
        assert post("distributed-snapshot", person)["maintenance"]["operating_mode"] == "shared_maintenance"
        ownkey=post("key-create",person,label="Synthetic personal maintenance")["secret"]
        request={"model":alias,"messages":[{"role":"user","content":"synthetic"}],"stream":False}
        assert client.post("/v1/chat/completions",json=request,headers={"Authorization":"Bearer "+api}).status_code==503
        assert client.post("/v1/chat/completions",json=request,headers={"Authorization":"Bearer "+ownkey,
            "X-Ownio-Server":str(sid)}).status_code==200
        post("maintenance",owner,confirmed=True,mode="platform_maintenance")
        assert client.post("/v1/chat/completions",json=request,headers={"Authorization":"Bearer "+ownkey,
            "X-Ownio-Server":str(sid)}).status_code==503
        post("maintenance", owner, mode="normal", registration=True, paused=False, confirmed=True)
        print("PASS actual shared maintenance preserves personal route on Shared machine; platform maintenance blocks both")
        rid = str(uuid4())
        post("restriction-activate", owner, id=rid, scope="platform", server=None, kind="registration_lockdown", confirmed=True)
        post("restriction-release", owner, 403, id=rid, confirmed=True)
        assert any(r["id"] == rid for r in post("distributed-snapshot", owner)["restrictions"])
        post("restriction-health", developer, 403, id=rid)
        post("restriction-health", owner, id=rid)
        post("restriction-release", owner, id=rid, confirmed=True)
        assert not any(r["id"] == rid for r in post("distributed-snapshot", owner)["restrictions"])
        pause_id,lock_id=str(uuid4()),str(uuid4())
        post("restriction-activate",owner,id=pause_id,scope="platform",server=None,kind="scheduling_pause",confirmed=True)
        post("restriction-activate",owner,id=lock_id,scope="platform",server=None,kind="api_lockdown",confirmed=True)
        post("restriction-health",owner,id=pause_id)
        with connect() as db:
            # Advance the fixture evidence clock only; SQL freshness guard
            # must independently reject evidence >=30s old.
            db.execute("UPDATE ownio.emergency_restrictions SET health_verified_at=clock_timestamp()-interval '31 seconds' WHERE id=%s",(pause_id,))
        post("restriction-release",owner,403,id=pause_id,confirmed=True)
        post("restriction-health",owner,id=pause_id)
        post("restriction-release",owner,id=pause_id,confirmed=True)
        post("maintenance",owner,confirmed=True,mode="normal",paused=False)
        assert client.get("/v1/models",headers={"Authorization":"Bearer "+api}).status_code==503
        assert any(r["id"]==lock_id for r in post("distributed-snapshot",owner)["restrictions"])
        post("restriction-health",owner,id=lock_id)
        post("restriction-release",owner,id=lock_id,confirmed=True)
        assert client.get("/v1/models",headers={"Authorization":"Bearer "+api}).status_code==200
        print("PASS overlapping platform restrictions, stale health rejection and release cannot bypass remaining API restriction")
        eid=str(uuid4())
        post("emergency-submit",developer,403,id=eid,scope="platform",server=None,kind="cancel_queued",restriction=None,confirmed=True)
        post("emergency-submit",owner,id=eid,scope="platform",server=None,kind="cancel_queued",restriction=None,confirmed=True)
        command=until(lambda: (r if (r:=post("emergency-status",owner,id=eid))["ended_at"] else None))
        assert command["state"] == "succeeded" and not command["targets"]
        post("emergency-status",person,403,id=eid)

        # Actual request completes between durable emergency target snapshot
        # and dispatch: report completed, never relabel it cancelled.
        runtime.delay=2
        response.clear()
        generation=threading.Thread(target=infer,daemon=True); generation.start()
        finishing_job=until(lambda:adapter.gate.job)
        race_id=str(uuid4())
        actual_execute=hub.emergency.execute
        allow_dispatch=threading.Event()
        async def wait_dispatch(rid,v):
            await asyncio.to_thread(allow_dispatch.wait,6)
            await actual_execute(rid,v)
        with patch.object(hub.emergency,"execute",side_effect=wait_dispatch):
            post("emergency-submit",owner,id=race_id,scope="platform",server=None,kind="cancel_active",restriction=None,confirmed=True)
            generation.join(8); assert response==[200]
            allow_dispatch.set()
            command=until(lambda:r if (r:=post("emergency-status",owner,id=race_id))["ended_at"] else None)
        assert command["state"]=="succeeded" and command["targets"]==[
            {"id":finishing_job,"outcome":"completed","settled":True}]
        # A genuine active cancellation follows the gateway's existing
        # settlement/quarantine path. Only the snapshotted job is targeted.
        # Use separate Owner key to avoid the developer's shared RPM cap.
        active_key=post("key-create",owner,label="Synthetic emergency cancellation")["secret"]
        runtime.delay=10
        active_response=[]
        def active_infer():
            try:
                active_response.append(client.post("/v1/chat/completions",headers={"Authorization":"Bearer "+active_key},
                     json={"model":alias,"messages":[{"role":"user","content":"synthetic"}],"stream":False}).status_code)
            except Exception as exc:
                active_response.append(type(exc).__name__)
        until(lambda:hub.sessions.get(sid) and hub.sessions[sid].idle)
        generation=threading.Thread(target=active_infer,daemon=True); generation.start()
        active_job=until(lambda:adapter.gate.job)
        active_ids=[str(uuid4()),str(uuid4())]
        active_task=hub.queue.tasks[UUID(active_job)]
        allow_dispatch.clear()
        with patch.object(hub.emergency,"execute",side_effect=wait_dispatch):
            for active_id in active_ids:
                post("emergency-submit",owner,id=active_id,scope="platform",server=None,kind="cancel_active",restriction=None,confirmed=True)
            allow_dispatch.set()
            for active_id in active_ids:
                command=until(lambda:r if (r:=post("emergency-status",owner,id=active_id))["ended_at"] else None)
                assert command["state"]=="succeeded" and command["targets"]==[
                    {"id":active_job,"outcome":"cancelled","settled":True}]
        generation.join(10)
        assert active_task.cancelling()==1
        with connect("test_worker") as db:
            assert db.execute("SELECT outcome FROM ownio.requests WHERE id=%s",(active_job,)).fetchone()==("cancelled",)
        t.join(10); assert not t.is_alive() and adapter.gate.idle()
        assert hub.ledger.quarantined(sid.hex)
        # Verified cessation is the mocked task having actually ended;
        # exercise the existing recovery helper only on this disposable root.
        from central.recovery import recover
        recover(root,sid.hex); hub.ledger.load()
        runtime.delay=0
        t=threading.Thread(target=remote,daemon=True); t.start()
        until(lambda:hub.sessions.get(sid) and hub.sessions[sid].fresh())
        print("PASS emergency active-target race reports completed vs cancelled and preserves interrupted-job quarantine")

        # Subscription is a current scoped projection, and revocation resets it.
        from central.managed.live import Streams
        class Request:
            async def is_disconnected(self): return False
        stream_token=login("contributor1")
        async def stream_check():
            streams=Streams()
            response=await streams.response(hub,stream_token,Request())
            iterator=response.body_iterator
            first=await anext(iterator)
            assert "event: snapshot" in first and body["id"] in first
            await asyncio.to_thread(post,"maintenance",owner,confirmed=True,registration=False)
            second=await anext(iterator)
            assert "event: update" in second and '"registration":false' in second
            await asyncio.to_thread(post,"maintenance",owner,confirmed=True,registration=True)
            await asyncio.to_thread(post,"logout",stream_token)
            second=await anext(iterator)
            assert second=="event: reset\ndata: {}\n\n"
            await iterator.aclose()
            assert streams.active==0
        asyncio.run(stream_check())

        if os.environ.get("OWNIO_CHROMIUM"):
            import runpy
            exercise=runpy.run_path(str(ROOT/"scripts/phase07-distributed-browser.py"))["exercise"]
            exercise(app,hub,post,pw,owner,person,other,str(sid),body["id"])
            deletion_id,_=user("deletionui")
            console_exercise=runpy.run_path(str(ROOT/"scripts/phase07-consoles-browser.py"))["exercise"]
            console_exercise(app,hub,post,pw,owner,person,other,str(sid),deletion_id)
            hub.fence(sid); t.join(10)
            registry("reconcile")
            t=threading.Thread(target=remote,daemon=True); t.start()
            until(lambda:hub.sessions.get(sid) and hub.sessions[sid].fresh())
        else:
            print("NOT RUN Chromium SSE (set OWNIO_CHROMIUM to an installed executable)")

        # An independent contributor runtime stop requires the durable matching
        # restriction, current epoch and a fresh Connector. No host service.
        stop_restriction=str(uuid4())
        post("restriction-activate",person,id=stop_restriction,scope="contributor_server",server=str(sid),kind="runtime_stop",confirmed=True)
        t.join(10)
        registry("reconcile")
        t=threading.Thread(target=remote,daemon=True); t.start()
        until(lambda: hub.sessions.get(sid) and hub.sessions[sid].fresh())
        cmd=str(uuid4())
        post("emergency-submit",person,id=cmd,scope="contributor_server",server=str(sid),kind="runtime_stop",restriction=stop_restriction,confirmed=True)
        stopped=until(lambda:(r if (r:=post("emergency-status",person,id=cmd))["ended_at"] else None),seconds=30)
        assert stopped["state"]=="succeeded" and adapter.supervisor.status=="stopped"
        assert any(r["id"]==stop_restriction for r in post("distributed-snapshot",person)["restrictions"])
        print("PASS independently verified emergency stop and scoped live snapshot reset")
        print("PASS negotiated management, seven routine operations with mock adapter, unknown digest download, deduplication, own scope, maintenance, verified restriction release and no-target emergency")
        hub.fence(sid)
        t.join(10)
