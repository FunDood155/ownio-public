"""Task 019 focused browser fixture; run only through guarded shell."""
import os
import sys
import secrets
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import psycopg
from psycopg.conninfo import make_conninfo
from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from central.config import provision, server_tls
from central.managed.identity import verify_v3
from central.managed.registry import PolicyStore
from central.managed.fleet import PolicyHub, Setup
from central.managed.service import HASH, digest
from gateway.main import create_app


def url(name):
    return make_conninfo(host="127.0.0.1",port=56309,dbname="ownio_policy_test",user=name)

with psycopg.connect(url("agent"),autocommit=True) as db:
    data=os.environ["OWNIO_V3_TEST_DATA"]
    assert data.startswith("/tmp/ownio-v3.") and data.endswith("/data")
    assert db.execute("SHOW data_directory").fetchone()==(data,)
    assert db.execute("SELECT current_database(),inet_server_addr()::text,to_regnamespace('ownio') IS NULL").fetchone()==("ownio_policy_test","127.0.0.1/32",True)
    for f in sorted((ROOT/"central/managed/migrations").glob("00[1234567]*.sql")):
        with db.transaction(): db.execute(f.read_text())
    verify_v3(db)
    for name in ("runtime","auth","worker","registry","bootstrap","cleanup"):
        role="ownio_runtime" if name=="runtime" else "ownio_v3_"+name
        db.execute(f"CREATE ROLE test_{name} LOGIN INHERIT")
        db.execute(f"GRANT {role} TO test_{name}")
print("PASS exact V7 schema and restricted disposable roles")
# Verify application table stays inaccessible to runtime.
with psycopg.connect(url("test_runtime"),autocommit=True) as db:
    assert db.execute("SELECT has_table_privilege(current_user,'ownio.applications','SELECT')").fetchone()==(False,)
    assert db.execute("SELECT has_column_privilege(current_user,'ownio.applications','status','SELECT')").fetchone()==(False,)
    assert db.execute("SELECT has_function_privilege(current_user,'ownio.v3_applications(text,integer,integer)','EXECUTE')").fetchone()==(True,)
print("PASS scoped application read without direct status/table SELECT")
pw=secrets.token_urlsafe(24)
with psycopg.connect(url("test_bootstrap"),autocommit=True) as db:
    db.execute("SELECT ownio.v3_register('ow','Owner',%s,true)",(HASH.hash(pw),))
