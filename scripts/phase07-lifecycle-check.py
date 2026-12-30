"""Exact V7 lifecycle integration using synthetic accounts and loopback only."""
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import psycopg
from psycopg.types.json import Jsonb
from psycopg.conninfo import make_conninfo
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from central.config import provision, server_tls
from central.managed.identity import verify_v3
from central.managed.registry import PolicyStore
from central.managed.fleet import PolicyHub, Setup
from central.managed.service import HASH, digest
from central.managed.maintenance import Maintenance
from gateway.main import create_app
from gateway.keys import Fault

case=sys.argv[1]
assert case in ("fresh","populated")
pw="Synthetic-Lifecycle-123"
h=HASH.hash(pw)
roles=("runtime","auth","worker","registry","cleanup","bootstrap")
def url(name):
    return make_conninfo(host="127.0.0.1",port=56311,dbname="ownio_lifecycle_test",user=name)
def conn(name="agent"):
    db=psycopg.connect(url(name),autocommit=True)
    assert db.execute("SELECT current_database(),inet_server_addr()::text").fetchone()==("ownio_lifecycle_test","127.0.0.1/32")
    if name=="agent":
        assert db.execute("SHOW data_directory").fetchone()==(os.environ["OWNIO_V3_TEST_DATA"],)
    return db
def scalar(db,query,args=()):
    return db.execute(query,args).fetchone()[0]
oldid, oldkey, oldreq=uuid4(),uuid4(),uuid4()
with conn() as db:
    assert scalar(db,"SELECT to_regnamespace('ownio') IS NULL")
    for f in sorted((ROOT/"central/managed/migrations").glob("00[1234567]*.sql")):
        if case=="populated" and f.name.startswith("003"):
            db.execute("INSERT INTO ownio.accounts(id,username,display_name,password_hash,role,status) VALUES(%s,'historical','Historic',%s,'developer','active'),(%s,'ow','Owner',%s,'owner','active')",(oldid,h,uuid4(),h))
            db.execute("INSERT INTO ownio.credentials(id,account,label,verifier) VALUES(%s,%s,'legacy',%s)",(oldkey,oldid,digest("synthetic-legacy-key")))
            db.execute("""INSERT INTO ownio.requests(id,account,key_id,model,admitted,ended,outcome,charged,provenance,prompt_tokens,completion_tokens,timings)
                VALUES(%s,%s,%s,'historical-model',now()-interval '100 days',now()-interval '100 days','completed',15,'measured',10,5,%s)""",
                (oldreq,oldid,oldkey,Jsonb({"wall_s":4.0})))
        with db.transaction():
            db.execute(f.read_text())
    verify_v3(db)
    for n in roles:
        capability="ownio_runtime" if n=="runtime" else "ownio_v3_"+n
        db.execute(f"CREATE ROLE test_{n} LOGIN INHERIT")
        db.execute(f"GRANT {capability} TO test_{n}")
if case=="fresh":
    with conn("test_bootstrap") as db:
        db.execute("SELECT ownio.v3_register('ow','Owner',%s,true)",(h,))
for name in roles:
    with conn("test_"+name) as db:
        result=scalar(db,"SELECT has_function_privilege(current_user,'ownio.v3_retention(integer)','EXECUTE')")
        assert result==(name=="cleanup")
        assert not scalar(db,"SELECT has_table_privilege(current_user,'ownio.accounts','DELETE')")
print("PASS exact V7, fresh/populated schema, cleanup-only grants")

def store():
    return PolicyStore(*(url("test_"+n) for n in roles[:-1]))
