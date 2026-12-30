"""Disposable V2 -> V3 verification. Run only via phase07-migration-check.sh."""
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from central.managed.db import verify_schema
from gateway.keys import Fault

MIGRATIONS = ROOT / "central/managed/migrations"
SQL = (MIGRATIONS / "003_phase07.sql").read_text()
DSN = "host=127.0.0.1 port=56307 dbname=ownio_v3_test"
EXPECTED_DATA = os.environ["OWNIO_V3_TEST_DATA"]
assert EXPECTED_DATA.startswith("/tmp/ownio-v3.") and EXPECTED_DATA.endswith("/data")
case = sys.argv[1] if len(sys.argv) > 1 else "populated"
assert case in ("fresh", "populated")

def connect(user="agent"):
    db = psycopg.connect(DSN, user=user, autocommit=True, connect_timeout=5)
    assert db.execute("select current_database(),inet_server_addr()::text").fetchone() == ("ownio_v3_test", "127.0.0.1/32")
    if user == "agent":
        assert db.execute("show data_directory").fetchone()[0] == EXPECTED_DATA
    db.execute("SET search_path=ownio,pg_catalog")
    db.execute("SET statement_timeout='15s'")
    return db

def scalar(db, q, args=()):
    return db.execute(q, args).fetchone()[0]

def call(db, name, *args):
    return scalar(db, "select ownio." + name + "(" + ",".join(["%s"] * len(args)) + ")", args)

def reject(fn, states=None):
    try:
        fn()
    except psycopg.Error as e:
        if states is not None:
            assert e.sqlstate in states, (e.sqlstate, str(e))
        return e.sqlstate
    raise AssertionError("Unexpected success")

def denied(db, name, *args):
    reject(lambda: call(db, name, *args), {"42501"})

def run_migration(db, text=SQL):
    with db.transaction():
        db.execute(text)

def versions(db):
    return scalar(db, "SELECT array_agg(version ORDER BY version) FROM ownio.migrations")