with TemporaryDirectory() as tmp:
    root=Path(tmp); provision(root,"127.0.0.1",56319)
    store=PolicyStore(*(url("test_"+n) for n in ("runtime","auth","worker","registry","cleanup")))
    hub=PolicyHub(root,"127.0.0.1",0,server_tls(root),store,max_servers=3)
    assert (ROOT/"frontend/dist/index.html").is_file()
    app=create_app(root,remote=hub,capacity=2)
    with TestClient(app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50101)) as client:
        def post(op,token=None,expected=200,**body):
            r=client.post("/account/"+op,json=body,headers={"Authorization":"Bearer "+token} if token else {})
            assert r.status_code==expected,(op,r.status_code,expected)
            return r.json()
        def login(name):return post("login",username=name,password=pw)["session"]
        owner=login("ow")
        def user(name):
            post("register",username=name,display_name=name,password=pw,confirmation=pw)
            id=next(r["id"] for r in post("accounts",owner) if r["username"]==name)
            post("review",owner,id=id,status="active")
            return id,login(name)
        uid,person=user("contributor1");admin,dev=user("developer1");deletion,_=user("deletionui")
        assert post("my-application",person)=={"status":"none","updated":None}
        post("my-application",person,400,id=admin)
        post("applications",person,403)
        post("apply",person);post("applications",person,403)
        assert post("my-application",person)["status"]=="pending"
        post("contribution",owner,id=uid,approve=False,decision="reject")
        assert post("my-application",login("contributor1"))["status"]=="rejected"
        post("apply",person)
        post("contribution",owner,id=uid,approve=True)
        assert post("my-application",login("contributor1"))["status"]=="approved"
        assert post("my-application",dev)=={"status":"none","updated":None}
        print("PASS 007 own application none/pending/rejected/reapplication/approved across login, target/list denial")
        issued=post("enroll-issue",person,label="Synthetic hardware")
        assert issued["expires_at"]
        consumed=hub.consume(digest(issued["token"]),Setup(hardware=str(uuid4()),specs=dict(os="Linux",cpu="Synthetic",ram_mib=4096,connector_version="3"),models=[]))
        sid=consumed["server"]
        post("enroll-review",owner,id=issued["id"],approve=True)
        post("registry",person,server=sid,operation="provision")
        post("server-preference",person,server=sid,mode="shared",desired="enabled",local_opt_in=True)
        post("registry",person,server=sid,operation="reconcile")
        post("shared-control",owner,server=sid,desired="disabled")
        post("shared-control",dev,403,server=sid,desired="enabled")
        post("server-preference",person,server=sid,mode="shared",desired="disabled",local_opt_in=False)
        post("shared-control",owner,403,server=sid,desired="enabled")
        post("server-preference",person,server=sid,mode="private",desired="disabled",local_opt_in=True)
        post("shared-control",owner,403,server=sid,desired="enabled")
        post("server-preference",person,server=sid,mode="shared",desired="disabled",local_opt_in=True)
        # A pending registry intent cannot be cleared by shared restoration.
        with psycopg.connect(url("test_runtime"),autocommit=True) as db:
            db.execute("SELECT ownio.v3_registry_request(%s,%s,'rotate')",(digest(person),sid))
        post("shared-control",owner,403,server=sid,desired="enabled")
        post("registry",person,server=sid,operation="reconcile")
        post("maintenance",owner,confirmed=True,mode="shared_maintenance")
        post("shared-control",owner,403,server=sid,desired="enabled")
        post("maintenance",owner,confirmed=True,mode="normal")
        res=str(uuid4())
        post("restriction-activate",owner,id=res,scope="platform",server=None,kind="scheduling_pause",confirmed=True)
        post("shared-control",owner,403,server=sid,desired="enabled")
        assert any(r["id"]==res for r in post("distributed-snapshot",owner)["restrictions"])
        post("restriction-health",owner,id=res)
        post("restriction-release",owner,id=res,confirmed=True)
        post("admin",owner,id=admin,enabled=True,permissions=["servers.control_shared","quotas.view","requests.view_global"])
        dev=login("developer1")
        post("admin",owner,id=uid,enabled=True,permissions=[])
        person=login("contributor1")
        post("shared-control",dev,403,server=sid,desired="enabled")
        post("quota-usage",dev,403,id=uid)
        post("admin",owner,id=uid,enabled=False,permissions=[])
        person=login("contributor1")
        before=hub.registry.machine(sid)["authorization_epoch"]
        post("shared-control",dev,server=sid,desired="enabled")
        m=hub.registry.machine(sid)
        assert m["authorization_epoch"]==before+1 and m["state"]=="disabled" and m["provisioning_state"]=="reconciling"
        with psycopg.connect(url("agent"),autocommit=True) as db:
            assert db.execute("SELECT pre_reconciliation_state,locally_authorized,ready_until FROM ownio.servers WHERE id=%s",(sid,)).fetchone()==("enabled",True,None)
        print("PASS 007 delegated restore fenced; private, opt-out, peers, unauthorized, maintenance, persistent restriction denial")
        c=post("model-create",person,personal=True,alias="synthetic-private",artifact_digest="sha256:"+"a"*64,runtime_tag="synthetic:1",model_version="1",quantization="Q4",parameter_count=1000000,supports_thinking=False,context_limit=512,output_limit=128,license_identifier="Synthetic",license_reference="https://example.invalid",capabilities=["chat"])["id"]
        review=post("model-submit",person,id=c)["id"]
        assert next(r for r in post("model-reviews",owner) if r["id"]==review)["configuration"]["artifact_digest"]=="sha256:"+"a"*64
        assert not post("model-reviews",dev)
        assert not any(r["id"]==c for r in post("configurations",owner))
        print("PASS submitted configuration metadata visible only to authorized review actors")
        # Exercise real restricted admission, dispatch and settlement using synthetic
        # connector evidence. The distributed fixture separately uses real mock WSS.
        g=post("model-create",owner,personal=False,alias="synthetic-shared",artifact_digest="sha256:"+"b"*64,runtime_tag="synthetic:2",model_version="1",quantization="Q4",parameter_count=1000000,supports_thinking=False,context_limit=512,output_limit=128,license_identifier="Synthetic",license_reference="https://example.invalid",capabilities=["chat"])["id"]
        post("model-review",owner,id=g,decision="approved")
        post("model-policy",person,server=sid,configuration=g,personal=True,shared=True)
        post("model-policy",person,server=sid,configuration=c,personal=True,shared=False)
        post("registry",person,server=sid,operation="reconcile")
        m=hub.registry.machine(sid)
        with psycopg.connect(url("test_worker"),autocommit=True) as db:
            db.execute("SELECT ownio.v3_ready(%s,%s,%s,%s,%s::uuid[],%s)",(sid,m["credential_generation"],m["authorization_epoch"],m["binding"],[g,c],digest("synthetic readiness")))
        def request(token,config,route,measured):
            rid=uuid4()
            with psycopg.connect(url("test_runtime"),autocommit=True) as db:
                scope=db.execute("SELECT ownio.v3_admit(%s,'playground',%s,%s,%s,%s)",(digest(token),rid,config,route,sid if route=="personal" else None)).fetchone()[0]
                assert scope==("personal_exempt" if route=="personal" else "standard")
            with psycopg.connect(url("test_worker"),autocommit=True) as db:
                db.execute("SELECT ownio.v3_dispatch(%s,%s,%s,%s)",(rid,sid,m["credential_generation"],m["authorization_epoch"]))
                if measured:
                    db.execute("SELECT ownio.v3_settle(%s,'completed',7,2,'measured',200,NULL,'stop',1.0,0.5)",(rid,))
                else:
                    db.execute("SELECT ownio.v3_settle(%s,'failed',NULL,NULL,'conservative',503,'runtime_error',NULL,1.0,NULL)",(rid,))
            return str(rid)
        # Developer must not be an Admin target when delegated; Owner can inspect.
        shared=request(dev,g,"shared",True)
        unknown=request(dev,g,"shared",False)
        private=request(person,c,"personal",True)
        q=post("quota-usage",owner,id=admin)
        own=post("usage",dev)
        assert all(q[k]==own[k] for k in ("rpm_used","shared_rpm","daily_used","charged_tokens","daily_limit","token_limit","key_limit"))
        assert q["daily_used"]==2 and q["charged_tokens"]==5129 and q["measured_tokens"]==9 and q["measured_samples"]==1
        ex=post("quota-usage",dev,id=uid)
        assert ex["personal_exempt"] and ex["exempt_requests"]==1 and ex["exempt_measured_tokens"]==9 and ex["daily_used"]==0
        post("quota-usage",person,403,id=admin)
        post("quota-usage",dev,403,id=admin)
        owner_id=post("me",owner)["id"]
        post("quota-usage",dev,403,id=owner_id)
        owner_usage=post("quota-usage",owner,id=owner_id)
        assert owner_usage["owner_exempt"] and owner_usage["daily_limit"] is None and owner_usage["token_limit"] is None
        post("global-history",person,403)
        owner_rows=post("global-history",owner)["items"]
        by_id={r["id"]:r for r in owner_rows}
        assert by_id[shared]["measured_tokens"]==9 and by_id[shared]["charged"]==9
        assert by_id[unknown]["measured_tokens"] is None and by_id[unknown]["charged"]==5120 and private not in by_id
        first=owner_rows[0]
        older=post("global-history",owner,cursor=first["admitted"]+"|"+first["id"])["items"]
        assert first["id"] not in {r["id"] for r in older} and len(older)==len(owner_rows)-1
        assert {r["id"] for r in post("global-history",dev)["items"]}==set(by_id)
        with psycopg.connect(url("test_runtime"),autocommit=True) as db:
            db.execute("SET TIME ZONE 'Pacific/Honolulu'")
            raw=db.execute("SELECT ownio.v3_quota_usage(%s,%s)",(digest(owner),admin)).fetchone()[0]
            assert raw["daily_used"]==q["daily_used"] and raw["charged_tokens"]==q["charged_tokens"]
        # Produce a bounded second page using actual V7 admission/settlement.
        # The override is explicitly authorized and confined to this fixture.
        post("quota",owner,id=admin,rpm=60,daily=1000,tokens=1000000,keys=5)
        for _ in range(50): request(dev,g,"shared",True)
        page=post("global-history",owner)
        assert len(page["items"])==50 and page["next"]
        older=post("global-history",owner,cursor=page["next"])
        assert len(older["items"])==2 and older["next"] is None
        assert {r["id"] for r in older["items"]}=={shared,unknown}
        post("admin",owner,id=admin,enabled=False,permissions=[])
        dev=login("developer1")
        print("PASS 007 real restricted settlement, UTC quota parity, measured/unknown/exempt counts, peer denial and global pagination/private isolation")
        # Verify the extra notification route cannot act across accounts.
        notice=next(r for r in post("distributed-snapshot",person)["notifications"] if not r["read_at"])
        post("notification-read",dev,403,id=notice["id"])
        runpy.run_path(str(ROOT/"scripts/phase07-consoles-browser.py"))["exercise"](app,hub,post,pw,owner,person,admin,sid,deletion)
        post("server-preference",person,server=sid,mode="private",desired="enabled",local_opt_in=True)
        post("inventory",owner,403,server=sid)
        assert not post("global-history",owner)["items"]
        assert not post("distributed-snapshot",owner)["global_requests"]
        private=next(r for r in post("servers",owner) if r["id"]==sid)
        assert not {"account","state","approval_state","provisioning_state","ready_until"}&private.keys()
        spectator=next(r for r in post("distributed-snapshot",owner)["fleet"] if r["id"]==sid)
        assert spectator["sharing_mode"]=="private" and spectator["own"] is False and not {"resources","inventory","runtime_status","capacity"}&spectator.keys()
        print("PASS read-only private spectator, direct inventory denial and restricted fields")