with TemporaryDirectory() as tmp:
    root=Path(tmp)
    provision(root,"127.0.0.1",56321)
    # Suppress the timer only while manually driving deterministic test steps;
    # a later actual Central restart separately proves the timer invocation.
    async def parked(self,hub):
        import asyncio
        await asyncio.Event().wait()
    # Verify complete startup ACL checks reject an unexpected capability and a
    # direct table-column disclosure without altering the migration files.
    for grant,revoke in (
        ("GRANT EXECUTE ON FUNCTION ownio.v3_archive(integer) TO test_runtime","REVOKE EXECUTE ON FUNCTION ownio.v3_archive(integer) FROM test_runtime"),
        ("GRANT SELECT(username) ON ownio.accounts TO test_cleanup","REVOKE SELECT(username) ON ownio.accounts FROM test_cleanup")):
        with conn() as db: db.execute(grant)
        try:
            try: store().open()
            except Fault as e: assert e.code=="invalid_database_authority"
            else: raise AssertionError("Unauthorized startup succeeded")
        finally:
            with conn() as db: db.execute(revoke)
    print("PASS startup rejects unexpected function and column authority")
    st=store()
    hub=PolicyHub(root,"127.0.0.1",0,server_tls(root),st,max_servers=3)
    app=create_app(root,remote=hub,capacity=2)
    with patch.object(Maintenance,"loop",parked),TestClient(app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50101)) as c:
        def post(op,token=None,expected=200,**data):
            r=c.post("/account/"+op,json=data,headers={"Authorization":"Bearer "+token} if token else {})
            assert r.status_code==expected,(op,r.status_code,expected)
            return r if op=="export" else r.json()
        def login(name):
            return post("login",username=name,password=pw)["session"]
        owner=login("ow")
        def make_user(name):
            post("register",username=name,display_name=name,password=pw,confirmation=pw)
            ident=next(r["id"] for r in post("accounts",owner) if r["username"]==name)
            post("review",owner,id=ident,status="active")
            return ident,login(name)
        uid,user=make_user("reportuser")
        departed,departing=make_user("departing")
        key=post("key-create",user,label="Synthetic key")["id"]
        # Synthetic historical detail for actual restricted HTTP read/retention.
        # Use one database UTC anchor for the seed and reports. Subtracting
        # one second from "today" or day 89 at midnight can silently move rows
        # into the preceding calendar day and make the 90-day test flaky.
        with conn() as db:
            anchor=scalar(db,"SELECT clock_timestamp()").astimezone(UTC)
            for days,counts,charge,prov,wall in [(100,(3,4),7,"measured",2.0),(89,(5,6),11,"measured",6.0),(1,(None,None),5120,"conservative",None),(0,(2,3),5,"measured",4.0)]:
                ts=anchor-timedelta(days=days)
                db.execute("""INSERT INTO ownio.requests(id,account,key_id,model,source,admitted,ended,outcome,charged,provenance,prompt_tokens,completion_tokens,timings)
                    VALUES(%s,%s,%s,'historical-model','api',%s,%s,'completed',%s,%s,%s,%s,%s)""",
                    (uuid4(),uid,key,ts,ts,charge,prov,*counts,Jsonb({"wall_s":wall} if wall is not None else {})))
        now=anchor.date()
        as_of=(anchor+timedelta(microseconds=1)).isoformat()
        f=dict(period="custom",start=str(now-timedelta(days=110)),end=str(now),model="historical-model",source="api",key_id=key,outcome="completed",as_of=as_of)
        def assert_summary(result):
            t=result["totals"]
            assert (t["requests"],t["total_tokens"],t["charged"],t["measured_samples"],t["wall_samples"],t["avg_wall_s"])==(4,23,5143,3,3,4.0),t
        assert_summary(post("analytics",user,**f))
        post("requests",user,400,**f)
        detail=post("requests",user,period="90d",model="historical-model",as_of=as_of)
        assert len(detail["items"])==3
        item=detail["items"][-1]
        assert post("request",user,id=item["id"],admitted=item["admitted"])["id"]==item["id"]
        post("request",departing,404,id=item["id"],admitted=item["admitted"])
        post("request",user,404,id=item["id"],admitted=detail["items"][0]["admitted"])
        csv=post("export",user,period="90d",model="historical-model",as_of=as_of)
        assert len(csv.text.splitlines())==4 and "verifier" not in csv.text
        assert post("analytics",departing,**f)["totals"]["requests"]==0
        if case=="populated":
            legacy=login("historical")
            q=post("analytics",legacy,period="custom",start=str(now-timedelta(days=110)),end=str(now))
            assert q["totals"]["requests"]==1 and q["totals"]["charged"]==15
        # Actual restricted retention runs once per pass; redundant archive not needed.
        counts=hub.maintenance.retention()
        assert counts["archived"]==(2 if case=="populated" else 1)
        assert hub.maintenance.retention()["archived"]==0
        assert_summary(post("analytics",user,**f))
        assert post("usage",user)["used"]["daily"]==1
        print("PASS archive-aware UTC analytics, combined filters, measured/charged denominators, CSV and independent scope")
        # Notification paging and read ownership.
        with conn() as db:
            db.execute("""INSERT INTO ownio.notifications(account,event_type,event_number)
                SELECT %s,'quota.threshold',100000+i FROM generate_series(1,105)i""",(uid,))
        a=post("notification-page",user)
        assert len(a["items"])==50 and a["next"]
        b=post("notification-page",user,cursor=a["next"])
        assert len(b["items"])==50 and set(x["id"] for x in a["items"]).isdisjoint(x["id"] for x in b["items"])
        nid=a["items"][0]["id"]
        post("notification-read",departing,403,id=nid)
        post("notification-read",user,id=nid); post("notification-read",user,id=nid)
        assert any(n["id"]==nid and n["read_at"] for n in post("notification-page",user)["items"])
        print("PASS notification keyset pagination and idempotent account-bound read")
        # Ordinary contributor enrollment/provision with actual temporary registry.
        post("apply",departing);post("contribution",owner,id=departed,approve=True)
        issued=post("enroll-issue",departing,label="Synthetic retirement")
        consumed=hub.consume(digest(issued["token"]),Setup(hardware=str(uuid4()),specs=dict(os="Linux",cpu="Synthetic",ram_mib=4096,connector_version="3"),models=[]))
        sid=consumed["server"]
        post("enroll-review",owner,id=issued["id"],approve=True)
        post("registry",departing,server=sid,operation="provision")
        post("delete",departing,current=pw)
        post("me",departing,401)
        recovery=login("departing")
        post("recover",recovery)
        departing=login("departing")
        post("delete",departing,current=pw)
        assert not hub.maintenance.due()
        with conn() as db:
            db.execute("UPDATE ownio.accounts SET deletion_requested_at=now()-interval '361 hours',deletion_deadline=now()-interval '1 hour' WHERE id=%s",(departed,))
        row=next(r for r in hub.maintenance.due() if str(r["id"])==departed)
        post("login",expected=401,username="departing",password=pw)
        # Simulate lost registry result after durable disk removal: no physical
        # operation or real credential used, retry must observe absence.
        original=__import__("central.managed.registry",fromlist=["call"]).call
        def interrupted(db,sql,args=(),**kw):
            if "v3_registry_result" in sql:
                raise OSError("Synthetic interruption")
            return original(db,sql,args,**kw)
        with patch("central.managed.registry.call",side_effect=interrupted):
            assert hub.maintenance.account(row) is False
        assert not any(k.id==str(sid).replace("-","") for k in hub.registry.keys())
        with conn() as db:
            assert scalar(db,"SELECT count(*) FROM ownio.server_registry_operations WHERE server_id=%s AND operation='purge' AND ended_at IS NULL",(sid,))==1
        # Populate an additional fence between disk removal and result. The
        # stale intent must retire with independent observed-absence evidence;
        # a fresh purge proof must not replay removal.
        restriction=str(uuid4())
        post("restriction-activate",owner,id=restriction,scope="owner_server",server=sid,kind="server_isolation",confirmed=True)
        # Account machine pagination wraps safely after the blocked attempt.
        for _ in range(8):
            if hub.maintenance.account(row): break
        else: raise AssertionError("Purge did not reconcile")
        with conn() as db:
            assert not scalar(db,"SELECT EXISTS(SELECT FROM ownio.accounts WHERE id=%s)",(departed,))
            assert not scalar(db,"SELECT EXISTS(SELECT FROM ownio.servers WHERE id=%s)",(sid,))
            assert scalar(db,"SELECT count(*) FROM ownio.retired_machine_commitments WHERE commitment=sha256(convert_to(%s,'UTF8'))",(str(sid),))==1
        assert_summary(post("analytics",user,**f))
        print("PASS grace and recovery, expired login denial, interrupted registry result plus stale epoch/restriction, verified retirement, purge and independent accounting")
        # Queue an expired account without a machine, to be processed by the
        # actual recurring worker on restart rather than by a direct call.
        timer_id,timer_user=make_user("timeruser")
        post("delete",timer_user,current=pw)
        with conn() as db:
            db.execute("UPDATE ownio.accounts SET deletion_requested_at=now()-interval '361 hours',deletion_deadline=now()-interval '1 hour' WHERE id=%s",(timer_id,))
    with conn() as db:
        assert scalar(db,"SELECT NOT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND objid=60500431 AND granted)")
    hub2=PolicyHub(root,"127.0.0.1",0,server_tls(root),store(),max_servers=3)
    with TestClient(create_app(root,remote=hub2),base_url="http://127.0.0.1:8000",client=("127.0.0.1",50102)):
        import time
        until=time.monotonic()+12
        while time.monotonic()<until:
            with conn() as db:
                if not scalar(db,"SELECT EXISTS(SELECT FROM ownio.accounts WHERE id=%s)",(timer_id,)):
                    break
            time.sleep(.15)
        else: raise AssertionError("Recurring maintenance did not purge due account")
    with conn() as db:
        assert scalar(db,"SELECT NOT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND objid=60500431 AND granted)")
    print("PASS real startup/recurring maintenance on restart and clean leadership release")
    from central.cloud import CloudConfig
    import secrets
    cloud=CloudConfig("https://ownio.example.com",secrets.token_hex(32))
    hub3=PolicyHub(root,"127.0.0.1",0,server_tls(root),store(),max_servers=3)
    cloud_app=create_app(root,remote=hub3,cloud=cloud)
    headers={"Host":cloud.host,"X-Forwarded-Proto":"https","X-Ownio-Proxy":cloud.proxy_secret}
    browser={**headers,"Origin":cloud.origin,"X-Ownio-CSRF":"1"}
    with TestClient(cloud_app,base_url="http://127.0.0.1:8000",client=("127.0.0.1",50103)) as c:
        assert c.get("/health").status_code==403
        assert c.get("/health",headers=headers).json()=={"alive":True,"database":True}
        login=c.post("/account/browser/login",headers=browser,json={"username":"ow","password":pw})
        assert login.status_code==200 and "Secure" in login.headers["set-cookie"]
        session=login.cookies.get("ownio_console")
        assert session and "session" not in login.json()
        authorized={**browser,"Cookie":"ownio_console="+session}
        who=c.post("/account/browser/me",headers=authorized,json={})
        assert who.status_code==200 and who.json()["role"]=="owner"
        snap=c.post("/account/browser/distributed-snapshot",headers=authorized,json={})
        assert snap.status_code==200 and snap.json()["account"]==who.json()["id"]
        assert c.post("/account/browser/me",headers={**authorized,"Origin":"https://evil.example.com"},json={}).status_code==403
    with conn() as db:
        assert scalar(db,"SELECT NOT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND objid=60500431 AND granted)")
    print("PASS actual V7 cloud proxy boundary, Secure browser cookie, authorized snapshot and clean leader release")
print(case.upper()+" LIFECYCLE COMPLETE")