def check_forward_grant(db, rt, auth, other_roles):
    """Preserve data and the privilege contract across 004–007."""
    from central.managed.identity import verify_v3
    forward = (MIGRATIONS / "004_contributor_governance.sql").read_text()
    assert versions(db)==[1,2,3]
    reject(lambda: auth.execute("SELECT is_contributor FROM ownio.accounts"), {"42501"})
    try:
        verify_v3(rt)
    except Fault as exc:
        assert exc.code=="wrong_schema"
    else:
        raise AssertionError("Pre-correction schema accepted")
    # Compare exact ACL entries and all existing table data, not just counts.
    def column_acl():
        return set(db.execute("""SELECT c.relname,a.attname,x.grantor,x.grantee,x.privilege_type,x.is_grantable
          FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
          CROSS JOIN LATERAL aclexplode(a.attacl) x
          WHERE c.relnamespace='ownio'::regnamespace""").fetchall())
    def other_acl():
        return (db.execute("SELECT oid,relacl::text FROM pg_class WHERE relnamespace='ownio'::regnamespace ORDER BY oid").fetchall(),
                db.execute("SELECT oid,proacl::text FROM pg_proc WHERE pronamespace='ownio'::regnamespace ORDER BY oid").fetchall(),
                db.execute("SELECT nspacl::text FROM pg_namespace WHERE nspname='ownio'").fetchall(),
                db.execute("SELECT * FROM pg_auth_members ORDER BY roleid,member,grantor").fetchall())
    tables = db.execute("SELECT tablename FROM pg_tables WHERE schemaname='ownio' AND tablename<>'migrations' ORDER BY tablename").fetchall()
    def data_snapshot():
        from psycopg import sql
        return {name: db.execute(sql.SQL("SELECT to_jsonb(t) FROM ownio.{} t ORDER BY to_jsonb(t)").format(sql.Identifier(name))).fetchall() for (name,) in tables}
    old_columns, old_acl, old_data = column_acl(), other_acl(), data_snapshot()
    for lock_id in (60500431,60500432):
        with connect() as holder:
            holder.execute("SELECT pg_advisory_lock(%s)",(lock_id,))
            reject(lambda: run_migration(db,forward), {"P0001"})
            assert scalar(holder,"SELECT pg_advisory_unlock(%s)",(lock_id,))
    reject(lambda: run_migration(db,forward+"\nSELECT 1/0;"), {"22012"})
    assert versions(db)==[1,2,3] and column_acl()==old_columns and other_acl()==old_acl
    run_migration(db,forward)
    assert versions(db)==[1,2,3,4]
    grantor=scalar(db,"SELECT oid FROM pg_roles WHERE rolname=current_user")
    grantee=scalar(db,"SELECT oid FROM pg_roles WHERE rolname='ownio_v3_auth'")
    assert column_acl()==old_columns|{("accounts","is_contributor",grantor,grantee,"SELECT",False)}
    assert other_acl()==old_acl and data_snapshot()==old_data
    assert auth.execute("SELECT is_contributor FROM ownio.accounts").fetchall()
    reject(lambda: auth.execute("SELECT * FROM ownio.accounts"), {"42501"})
    reject(lambda: auth.execute("UPDATE ownio.accounts SET is_contributor=false"), {"42501"})
    for other in other_roles:
        reject(lambda: other.execute("SELECT is_contributor FROM ownio.accounts"), {"42501"})
    try:
        verify_v3(rt)
    except Fault as exc:
        assert exc.code=="wrong_schema"
    else:
        raise AssertionError("V4 accepted before API scope correction")
    try:
        verify_schema(rt)
    except Fault as exc:
        assert exc.code=="wrong_schema"
    else:
        raise AssertionError("V2 accepted correction schema")
    reject(lambda: run_migration(db,forward), {"P0001"})
    mark("004 exact ACL delta, data preservation, leadership/transaction lock gates, rollback, repeat refusal and schema compatibility")

    correction=(MIGRATIONS / "005_inference_authorization.sql").read_text()
    before=other_acl()
    columns=column_acl()
    for lock_id in (60500431,60500432):
        with connect() as holder:
            holder.execute("SELECT pg_advisory_lock(%s)",(lock_id,))
            reject(lambda: run_migration(db,correction), {"P0001"})
            assert scalar(holder,"SELECT pg_advisory_unlock(%s)",(lock_id,))
    reject(lambda: run_migration(db,correction+"\nSELECT 1/0;"), {"22012"})
    assert versions(db)==[1,2,3,4] and other_acl()==before
    run_migration(db,correction)
    assert versions(db)==[1,2,3,4,5]
    try:
        verify_v3(rt)
    except Fault as exc:
        assert exc.code=="wrong_schema"
    else:
        raise AssertionError("V5 accepted before cancellation correction")
    reject(lambda: run_migration(db,correction), {"P0001"})
    assert data_snapshot()==old_data and column_acl()==columns
    scope=scalar(db,"SELECT 'ownio.v3_api_scope(text)'::regprocedure::oid")
    after=other_acl()
    assert [r for r in after[1] if r[0]!=scope]==before[1]
    assert after[0]==before[0] and after[2:]==before[2:]
    assert scalar(db,"""SELECT prosecdef AND provolatile='s' AND proowner='ownio_v3_writer'::regrole
        AND NOT has_schema_privilege(proowner,'ownio','CREATE') FROM pg_proc WHERE oid=%s""",(scope,))
    assert set(db.execute("""SELECT grantee::regrole::text FROM pg_proc CROSS JOIN LATERAL aclexplode(proacl)
        WHERE oid=%s""",(scope,)).fetchall())=={('ownio_v3_writer',),('ownio_runtime',)}
    for role in (auth,*other_roles):
        if role is not rt:
            denied(role,'v3_api_scope','invalid')
        reject(lambda: role.execute("SELECT verifier FROM ownio.credentials"), {"42501"})
        denied(role,'v3_request_actor','invalid','api')
    with rt.transaction():
        rt.execute('SET TRANSACTION READ ONLY')
        assert not rt.execute("SELECT * FROM ownio.v3_api_scope('invalid')").fetchall()
    mark("005 exact history, rollback, both lock gates, repeat refusal, data and ACL preservation, read-only scope")

    # 006 replaces one existing function, never a grant or a constraint.
    forward=(MIGRATIONS / "006_management_cancellation.sql").read_text()
    before_acl=other_acl()
    before_columns=column_acl()
    before_data=data_snapshot()
    cancel_oid=scalar(db,"SELECT 'ownio.v3_manage_cancel(text,uuid)'::regprocedure::oid")
    def functions():
        return dict(db.execute("""SELECT oid,pg_get_functiondef(oid) FROM pg_proc
            WHERE pronamespace='ownio'::regnamespace ORDER BY oid""").fetchall())
    def constraints():
        return db.execute("""SELECT oid,pg_get_constraintdef(oid),convalidated FROM pg_constraint
            WHERE connamespace='ownio'::regnamespace ORDER BY oid""").fetchall()
    def metadata():
        return db.execute("""SELECT oid,proowner,proacl,prosecdef,proconfig,provolatile,proisstrict,
            proleakproof,proparallel,prorettype,proargtypes,proargnames FROM pg_proc WHERE oid=%s""",
            (cancel_oid,)).fetchone()
    original_functions,original_constraints,original_metadata=functions(),constraints(),metadata()
    assert original_metadata[3] and original_metadata[4]==['search_path=pg_catalog, ownio, pg_temp']
    for lock_id in (60500431,60500432):
        with connect() as holder:
            holder.execute("SELECT pg_advisory_lock(%s)",(lock_id,))
            reject(lambda: run_migration(db,forward), {"P0001"})
            assert scalar(holder,"SELECT pg_advisory_unlock(%s)",(lock_id,))
    reject(lambda: run_migration(db,forward+"\nSELECT 1/0;"), {"22012"})
    assert versions(db)==[1,2,3,4,5] and functions()==original_functions
    assert other_acl()==before_acl and column_acl()==before_columns and data_snapshot()==before_data
    run_migration(db,forward)
    assert versions(db)==[1,2,3,4,5,6]
    try: verify_v3(rt)
    except Fault as exc: assert exc.code=="wrong_schema"
    else: raise AssertionError("V6 accepted before console contract correction")
    reject(lambda: run_migration(db,forward), {"P0001"})
    assert other_acl()==before_acl and column_acl()==before_columns and data_snapshot()==before_data
    assert constraints()==original_constraints and metadata()==original_metadata
    changed=functions()
    assert changed.keys()==original_functions.keys()
    assert [oid for oid in changed if changed[oid]!=original_functions[oid]]==[cancel_oid]
    assert not scalar(db,"SELECT has_schema_privilege('ownio_v3_writer','ownio','CREATE')")
    assert set(db.execute("""SELECT grantee::regrole::text FROM pg_proc CROSS JOIN LATERAL aclexplode(proacl)
        WHERE oid=%s""",(cancel_oid,)).fetchall())=={('ownio_v3_writer',),('ownio_runtime',)}
    for role in (auth,*other_roles):
        if role is not rt:
            denied(role,'v3_manage_cancel','invalid',uid())
    mark("006 exact history, both lock gates, rollback, repeat refusal, all data/ACLs/constraints preserved, one function replaced")

    forward=(MIGRATIONS / "007_console_contracts.sql").read_text()
    before_acl, before_columns, before_data = other_acl(), column_acl(), data_snapshot()
    before_functions, before_constraints = functions(), constraints()
    shared_oid=scalar(db,"SELECT 'ownio.v3_shared_control(text,uuid,text)'::regprocedure::oid")
    signatures = ("ownio.v3_my_application(text)", "ownio.v3_quota_usage(text,uuid)",
                  "ownio.v3_global_history_measured(text,timestamptz,uuid,integer)")
    for lock_id in (60500431,60500432):
        with connect() as holder:
            holder.execute("SELECT pg_advisory_lock(%s)",(lock_id,))
            reject(lambda: run_migration(db,forward), {"P0001"})
            assert scalar(holder,"SELECT pg_advisory_unlock(%s)",(lock_id,))
    reject(lambda: run_migration(db,forward+"\nSELECT 1/0;"), {"22012"})
    assert versions(db)==[1,2,3,4,5,6] and functions()==before_functions
    assert other_acl()==before_acl and column_acl()==before_columns and data_snapshot()==before_data
    run_migration(db,forward)
    assert versions(db)==[1,2,3,4,5,6,7]
    verify_v3(rt)
    reject(lambda: run_migration(db,forward), {"P0001"})
    after_acl, after_functions=other_acl(), functions()
    assert after_acl[0]==before_acl[0] and after_acl[2:]==before_acl[2:]
    assert column_acl()==before_columns and data_snapshot()==before_data and constraints()==before_constraints
    new_oids={scalar(db,"SELECT to_regprocedure(%s)::oid",(sig,)) for sig in signatures}
    assert set(after_functions)-set(before_functions)==new_oids
    assert {oid for oid in before_functions if after_functions[oid]!=before_functions[oid]}=={shared_oid}
    assert [entry for entry in after_acl[1] if entry[0] not in new_oids]==before_acl[1]
    for sig in signatures:
        oid=scalar(db,"SELECT to_regprocedure(%s)::oid",(sig,))
        assert scalar(db,"""SELECT proowner='ownio_v3_writer'::regrole AND prosecdef
            AND proconfig=ARRAY['search_path=pg_catalog, ownio, pg_temp'] FROM pg_proc WHERE oid=%s""",(oid,))
        assert set(db.execute("""SELECT grantee::regrole::text FROM pg_proc CROSS JOIN LATERAL aclexplode(proacl)
            WHERE oid=%s""",(oid,)).fetchall())=={('ownio_v3_writer',),('ownio_runtime',)}
        assert scalar(rt,"SELECT has_function_privilege(current_user,%s,'EXECUTE')",(sig,))
        for role in (auth,*other_roles):
            assert scalar(role,"SELECT has_function_privilege(current_user,%s,'EXECUTE')",(sig,)) == (role is rt)
    assert not scalar(db,"SELECT has_schema_privilege('ownio_v3_writer','ownio','CREATE')")
    for name,args in (("v3_my_application",()),("v3_quota_usage",(uid(),)),
                      ("v3_global_history_measured",(None,None,50))):
        denied(rt,name,"invalid",*args)
    mark("007 fresh/forward exact V7, both lock gates, rollback, repeat refusal, all data/table ACLs preserved, three narrow projections and one authorized transition")


def mark(name):
    print("PASS", name, flush=True)

def uid():
    return uuid.uuid4()

def digest(n):
    return f"{n:064x}"

HASH = "$argon2id$synthetic-fixture-only"
OWNER, ALICE, BOB, ADMIN, DEV, LEGACY_SERVER, KEY, LEGACY_REQ, LEGACY_KEY, LEGACY_OTHER = [uid() for _ in range(10)]
A, B, O, D, M, K, LOCKED = [digest(n) for n in range(1,8)]
DAY = datetime.now(timezone.utc).date()
OLD = datetime.now(timezone.utc)-timedelta(days=100)
with connect() as db:
    assert scalar(db, "select to_regnamespace('ownio') is null")
    for role in ("anon", "authenticated", "service_role"):
        db.execute(f"CREATE ROLE {role} NOLOGIN")
    run_migration(db, (MIGRATIONS/"001_core.sql").read_text())
    reject(lambda: run_migration(db), {"P0001"})
    assert versions(db)==[1]
    run_migration(db, (MIGRATIONS/"002_console.sql").read_text())
    verify_schema(db)
    mark("exact baseline, wrong-version refusal")
    # Established data without an Owner isn't a fresh database.
    db.execute("INSERT INTO accounts(username,display_name,password_hash) VALUES('stray','Stray',%s)",(HASH,))
    reject(lambda: run_migration(db), {"P0001"})
    db.execute("DELETE FROM accounts WHERE username='stray'")
    # API role with an inherited runtime capability must fail closed.
    db.execute("GRANT ownio_runtime TO authenticated")
    reject(lambda: run_migration(db), {"42501"})
    assert versions(db)==[1,2] and scalar(db,"select to_regclass('ownio.model_configurations') is null")
    db.execute("REVOKE ownio_runtime FROM authenticated")
    mark("nonempty Owner-less and inherited API privilege refusal")
    if case == "populated":
        for i,n,r,s,p in ((OWNER,"ow","owner","active",[]),(ALICE,"alice","contributor","suspended",[]),(BOB,"bob","contributor","active",[]),(ADMIN,"admin_user","admin","active",["accounts","reset","contributions","quotas","controls","usage"]),(DEV,"developer","developer","active",[])):
            db.execute("INSERT INTO accounts(id,username,display_name,password_hash,role,status,permissions) VALUES(%s,%s,%s,%s,%s,%s,%s)",(i,n,n,HASH,r,s,p))
        db.execute("INSERT INTO sessions(verifier,account,expires) VALUES(%s,%s,now()+interval '1 day'),(%s,%s,now()+interval '1 day'),(%s,%s,now()+interval '1 day'),(%s,%s,now()+interval '1 day')",(O,OWNER,B,BOB,M,ADMIN,D,DEV))
        db.execute("INSERT INTO credentials(id,account,label,verifier) VALUES(%s,%s,'legacy',%s),(%s,%s,'departing',%s)",(KEY,DEV,K,LEGACY_KEY,ALICE,LOCKED))
        db.execute("INSERT INTO servers(id,account,binding,models,state) VALUES(%s,%s,%s,ARRAY['qwen3.5-2b','unknown-future'],'enabled')",(LEGACY_SERVER,ALICE,digest(91)))
        db.execute("INSERT INTO limits(account,rpm,daily,tokens,keys) VALUES(%s,8,70,70000,7)",(DEV,))
        db.execute("INSERT INTO requests(id,account,key_id,server_id,model,admitted,ended,outcome,charged,provenance,prompt_tokens,completion_tokens,timings) VALUES(%s,%s,%s,%s,'unknown-future',%s,%s,'completed',37,'measured',10,27,%s)",(LEGACY_REQ,DEV,KEY,LEGACY_SERVER,OLD,OLD,Jsonb({"wall_s":2.5,"inference_s":1.5})))
        db.execute("INSERT INTO requests(id,account,key_id,model,admitted,ended,outcome,charged,provenance) VALUES(%s,%s,%s,'qwen3.5-2b',%s,%s,'failed',5120,'conservative')",(LEGACY_OTHER,ALICE,LEGACY_KEY,OLD,OLD))
        for actor,action,target,changes in ((OWNER,"local_owner_recovery",None,{}),(OWNER,"key-revoke",str(LEGACY_KEY),{}),(OWNER,"adopt",str(LEGACY_SERVER),{"account":str(ALICE),"models":["qwen3.5-2b"]}),(BOB,"unknown-legacy",None,{"note":"synthetic historic field"}),(DEV,"profile",None,{})):
            db.execute("INSERT INTO audit(actor,action,target,result,changes) VALUES(%s,%s,%s,'ok',%s)",(actor,action,target,Jsonb(changes)))
        snapshot = {t: db.execute("select * from "+t+" order by 1").fetchall() for t in ("credentials","limits","requests","sessions","audit","accounts","servers")}
        inflight=uid()
        db.execute("INSERT INTO requests(id,account,key_id,model,outcome,charged,provenance) VALUES(%s,%s,%s,'qwen3.5-2b','queued',5120,'reserved')",(inflight,DEV,KEY))
        reject(lambda: run_migration(db), {"P0001"})
        db.execute("DELETE FROM requests WHERE id=%s",(inflight,))
        mark("unfinished request gate")
    with connect() as leader:
        leader.execute("select pg_advisory_lock(60500431)")
        reject(lambda: run_migration(db), {"P0001"})
    assert versions(db)==[1,2]
    mark("exclusive leadership gate")
    reject(lambda: run_migration(db, SQL+"\nSELECT 1/0;"), {"22012"})
    assert versions(db)==[1,2]
    assert scalar(db,"select to_regclass('ownio.model_configurations') is null")
    assert not scalar(db,"select exists(select from pg_roles where rolname='ownio_v3_writer')")
    if case=="populated":
        for t,rows in snapshot.items():
            assert db.execute("select * from "+t+" order by 1").fetchall()==rows, t
    mark("forced full transaction rollback, including DDL and roles")
    run_migration(db)
    assert versions(db)==[1,2,3]
    reject(lambda: run_migration(db), {"P0001"})
    try:
        verify_schema(db)
    except Fault as e:
        assert e.code=="wrong_schema"
    else:
        raise AssertionError("V2 guard allowed V3")
    mark("V3 marker, repeat refusal, V2 startup guard")
    # Independent synthetic identities, NOT SET ROLE on a superuser.
    principals={"runtime":"ownio_runtime","auth":"ownio_v3_auth","registry":"ownio_v3_registry","worker":"ownio_v3_worker","cleanup":"ownio_v3_cleanup","bootstrap":"ownio_v3_bootstrap","api":"authenticated","anon":"anon","service":"service_role"}
    for name,cap in principals.items():
        db.execute(f"CREATE ROLE test_{name} LOGIN INHERIT")
        db.execute(f"GRANT {cap} TO test_{name}")
    db.execute("CREATE ROLE test_public LOGIN")
    with connect("test_runtime") as rt, connect("test_auth") as auth, connect("test_bootstrap") as boot, connect("test_registry") as reg, connect("test_worker") as worker, connect("test_cleanup") as clean:
        for name in ("api","anon","service","public"):
            with connect("test_"+name) as r:
                reject(lambda: r.execute("SELECT * FROM ownio.accounts"), {"42501"})
                reject(lambda: call(r,"v3_whoami",O), {"42501"})
        for r in (rt,auth,reg,worker,clean,boot):
            for q in ("INSERT INTO audit(actor,action,result) VALUES(NULL,'bogus','ok')","UPDATE accounts SET role='owner'","DELETE FROM requests","TRUNCATE accounts CASCADE","ALTER TABLE accounts ADD COLUMN bad text","CREATE TABLE ownio.bad(id int)","SET ROLE ownio_v3_writer"):
                reject(lambda: r.execute(q), {"42501"})
            reject(lambda: call(r,"v3_event",OWNER,"bogus","platform",None), {"42501","42883"})
        denied(rt,"v3_register","new","New",HASH,True)
        denied(auth,"v3_register","new","New",HASH,True)
        mark("real inherited least-privilege roles, direct mutation/DDL/audit denied")
        if case=="fresh":
            denied(auth,"v3_register","newdev","New",HASH,False)
            OWNER=call(boot,"v3_register","ow","Owner",HASH,True)
            denied(boot,"v3_register","tw","Second",HASH,True)
            assert call(auth,"v3_login",OWNER,HASH,O)=="normal"
            assert scalar(rt,"select role from ownio.v3_whoami(%s)",(O,))=="owner"
            mark("fresh protected bootstrap, login, sole Owner")
            call(rt,"v3_profile",O,"Owner Updated")
            denied(auth,"v3_password",O,"wrong",HASH)
            call(auth,"v3_password",O,HASH,HASH+"2")
            denied(auth,"v3_owner_recovery",OWNER,HASH)
            call(boot,"v3_owner_recovery",OWNER,HASH)
            denied(rt,"v3_whoami",O)
            call(auth,"v3_login",OWNER,HASH,digest(91)); O=digest(91)
            mark("authenticated profile/password, protected Owner recovery, session invalidation")
            denied(auth,"v3_delete_authenticated",OWNER,HASH)
            denied(rt,"v3_restrict",O,uid(),"contributor_server",None,"runtime_stop")
            check_forward_grant(db,rt,auth,(rt,boot,reg,worker,clean))
            print("FRESH CASE COMPLETE")
            sys.exit(0)

        # Exact legacy data, including suspended enabled server desired state.
        assert db.execute("select "+",".join(c.name for c in db.execute("select * from credentials limit 0").description)+" from credentials order by 1").fetchall()==snapshot["credentials"]
        assert db.execute("select * from limits order by 1").fetchall()==snapshot["limits"]
        for t in ("requests","sessions","audit","accounts","servers"):
            old=snapshot[t]; new=db.execute("select * from "+t+" order by 1").fetchall()
            assert len(old)==len(new) and [x[0] for x in old]==[x[0] for x in new],t
            if t in ('requests','sessions','audit'):
                assert [x[:len(old[0])] for x in new]==old,t
        assert db.execute("select state,pre_reconciliation_state,binding,models from servers where id=%s",(LEGACY_SERVER,)).fetchone()==("disabled","enabled",digest(91),["qwen3.5-2b","unknown-future"])
        assert db.execute("select permissions,legacy_permissions from accounts where id=%s",(ADMIN,)).fetchone()==(["accounts.view","accounts.reset","contributors.view","quotas.modify"],["accounts","reset","contributions","quotas","controls","usage"])
        assert scalar(db,"select sum(charged) from requests")==5157
        assert scalar(db,"select count(*) from audit where action='local_owner_recovery' and attribution_complete")==1
        assert scalar(db,"select count(*) from audit_accounts l join audit a on a.id=l.audit_id where a.action='key-revoke' and l.account=%s",(ALICE,))==1
        assert scalar(db,"select count(*) from audit where action='unknown-legacy' and not attribution_complete")==1
        mark("populated preservation, conservative role/legacy audit attribution")
        denied(rt,"v3_whoami",A)
        denied(auth,"v3_login",ALICE,HASH,A)
        denied(auth,"v3_govern",M,"admin",DEV,None,True,["audit.view"])
        denied(auth,"v3_govern",M,"review",OWNER,"suspended")
        denied(auth,"v3_delete_authenticated",OWNER,HASH)
        new=call(auth,"v3_register","newdev","New Developer",HASH,False)
        denied(auth,"v3_login",new,HASH,digest(10))
        call(auth,"v3_govern",O,"review",new,"active")
        N=digest(10); assert call(auth,"v3_login",new,HASH,N)=="normal"
        call(rt,"v3_apply",N)
        call(auth,"v3_govern",O,"contribution",new,None,True)
        call(auth,"v3_govern",O,"admin",new,None,True,["servers.view_shared"])
        denied(rt,"v3_whoami",N)
        call(auth,"v3_login",new,HASH,digest(11)); N=digest(11)
        assert db.execute("select is_admin,is_contributor from accounts where id=%s",(new,)).fetchone()==(True,True)
        mark("registration, approval, independent capabilities, revocation")

        # One-use enrollment with independent transactional connections.
        e=call(rt,"v3_enroll_issue",B,"Bob test",digest(100))
        s,hw=uid(),uid()
        def consume():
            with connect("test_registry") as conn:
                try:
                    return call(conn,"v3_enroll_consume",digest(100),s,hw,Jsonb({"os":"test","ram_mib":8192}),["test-model"])
                except psycopg.Error as exc:
                    assert exc.sqlstate=="42501"
                    return None
        with ThreadPoolExecutor(2) as pool:
            assert sorted(x is not None for x in pool.map(lambda _:consume(),range(2)))==[False,True]
        denied(rt,"v3_enroll_review",B,e,True)
        call(rt,"v3_enroll_review",O,e,True)
        expired=call(rt,"v3_enroll_issue",B,"expired",digest(101))
        db.execute("update server_enrollments set issued_at=now()-interval '16 minutes',expires_at=now()-interval '1 minute' where id=%s",(expired,))
        denied(reg,"v3_enroll_consume",digest(101),uid(),uid(),Jsonb({}),[])
        j=call(reg,"v3_registry_begin",s,1,1,"provision",digest(110))
        denied(reg,"v3_registry_result",j,1,2,digest(111),digest(120),"complete")
        denied(rt,"v3_registry_result",j,1,2,digest(110),digest(120),"complete")
        call(reg,"v3_registry_result",j,1,2,digest(110),digest(120),"complete")
        denied(reg,"v3_registry_result",j,1,2,digest(110),digest(120),"complete")
        orphan=uid(); call(reg,"v3_registry_orphan",orphan,digest(123),False)
        call(reg,"v3_registry_orphan",orphan,digest(124),True)
        mark("concurrent one-use enrollment, expiry, owner review, registry fence/evidence, orphan")

        # Exact model configuration identities and private owner isolation.
        artifact="sha256:"+digest(200)
        def model(actor, personal, name):
            return call(rt,"v3_model_create",actor,personal,name,artifact,"test:1",None,None,123,False,4096,1024,"MIT","https://example.invalid/license")
        private=model(B,True,"private-bob")
        private2=model(N,True,"private-second")
        global_id=model(O,False,"test-model")
        denied(rt,"v3_model_review",O,private,"approved")
        denied(rt,"v3_model_policy",B,s,private2,True,False)
        denied(rt,"v3_model_policy",B,s,private,True,True)
        call(rt,"v3_model_review",O,global_id,"approved")
        call(rt,"v3_model_policy",B,s,global_id,True,True)
        call(rt,"v3_model_policy",B,s,private,True,False)
        call(rt,"v3_server_preference",B,s,"shared","enabled",True)
        def reconcile():
            g,e=db.execute("select credential_generation,authorization_epoch from servers where id=%s",(s,)).fetchone()
            j=call(reg,"v3_registry_begin",s,g,e,"reconcile",digest(110))
            call(reg,"v3_registry_result",j,g,e+1,digest(110),digest(125),"complete")
            call(worker,"v3_ready",s,g,e+1,digest(110),[global_id,private],digest(126))
            return g,e+1
        g,ep=reconcile()
        assert scalar(rt,"select count(*) from ownio.v3_models(%s) where private_owner is not null",(D,))==0
        denied(worker,"v3_ready",s,g,ep,digest(110),[private2],digest(126))
        assert scalar(rt,"select count(*) from ownio.v3_models(%s) where private_owner is not null",(B,))==1
        mark("independent private/global identities, private policy and projection checks")

        # Source/key, quota, admission and settlement.
        req=uid(); assert call(rt,"v3_admit",K,"api",req,global_id,"shared",None)=="standard"
        denied(rt,"v3_admit",D,"playground",uid(),global_id,"shared",None)
        denied(rt,"v3_admit",D,"playground",uid(),private,"shared",None)
        denied(worker,"v3_dispatch",req,s,g,ep-1)
        call(worker,"v3_dispatch",req,s,g,ep)
        denied(worker,"v3_dispatch",req,s,g,ep)
        call(worker,"v3_settle",req,"completed",100,20,"measured",200,None,"stop",3.0,2.0)
        denied(worker,"v3_settle",req,"completed",100,20,"measured",200,None,"stop",3.0,2.0)
        p=uid(); assert call(rt,"v3_admit",B,"playground",p,private,"personal",s)=="personal_exempt"
        call(worker,"v3_dispatch",p,s,g,ep)
        call(worker,"v3_settle",p,"failed",None,None,"conservative",503,"runtime_error",None,2.0,None)
        denied(rt,"v3_admit",D,"playground",uid(),private,"personal",s)
        r=uid(); assert call(rt,"v3_admit",D,"playground",r,global_id,"shared",None)=="standard"
        call(rt,"v3_logout",D)
        denied(worker,"v3_dispatch",r,s,g,ep)
        call(worker,"v3_settle",r,"cancelled",None,None,"released",499,"cancelled",None,1.0,None)
        assert call(auth,"v3_login",DEV,HASH,digest(12))=="normal"; D=digest(12)
        assert scalar(rt,"select count(*) from ownio.v3_history(%s,null,null,50)",(D,))==3
        assert scalar(rt,"select count(*) from ownio.v3_history(%s,null,null,50)",(B,))==1
        mark("reservation/authentication/dispatch/settlement, shared account outstanding, stale session")

        # Management and recovery state machines.
        op=uid()
        call(rt,"v3_manage",B,op,s,"runtime.start",None,None,60)
        reject(lambda:call(rt,"v3_manage",B,uid(),s,"runtime.stop",None,None,60),{"23505"})
        denied(rt,"v3_manage",O,uid(),s,"runtime.stop",None,None,60)
        denied(worker,"v3_manage_step",op,g,ep,"acknowledge")
        call(worker,"v3_manage_step",op,g,ep,"dispatch")
        denied(worker,"v3_manage_step",op,g,ep,"dispatch")
        call(worker,"v3_manage_step",op,g,ep,"acknowledge")
        denied(worker,"v3_manage_step",op,g,ep,"succeeded",digest(130),None)
        call(worker,"v3_manage_step",op,g,ep,"execute")
        call(worker,"v3_manage_step",op,g,ep,"succeeded",digest(130),None)
        denied(worker,"v3_manage_step",op,g,ep,"execute")
        incident=uid()
        call(worker,"v3_recovery_detect",incident,s,g,ep,None)
        denied(worker,"v3_recovery_step",incident,g,ep,"claim")
        # Only synthetic fixture clock manipulation by migration principal.
        db.execute("UPDATE runtime_recovery_incidents SET detected_at=now()-interval '6 seconds',restart_not_before=now()-interval '1 second' WHERE id=%s",(incident,))
        call(worker,"v3_recovery_step",incident,g,ep,"claim")
        denied(worker,"v3_recovery_step",incident,g,ep,"claim")
        call(worker,"v3_recovery_step",incident,g,ep,"restart_failed")
        call(worker,"v3_ready",s,g,ep,digest(110),[global_id,private],digest(140))
        call(worker,"v3_recovery_step",incident,g,ep,"manual_recovered",digest(141))
        denied(worker,"v3_recovery_step",incident,g,ep,"claim")
        mark("management monotonic states/slot, recovery one-attempt and verified resolution")

        # Independent emergency commands, restrictions and worker health proof.
        res=uid()
        denied(rt,"v3_restrict",M,res,"platform",None,"scheduling_pause")
        call(rt,"v3_restrict",O,res,"platform",None,"scheduling_pause")
        denied(rt,"v3_admit",D,"playground",uid(),global_id,"shared",None)
        cmd=uid(); call(rt,"v3_emergency_submit",O,cmd,"platform",None,"cancel_queued",res)
        call(worker,"v3_emergency_step",cmd,None,None,"dispatch")
        call(worker,"v3_emergency_step",cmd,None,None,"acknowledge")
        call(worker,"v3_emergency_step",cmd,None,None,"succeeded",digest(150))
        denied(rt,"v3_release",O,res)
        call(worker,"v3_restrict_health",res,None,None,digest(151))
        call(rt,"v3_release",O,res)
        mark("emergency scope, independent one-shot outcome, verified release")
        notif=scalar(db,"select id from notifications where account=%s limit 1",(BOB,))
        assert notif
        denied(rt,"v3_notification_read",D,notif)
        call(rt,"v3_notification_read",B,notif)
        call(rt,"v3_notification_read",B,notif)
        assert scalar(db,"select read_at is not null from notifications where id=%s",(notif,))
        mark("notification ownership and idempotent read")

        # Archive through atomic bounded worker, preserving UTC and measurements.
        def totals():
            return db.execute("select sum(requests),sum(charged),sum(measured_tokens),sum(measured_samples),sum(wall_sum),sum(wall_samples) from request_daily_facts").fetchone()
        before=totals()
        db.execute("SET TIME ZONE 'Pacific/Honolulu'")
        with db.transaction():
            assert call(db,"v3_archive",100)==2
            assert totals()==before
            raise psycopg.Rollback
        assert scalar(db,"select count(*) from analytics_daily")==0
        def archive():
            with connect("test_cleanup") as c:
                return call(c,"v3_archive",100)
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(lambda _:archive(),range(2)))==[0,2]
        assert totals()==before
        assert scalar(db,"select day from analytics_daily where account=%s and charged=37",(DEV,))==OLD.date()
        db.execute("SET TIME ZONE 'UTC'")
        assert call(clean,"v3_archive",100)==0
        assert scalar(rt,"select sum(charged) from ownio.v3_personal_daily(%s,%s,%s)",(D,DAY-timedelta(days=110),DAY))==157
        assert scalar(rt,"select count(*) from ownio.v3_fleet_daily(%s,%s,%s,null)",(N,DAY-timedelta(days=110),DAY))==0
        mark("atomic rollback, concurrent exactly-once UTC archive, scoped totals")

        # Suspended account grace and recovery-only session, then final purge.
        call(auth,"v3_delete_authenticated",ALICE,HASH)
        AA=digest(16)
        assert call(auth,"v3_login",ALICE,HASH,AA)=="recovery"
        denied(rt,"v3_whoami",AA)
        denied(clean,"v3_purge",ALICE)
        call(rt,"v3_recover",AA)
        assert scalar(db,"select status from accounts where id=%s",(ALICE,))=="suspended"
        assert scalar(db,"select revoked is not null from credentials where id=%s",(LEGACY_KEY,))
        denied(rt,"v3_recover",AA)
        call(auth,"v3_delete_authenticated",ALICE,HASH)
        # Synthetic clock fixture only; no actual wait/production access.
        db.execute("update accounts set deletion_requested_at=now()-interval '361 hours',deletion_deadline=now()-interval '1 hour' where id=%s",(ALICE,))
        denied(auth,"v3_login",ALICE,HASH,digest(17))
        denied(clean,"v3_purge",ALICE)
        lg,le=db.execute("select credential_generation,authorization_epoch from servers where id=%s",(LEGACY_SERVER,)).fetchone()
        job=call(reg,"v3_registry_begin",LEGACY_SERVER,lg,le,"purge",None)
        denied(clean,"v3_purge",ALICE)
        call(reg,"v3_registry_result",job,lg+1,le+1,None,digest(160),"complete")
        with db.transaction():
            call(db,"v3_purge",ALICE)
            assert scalar(db,"select count(*) from accounts where id=%s",(ALICE,))==0
            raise psycopg.Rollback
        assert scalar(db,"select count(*) from accounts where id=%s",(ALICE,))==1
        call(clean,"v3_purge",ALICE)
        assert scalar(db,"select count(*) from accounts where id=%s",(ALICE,))==0
        assert db.execute("select server_id,model,charged,account,key_id from analytics_daily where account=%s and charged=37",(DEV,)).fetchone()==(None,"[detached]",37,DEV,KEY)
        assert scalar(db,"select count(*) from audit where action='unknown-legacy'")==1
        assert scalar(db,"select count(*) from legacy_model_aliases")==4
        assert scalar(db,"select count(*) from credentials where id=%s",(KEY,))==1
        mark("recovery-only, suspended restoration, expiry, registry proof, atomic purge/detach")
        assert call(clean,"v3_retention",100)["archived"]==0
        mark("bounded retention invocation")
        # More negative/race cases: review queue, preference mode and real
        # concurrent admission + terminal settlement. Distinct real principals.
        review=call(rt,"v3_model_submission",B,private)
        denied(rt,"v3_model_decision",B,review,global_id)
        call(rt,"v3_model_decision",O,review,global_id)
        assert scalar(rt,"select count(*) from ownio.v3_model_reviews(%s)",(D,))==0
        assert scalar(rt,"select count(*) from ownio.v3_model_reviews(%s)",(B,))==1
        assert scalar(rt,"select count(*) from ownio.public_model_catalog")==1
        assert scalar(rt,"select count(*) from ownio.v3_enrollment_status(%s)",(D,))==0
        call(auth,"v3_govern",O,"admin",new,None,True,["servers.view_shared","servers.monitor_shared","servers.control_shared","analytics.view","requests.view_global","audit.view","quotas.view","contributors.view"])
        N=digest(19); call(auth,"v3_login",new,HASH,N)
        assert scalar(rt,"select count(*) from ownio.v3_server_inventory(%s,%s)",(N,s))==1
        assert scalar(rt,"select count(*) from ownio.v3_global_history(%s,null,null,50)",(N,))>=1
        call(rt,"v3_server_preference",B,s,"private","enabled",True)
        denied(rt,"v3_shared_control",N,s,"disabled")
        reject(lambda:scalar(rt,"select count(*) from ownio.v3_server_inventory(%s,%s)",(N,s)),{"42501"})
        g,ep=reconcile()
        denied(rt,"v3_admit",D,"playground",uid(),global_id,"shared",None)
        assert scalar(rt,"select count(*) from ownio.v3_servers(%s) where id=%s",(N,s))==0
        assert scalar(rt,"select count(*) from ownio.v3_server_inventory(%s,%s)",(O,s))==2
        call(rt,"v3_server_preference",B,s,"shared","enabled",True)
        g,ep=reconcile()
        assert scalar(rt,"select count(*) from ownio.v3_server_inventory(%s,%s) where share_preference",(B,s))==1
        call(rt,"v3_shared_control",N,s,"draining")
        assert scalar(db,"select pre_reconciliation_state from servers where id=%s",(s,))=="draining"
        call(rt,"v3_server_preference",B,s,"shared","enabled",True)
        g,ep=reconcile()
        mark("model submission with independently approved global identity, private mode and delegated read boundaries")
        def admission(pair):
            request_id,src=pair
            with connect("test_runtime") as c:
                try:
                    call(c,"v3_admit",D if src=="playground" else K,src,request_id,global_id,"shared",None)
                    return request_id
                except psycopg.Error as exc:
                    assert exc.sqlstate=="42501"
                    return None
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(admission,[(uid(),"playground"),(uid(),"api")]))
        assert sum(x is not None for x in results)==1
        race=next(x for x in results if x is not None)
        def settle(_):
            with connect("test_worker") as w:
                try:
                    call(w,"v3_settle",race,"cancelled",None,None,"released",499,"cancelled",None,0.5,None)
                    return True
                except psycopg.Error as exc:
                    assert exc.sqlstate=="42501"; return False
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(settle,range(2)))==[False,True]
        mark("concurrent mixed API/Playground admission and terminal settlement")
        # Stale binding, rotation intent, exact-epoch health and replay denial.
        denied(reg,"v3_registry_begin",s,g,ep,"rotate",digest(181))
        call(rt,"v3_registry_request",B,s,"rotate")
        ng,ne=db.execute("select credential_generation,authorization_epoch from servers where id=%s",(s,)).fetchone()
        rot=call(reg,"v3_registry_begin",s,ng,ne,"rotate",digest(181))
        denied(reg,"v3_registry_result",rot,ng+1,ne,digest(181),digest(182),"complete")
        call(reg,"v3_registry_result",rot,ng+1,ne+1,digest(181),digest(182),"complete")
        g,ep=ng+1,ne+1
        denied(worker,"v3_ready",s,g,ep,digest(110),[global_id,private],digest(183))
        call(worker,"v3_ready",s,g,ep,digest(181),[global_id,private],digest(183))
        call(rt,"v3_registry_request",B,s,"rotate")
        ng,ne=db.execute("select credential_generation,authorization_epoch from servers where id=%s",(s,)).fetchone()
        denied(reg,"v3_registry_begin",s,ng,ne,"rotate",digest(110))
        # Resolve preference fence without consuming a stale rotation intent.
        j=call(reg,"v3_registry_begin",s,ng,ne,"reconcile",digest(181))
        g,ep=ng,ne+1
        call(reg,"v3_registry_result",j,g,ep,digest(181),digest(184),"complete")
        call(worker,"v3_ready",s,g,ep,digest(181),[global_id,private],digest(185))
        mark("registry actor intent, exact fresh generation, retired-binding replay denied")
        # A new key remains one-account scoped; no API secret is stored or
        # printed. Revocation after admission prevents dispatch.
        key2=uid(); k2=digest(194)
        call(rt,"v3_key",D,"create",key2,"temporary",k2,1)
        call(rt,"v3_key",D,"rename",key2,"renamed")
        expired_key=uid(); ek=digest(193)
        call(rt,"v3_key",D,"create",expired_key,"expired",ek,1)
        db.execute("update credentials set expires=now()-interval '1 second' where id=%s",(expired_key,))
        denied(rt,"v3_admit",ek,"api",uid(),global_id,"shared",None)
        denied(rt,"v3_key",B,"rename",key2,"other")
        call(auth,"v3_govern",O,"quota",DEV,None,None,None,None,1,70,70000,7)
        # Old fixture requests are moved outside the rolling minute, not outside
        # retained history. This tests mixed API/Playground RPM with explicit override.
        db.execute("update requests set admitted=admitted-interval '2 minutes',ended=ended-interval '2 minutes' where account=%s and admitted>now()-interval '60 seconds'",(DEV,))
        q=uid(); call(rt,"v3_admit",k2,"api",q,global_id,"shared",None)
        call(rt,"v3_key",D,"revoke",key2)
        denied(worker,"v3_dispatch",q,s,g,ep)
        denied(rt,"v3_admit",k2,"api",uid(),global_id,"shared",None)
        call(worker,"v3_settle",q,"cancelled",None,None,"released",499,"cancelled",None,0.2,None)
        denied(rt,"v3_admit",D,"playground",uid(),global_id,"shared",None)
        call(auth,"v3_govern",O,"quota",DEV,None,None,None,None,8,70,70000,7)
        until=datetime.now(timezone.utc)
        report=db.execute("select count(*) from ownio.v3_report_rows(%s,%s,%s,null,null,null,%s,'api','cancelled',50)",(D,until-timedelta(days=1),until,key2)).fetchone()[0]
        assert report==1
        assert scalar(rt,"select count(*) from ownio.v3_report_rows(%s,%s,%s,null,null,null,%s,'api','cancelled',50)",(B,until-timedelta(days=1),until,key2))==0
        # Download is distinct from publishing or enabling a model.
        download=uid(); call(rt,"v3_download",B,download,s,"new-model:tag",None,300)
        call(worker,"v3_manage_step",download,g,ep,"dispatch")
        call(worker,"v3_manage_step",download,g,ep,"acknowledge")
        call(worker,"v3_manage_step",download,g,ep,"execute")
        denied(worker,"v3_manage_step",download,g,ep,"succeeded",digest(195),None)
        call(worker,"v3_manage_step",download,g,ep,"succeeded",digest(195),None,"sha256:"+digest(196))
        assert scalar(rt,"select count(*) from ownio.public_model_catalog")==1
        mark("key lifecycle, stale API verifier, mixed-route RPM override, filtered report, unknown-digest download evidence")
        # A platform queued-cancel snapshots actual targets independently of
        # unresolved routine commands and requires terminal per-target evidence.
        routine=uid(); call(rt,"v3_manage",B,routine,s,"runtime.start",None,None,60)
        target=uid(); call(rt,"v3_admit",D,"playground",target,global_id,"shared",None)
        cancel=uid(); call(rt,"v3_emergency_submit",O,cancel,"platform",None,"cancel_queued",None)
        call(worker,"v3_emergency_step",cancel,None,None,"dispatch")
        call(worker,"v3_emergency_step",cancel,None,None,"acknowledge")
        denied(worker,"v3_emergency_step",cancel,None,None,"succeeded",digest(197))
        call(worker,"v3_settle",target,"cancelled",None,None,"released",499,"cancelled",None,0.1,None)
        call(worker,"v3_emergency_step",cancel,None,None,"succeeded",digest(197))
        assert scalar(db,"select terminal_outcome from emergency_targets where command_id=%s and request_id=%s",(cancel,target))=="cancelled"
        # Preserve the existing scenario and operation across the forward
        # migration; execute its original cancellation assertion on 006.
        check_forward_grant(db,rt,auth,(rt,boot,reg,worker,clean))
        call(rt,"v3_manage_cancel",B,routine)
        mark("emergency per-target cancellation independent of routine slot")

        def cancelled(ident):
            assert db.execute("""SELECT state,dispatched_at,ended_at=cancellation_requested_at,
                cancellation_requested_at>=created_at,failure_code,verified
                FROM management_operations WHERE id=%s""",(ident,)).fetchone()==(
                    "cancelled",None,True,True,"cancelled",False)
            assert db.execute("""SELECT actor,target_kind,visibility,result,event_stage,attribution_complete
                FROM audit WHERE action='runtime.cancel' AND target_uuid=%s""",(ident,)).fetchall()==[
                    (BOB,"operation","private","ok","mutation",True)]
            assert db.execute("""SELECT l.account FROM audit_accounts l JOIN audit a ON a.id=l.audit_id
                WHERE a.action='runtime.cancel' AND a.target_uuid=%s""",(ident,)).fetchall()==[(BOB,)]

        cancelled(routine)
        call(worker,"v3_ready",s,g,ep,digest(181),[global_id,private],digest(185))
        # Restricted logins, actual SQL transitions, no clock mocking.
        for n in range(250):
            ident=uid()
            call(rt,"v3_manage",B,ident,s,"runtime.start",None,None,60)
            if n==0:
                denied(rt,"v3_manage_cancel",O,ident)
                denied(rt,"v3_manage_cancel",D,ident)
                denied(rt,"v3_manage_cancel","invalid",ident)
                denied(worker,"v3_manage_cancel",B,ident)
                assert db.execute("""SELECT state,cancellation_requested_at,ended_at
                    FROM management_operations WHERE id=%s""",(ident,)).fetchone()==("submitted",None,None)
            call(rt,"v3_manage_cancel",B,ident)
            denied(rt,"v3_manage_cancel",B,ident)
            cancelled(ident)

        # Cancellation of dispatched work must remain a request, not a
        # fabricated terminal completion; the existing worker settles it.
        for n in range(25):
            ident=uid()
            call(rt,"v3_manage",B,ident,s,"runtime.start",None,None,60)
            call(worker,"v3_manage_step",ident,g,ep,"dispatch")
            call(worker,"v3_manage_step",ident,g,ep,"acknowledge")
            call(worker,"v3_manage_step",ident,g,ep,"execute")
            call(rt,"v3_manage_cancel",B,ident)
            assert db.execute("""SELECT state,ended_at,cancellation_requested_at>=started_at,failure_code,verified
                FROM management_operations WHERE id=%s""",(ident,)).fetchone()==("executing",None,True,None,False)
            denied(rt,"v3_manage_cancel",B,ident)
            call(worker,"v3_manage_step",ident,g,ep,"cancelled",digest(209),"cancelled")
            assert db.execute("""SELECT state,ended_at>=cancellation_requested_at,failure_code,verified
                FROM management_operations WHERE id=%s""",(ident,)).fetchone()==("cancelled",True,"cancelled",False)
            assert scalar(db,"SELECT count(*) FROM audit WHERE action='runtime.cancel' AND target_uuid=%s",(ident,))==1

        # Two authenticated runtime clients race the same pending operation.
        ident=uid(); call(rt,"v3_manage",B,ident,s,"runtime.start",None,None,60)
        def cancel_once(_):
            with connect("test_runtime") as client:
                try:
                    call(client,"v3_manage_cancel",B,ident)
                    return True
                except psycopg.Error as exc:
                    assert exc.sqlstate=="42501"
                    return False
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(cancel_once,range(2)))==[False,True]
        cancelled(ident)
        mark("006 restricted cancellations: 250 repeated pre-dispatch, 25 executing, migrated intent and concurrent duplicate; exact timestamps, scope and audit")

        # Hold the target row in a separate transaction; cancellation must
        # capture time after acquiring that lock rather than before waiting.
        from queue import Queue
        from time import monotonic, sleep
        held=uid(); call(rt,"v3_manage",B,held,s,"runtime.start",None,None,60)
        pid_queue=Queue()
        def cancel_locked():
            with connect("test_runtime") as client:
                pid_queue.put(client.info.backend_pid)
                call(client,"v3_manage_cancel",B,held)
        with ThreadPoolExecutor(1) as pool:
            with connect() as holder, holder.transaction():
                holder.execute("SELECT id FROM management_operations WHERE id=%s FOR UPDATE",(held,))
                future=pool.submit(cancel_locked)
                pid=pid_queue.get(timeout=5)
                deadline=monotonic()+5
                while monotonic()<deadline:
                    if scalar(db,"SELECT wait_event_type FROM pg_stat_activity WHERE pid=%s",(pid,))=="Lock":
                        break
                    sleep(.01)
                else:
                    raise AssertionError("Cancellation did not wait for target row")
                release_after=scalar(db,"SELECT clock_timestamp()")
            future.result(timeout=5)
        cancelled(held)
        assert scalar(db,"SELECT cancellation_requested_at >= %s FROM management_operations WHERE id=%s",(release_after,held))
        mark("006 cancellation timestamp captured after actual row-lock wait")



        # Nominal retention cannot erase uncertain operations, active
        # restrictions or an unresolved incident even when their audit expires.
        uncertain=uid()
        call(rt,"v3_manage",B,uncertain,s,"runtime.start",None,None,60)
        call(worker,"v3_manage_step",uncertain,g,ep,"dispatch")
        call(worker,"v3_manage_step",uncertain,g,ep,"uncertain")
        active=uid(); call(rt,"v3_restrict",O,active,"platform",None,"scheduling_pause")
        crit=uid(); call(worker,"v3_recovery_detect",crit,s,g,ep,None)
        # Platform pause suppresses automatic recovery. Retain this open record.
        assert scalar(db,"select state from runtime_recovery_incidents where id=%s",(crit,))=="suppressed"
        db.execute("update audit set at=now()-interval '181 days' where id=(select activation_audit_id from emergency_restrictions where id=%s)",(active,))
        db.execute("update notifications set created_at=now()-interval '31 days',read_at=null where id=%s",(notif,))
        db.execute("update management_operations set created_at=created_at-interval '100 days',expires_at=expires_at-interval '100 days',execution_deadline=execution_deadline-interval '100 days',dispatched_at=dispatched_at-interval '100 days',acknowledged_at=acknowledged_at-interval '100 days',started_at=started_at-interval '100 days',ended_at=ended_at-interval '100 days',uncertain_at=uncertain_at-interval '100 days' where id in (%s,%s)",(op,uncertain))
        stats=call(clean,"v3_retention",100)
        assert stats["operations"]==1 and stats["audit"]>=1 and stats["notifications"]>=1
        assert scalar(db,"select exists(select from management_operations where id=%s and state='uncertain')",(uncertain,))
        assert scalar(db,"select exists(select from emergency_restrictions where id=%s and released_at is null and activation_audit_id is null)",(active,))
        assert scalar(db,"select exists(select from runtime_recovery_incidents where id=%s and resolved_at is null)",(crit,))
        call(worker,"v3_manage_step",uncertain,g,ep,"failed",digest(186),"unknown_outcome")
        call(worker,"v3_restrict_health",active,None,None,digest(187))
        call(rt,"v3_release",O,active)
        call(worker,"v3_ready",s,g,ep,digest(181),[global_id,private],digest(188))
        call(worker,"v3_recovery_step",crit,g,ep,"manual_recovered",digest(189))
        mark("retention deletes verified terminal/audit/notification, preserves uncertain and active independently")
        # Expired enrollment plus terminal verified command, registry, incident,
        # and released restriction records follow their independent ages.
        db.execute("update server_enrollments set terminal_at=now()-interval '91 days' where id=%s",(expired,))
        db.execute("update runtime_recovery_incidents set detected_at=detected_at-interval '181 days',restart_not_before=restart_not_before-interval '181 days',attempt_started_at=attempt_started_at-interval '181 days',attempt_finished_at=attempt_finished_at-interval '181 days',readiness_verified_at=readiness_verified_at-interval '181 days',resolved_at=resolved_at-interval '181 days' where id=%s",(incident,))
        db.execute("update notifications set created_at=now()-interval '31 days',read_at=null where incident_id=%s",(incident,))
        db.execute("update emergency_commands set confirmed_at=confirmed_at-interval '181 days',created_at=created_at-interval '181 days',expires_at=expires_at-interval '181 days',dispatched_at=dispatched_at-interval '181 days',acknowledged_at=acknowledged_at-interval '181 days',ended_at=ended_at-interval '181 days',verified_at=verified_at-interval '181 days' where id=%s",(cmd,))
        db.execute("update emergency_restrictions set confirmed_at=confirmed_at-interval '181 days',activated_at=activated_at-interval '181 days',released_at=released_at-interval '181 days',health_verified_at=health_verified_at-interval '181 days' where id=%s",(res,))
        db.execute("update server_registry_operations set created_at=created_at-interval '91 days',ended_at=ended_at-interval '91 days',registry_verified_at=registry_verified_at-interval '91 days',sessions_fenced_at=sessions_fenced_at-interval '91 days' where id=%s",(rot,))
        # Terminal expired enrollment without a server safely ages out.
        stats=call(clean,"v3_retention",100)
        assert stats["incidents"]>=1 and stats["commands"]>=1 and stats["restrictions"]>=1 and stats["registry_operations"]>=1 and stats["enrollments"]>=1,stats
        assert scalar(db,"select count(*) from server_registry_operations where server_id=%s and authorization_epoch=%s",(s,ep))==1
        mark("independent enrollment, incident, emergency and registry retention; current evidence retained")


        # Race grace recovery vs purge, then reverse at exact expired boundary.
        call(auth,"v3_delete_authenticated",new,HASH)
        rv=digest(20); assert call(auth,"v3_login",new,HASH,rv)=="recovery"
        def lifecycle(pair):
            privilege,operation=pair
            with connect("test_"+privilege) as c:
                try:
                    call(c,operation,rv if operation=="v3_recover" else new)
                    return True
                except psycopg.Error as exc:
                    assert exc.sqlstate=="42501"; return False
        with ThreadPoolExecutor(2) as pool:
            assert list(pool.map(lifecycle,[("runtime","v3_recover"),("cleanup","v3_purge")]))==[True,False]
        call(auth,"v3_delete_authenticated",new,HASH)
        rv=digest(21); call(auth,"v3_login",new,HASH,rv)
        db.execute("update accounts set deletion_requested_at=now()-interval '360 hours',deletion_deadline=now() where id=%s",(new,))
        with ThreadPoolExecutor(2) as pool:
            assert list(pool.map(lifecycle,[("runtime","v3_recover"),("cleanup","v3_purge")]))==[False,True]
        mark("concurrent recovery/purge before and at deadline")

        # Foreign V3 detailed + archived request accounting survives physical
        # owner purge. A still-running request blocks purge even with valid proof.
        db.execute("update requests set admitted=%s,ended=%s where id=%s",(OLD,OLD,req))
        assert call(clean,"v3_archive",100)==1
        run=uid(); call(rt,"v3_admit",K,"api",run,global_id,"shared",None)
        call(worker,"v3_dispatch",run,s,g,ep)
        call(auth,"v3_delete_authenticated",BOB,HASH)
        db.execute("update accounts set deletion_requested_at=now()-interval '361 hours',deletion_deadline=now()-interval '1 hour' where id=%s",(BOB,))
        pg,pe=db.execute("select credential_generation,authorization_epoch from servers where id=%s",(s,)).fetchone()
        denied(reg,"v3_registry_begin",s,pg,pe,"purge",None)
        denied(clean,"v3_purge",BOB)
        call(worker,"v3_settle",run,"completed",25,5,"measured",200,None,"stop",1.5,1.0)
        job=call(reg,"v3_registry_begin",s,pg,pe,"purge",None)
        call(reg,"v3_registry_result",job,pg+1,pe+1,None,digest(190),"complete")
        call(clean,"v3_purge",BOB)
        assert db.execute("select account,key_id,server_id,configuration_id,model,charged,quota_scope,route_scope,outcome,identity_detached from requests where id=%s",(run,)).fetchone()==(DEV,KEY,None,global_id,"test-model",30,"standard","shared","completed",True)
        assert db.execute("select account,key_id,server_id,configuration_id,model,charged from analytics_daily where account=%s and charged=120",(DEV,)).fetchone()==(DEV,KEY,None,global_id,"test-model",120)
        assert scalar(db,"select count(*) from model_configurations where id=%s",(global_id,))==1
        assert scalar(db,"select count(*) from model_configurations where private_owner=%s",(BOB,))==0
        assert scalar(db,"select count(*) from retired_machine_commitments where commitment=sha256(convert_to(%s::text,'UTF8'))",(hw,))==1
        replay_token=digest(199); en=call(rt,"v3_enroll_issue",O,"retired replay",replay_token)
        denied(reg,"v3_enroll_consume",replay_token,uid(),hw,Jsonb({}),[])
        mark("unsettled-work purge gate, V3 foreign detail and archive detachment, retired hardware replay denied")
        assert versions(db)==[1,2,3,4,5,6,7]

    print("POPULATED CASE COMPLETE")
