"""Actual restricted-role HTTP smoke and policy tests, disposable cluster only."""
import os
import sys
from pathlib import Path
from uuid import UUID, uuid4
from tempfile import TemporaryDirectory
import psycopg
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from central.managed import identity as i
from central.managed.identity_http import create_identity_app
from central.managed.service import HASH
from gateway.keys import Fault

# SQL error detail can contain fixture row values. Emit only SQLSTATE.
def safe_failure(kind,value,tb):
    if isinstance(value,psycopg.Error):
        print('Database fixture failed, SQLSTATE='+str(value.sqlstate),file=sys.stderr)
    else:
        sys.__excepthook__(kind,value,tb)
sys.excepthook=safe_failure

base='host=127.0.0.1 port=56308 dbname=ownio_identity_test'
with psycopg.connect(base,user='agent',autocommit=True) as db:
    assert db.execute('show data_directory').fetchone()[0]==os.environ['OWNIO_V3_TEST_DATA']
    assert db.execute("select current_database(),inet_server_addr()::text,to_regnamespace('ownio') is null").fetchone()==('ownio_identity_test','127.0.0.1/32',True)
    for path in sorted((Path(__file__).resolve().parent.parent/'central/managed/migrations').glob('00*.sql')):
        with db.transaction(): db.execute(path.read_text())
        if path.name in ("002_console.sql","003_phase07.sql","004_contributor_governance.sql","005_inference_authorization.sql","006_management_cancellation.sql"):
            try: i.verify_v3(db)
            except Fault as exc: assert exc.code=="wrong_schema"
            else: raise AssertionError("Old schema accepted by identity client")
        if path.name=="003_phase07.sql":
            for login,role in [('runtime_test','ownio_runtime'),('auth_test','ownio_v3_auth'),('boot_test','ownio_v3_bootstrap'),('worker_test','ownio_v3_worker'),('registry_test','ownio_v3_registry'),('cleanup_test','ownio_v3_cleanup')]:
                db.execute(f'CREATE ROLE {login} LOGIN INHERIT'); db.execute(f'GRANT {role} TO {login}')
            with psycopg.connect(base,user='auth_test',autocommit=True) as auth:
                try: auth.execute('SELECT is_contributor FROM ownio.accounts')
                except psycopg.errors.InsufficientPrivilege as exc: assert exc.sqlstate=='42501'
                else: raise AssertionError('V3 permission restriction not reproduced')
            old=i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
            try: old.open()
            except Fault as exc: assert exc.code=='wrong_schema'
            else: old.close(); raise AssertionError('Startup accepted uncorrected V3')
    i.verify_v3(db)
    # Exact history, not merely a minimum migration version.
    db.execute('INSERT INTO ownio.migrations(version) VALUES(8)')
    try:
        try: i.verify_v3(db)
        except Fault as exc: assert exc.code=='wrong_schema'
        else: raise AssertionError('Unexpected schema accepted')
    finally: db.execute('DELETE FROM ownio.migrations WHERE version=8')
with psycopg.connect(base,user='auth_test',autocommit=True) as auth:
    auth.execute('SELECT is_contributor FROM ownio.accounts')
    assert not auth.execute("SELECT has_column_privilege(current_user,'ownio.accounts','is_contributor','SELECT WITH GRANT OPTION')").fetchone()[0]
    for query in ('SELECT * FROM ownio.accounts','SELECT is_admin FROM ownio.accounts',
                  'SELECT verifier FROM ownio.credentials','SELECT verifier FROM ownio.sessions',
                  'UPDATE ownio.accounts SET is_contributor=true'):
        try: auth.execute(query)
        except psycopg.errors.InsufficientPrivilege as exc: assert exc.sqlstate=='42501'
        else: raise AssertionError('Unexpected auth privilege')
for login in ('runtime_test','boot_test','worker_test'):
    with psycopg.connect(base,user=login) as db:
        try: db.execute('SELECT is_contributor FROM ownio.accounts')
        except psycopg.errors.InsufficientPrivilege as exc: assert exc.sqlstate=='42501'
        else: raise AssertionError('Unexpected cross-role contributor access')
print('PASS exact migration history, restricted V3 failure, V4 column grant and no broader access')
from unittest.mock import patch
from central.managed.identity_cli import execute
env={'OWNIO_DATABASE_URL':base+' user=runtime_test','OWNIO_AUTH_DATABASE_URL':base+' user=auth_test',
     'OWNIO_BOOTSTRAP_DATABASE_URL':base+' user=boot_test','OWNIO_WORKER_DATABASE_URL':base+' user=worker_test',
     'OWNIO_REGISTRY_DATABASE_URL':base+' user=registry_test','OWNIO_CLEANUP_DATABASE_URL':base+' user=cleanup_test'}
from central.managed import __main__ as cli
with TemporaryDirectory() as temp, patch.dict(os.environ,env), patch.object(cli,'ROOT',Path(temp)), patch.object(sys,'argv',['central.managed','bootstrap']), patch('builtins.input',return_value='ow'), patch('getpass.getpass',side_effect=['synthetic-owner-123','synthetic-owner-123']):
    cli.main()
    assert (Path(temp)/'managed').exists()

for p in i.PERMISSIONS:
    a={'id':1,'role':'developer','status':'active','is_admin':True,'permissions':[p]}
    assert i.allows(a,p)
    assert not any(i.allows(a,q) for q in i.PERMISSIONS-{p})
    assert not any(i.allows(a,q) for q in i.OWNER_ONLY)
    assert not i.allows(a,p,shared=False)
    assert not i.allows(a,p,{'id':2,'role':'owner'})
    assert not i.allows(a,p,{'id':2,'role':'developer','is_admin':True})
print('PASS all independent permission mappings and reserved authority denial')
store=i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
with TemporaryDirectory() as temp, TestClient(create_identity_app(store,Path(temp)),base_url='http://127.0.0.1:8000',client=('127.0.0.1',50000)) as c:
    def post(op,data=None,token=None,expected=200):
        r=c.post('/account/'+op,json=data or {},headers={'Authorization':'Bearer '+token} if token else {})
        assert r.status_code==expected,(op,r.status_code,r.text if op not in ('login','key-create') else '[redacted]')
        return r.json()
    assert c.app.state.runtime.server is None
    assert c.get('/health').json()==dict(alive=True,reachable=False,connected=False,ready=False,busy=False,recovery=False,database=True)
    assert c.get('/public/catalog').json()['state']=='unavailable'
    import time
    old_pid=store.pid
    with psycopg.connect(base,user='agent',autocommit=True) as db:
        assert db.execute('SELECT pg_terminate_backend(%s)',(old_pid,)).fetchone()[0]
    try: store.probe()
    except Fault: pass
    else: raise AssertionError('Killed leader accepted')
    while_until=time.monotonic()+8
    while time.monotonic()<while_until and not c.app.state.control.online:
        time.sleep(.1)
    assert c.app.state.control.online and store.pid!=old_pid and c.app.state.runtime.server is None
    print('PASS existing Central monitor recovered after actual idle leader loss')

    assert c.get('/v1/models',headers={'Authorization':'Bearer ownio_sk_'+'A'*43}).status_code==503
    owner=post('login',{'username':'ow','password':'synthetic-owner-123'})['session']
    post('register',{'username':'alice','display_name':'Alice','password':'synthetic-user-123','confirmation':'synthetic-user-123'})
    a=next(x for x in post('accounts',{},owner) if x['username']=='alice'); assert a['status']=='pending'
    post('login',{'username':'alice','password':'synthetic-user-123'},expected=401)
    post('review',{'id':a['id'],'status':'active'},owner)
    alice=post('login',{'username':'alice','password':'synthetic-user-123'})['session']
    assert post('me',{},alice)['username']=='alice'
    post('accounts',{},alice,403)
    post('profile',{'display_name':'Alice Changed'},alice)
    k=post('key-create',{'label':'Test Key'},alice); assert k['secret'].startswith('ownio_sk_')
    assert post('keys',{},alice)[0]['id']==k['id']
    post('key-rename',{'id':k['id'],'label':'Renamed'},alice)
    post('key-revoke',{'id':k['id']},owner,403)
    post('apply',{},alice)
    post('apply',{},alice,403)
    post('contribution',{'id':a['id'],'approve':True},owner)
    assert post('me',{},alice)['is_contributor']
    post('admin',{'id':a['id'],'enabled':True,'permissions':['accounts.view']},owner)
    post('me',{},alice,401)
    alice=post('login',{'username':'alice','password':'synthetic-user-123'})['session']
    aa=post('me',{},alice); assert aa['is_admin'] and aa['is_contributor']
    post('accounts',{},alice)
    post('quota',{'id':a['id'],'rpm':8},alice,400)
    post('quota',{'id':a['id'],'rpm':8,'daily':None,'tokens':None,'keys':None},alice,403)
    post('quota',{'id':a['id'],'rpm':8,'daily':None,'tokens':None,'keys':None},owner)
    assert post('usage',{},alice)['shared_rpm']==8
    for invalid in ({'id':None,'rpm':8,'daily':None,'tokens':None,'keys':None},
                    {'id':a['id'],'rpm':True,'daily':None,'tokens':None,'keys':None},
                    {'id':a['id'],'rpm':61,'daily':None,'tokens':None,'keys':None}):
        post('quota',invalid,owner,400)
    post('quota',{'id':a['id'],'rpm':None,'daily':91,'tokens':34000,'keys':4},owner)
    assert post('usage',{},alice)['shared_rpm']==3
    with psycopg.connect(base,user='agent') as db:
        assert db.execute('SELECT rpm,daily,tokens,keys FROM ownio.limits WHERE account=%s',(a['id'],)).fetchone()==(None,91,34000,4)
    post('quota',{'id':a['id'],'rpm':None,'daily':None,'tokens':None,'keys':None},owner)
    with psycopg.connect(base,user='agent') as db:
        assert db.execute('SELECT rpm,daily,tokens,keys FROM ownio.limits WHERE account=%s',(a['id'],)).fetchone()==(None,None,None,None)

    post('password',{'current':'incorrect','password':'new-synthetic-pass-123','confirmation':'new-synthetic-pass-123'},alice,401)
    post('delete',{'current':'synthetic-user-123'},alice)
    post('me',{},alice,401)
    rec=post('login',{'username':'alice','password':'synthetic-user-123'}); assert rec['purpose']=='recovery'
    post('keys',{},rec['session'],401)
    post('recovery-status',{},rec['session'])
    post('recover',{},rec['session'])
    post('me',{},rec['session'],401)
    alice=post('login',{'username':'alice','password':'synthetic-user-123'})['session']
    assert all(x['revoked'] for x in post('keys',{},alice))
    post('playground',{},alice,503)
    # Cross-origin and cookie security on real browser routes.
    origin={'Origin':'http://127.0.0.1:8000','X-Ownio-CSRF':'1'}
    r=c.post('/account/browser/login',json={'username':'alice','password':'synthetic-user-123'},headers={'Origin':'http://evil.invalid','X-Ownio-CSRF':'1'}); assert r.status_code==403
    r=c.post('/account/browser/login',json={'username':'alice','password':'synthetic-user-123'},headers=origin); assert r.status_code==200 and 'session' not in r.json() and 'HttpOnly' in r.headers['set-cookie'] and 'SameSite=strict' in r.headers['set-cookie']
    assert c.post('/account/browser/me',json={},headers=origin).status_code==200
    assert c.post('/account/browser/logout',json={},headers=origin).status_code==200
    post('logout',{},alice); post('me',{},alice,401)
    post('register',{'username':'bob','display_name':'Bob','password':'synthetic-second-123','confirmation':'synthetic-second-123'})
    bob=next(x for x in post('accounts',{},owner) if x['username']=='bob')
    post('review',{'id':bob['id'],'status':'active'},owner)
    post('review',{'id':bob['id'],'status':'suspended'},owner)
    post('login',{'username':'bob','password':'synthetic-second-123'},expected=401)
    post('delete-authenticated',{'username':'bob','password':'incorrect'},expected=401)
    post('delete-authenticated',{'username':'bob','password':'synthetic-second-123'})
    br=post('login',{'username':'bob','password':'synthetic-second-123'})
    assert br['purpose']=='recovery'
    post('recover',{},br['session'])
    assert next(x for x in post('accounts',{},owner) if x['username']=='bob')['status']=='suspended'
    post('login',{'username':'bob','password':'synthetic-second-123'},expected=401)
    post('delete',{'current':'synthetic-owner-123'},owner,403)
    alice=post('login',{'username':'alice','password':'synthetic-user-123'})['session']
    post('review',{'id':a['id'],'status':'suspended'},alice,403)
    post('contribution',{'id':a['id'],'approve':False,'decision':'reject'},owner,403)
    post('contribution',{'id':a['id'],'approve':False,'decision':'revoke'},owner)
    assert not post('me',{},alice)['is_contributor']
    post('apply',{},alice)
    post('contribution',{'id':a['id'],'approve':False,'decision':'revoke'},owner,403)
    post('contribution',{'id':a['id'],'approve':False,'decision':'reject'},owner)
    post('apply',{},alice)
    post('contribution',{'id':a['id'],'approve':True},owner)
    post('admin',{'id':a['id'],'enabled':False,'permissions':[]},owner)

    a2=next(x for x in post('accounts',{},owner) if x['username']=='alice')
    assert a2['is_contributor'] and not a2['is_admin']

print('PASS restricted role HTTP registration review authentication keys governance recovery and deferred-route fencing')

# Fresh real Central lifespan; independent permission/target tests and concurrent mutations.
from concurrent.futures import ThreadPoolExecutor
from central.managed.service import digest
from unittest.mock import patch
store=i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
with TemporaryDirectory() as temp, TestClient(create_identity_app(store,Path(temp)),base_url='http://127.0.0.1:8000',client=('127.0.0.1',50000)) as c:
    def post(op,data=None,token=None,expected=200):
        r=c.post('/account/'+op,json=data or {},headers={'Authorization':'Bearer '+token} if token else {})
        assert r.status_code==expected,(op,r.status_code,expected)
        return r.json()
    pw='synthetic-matrix-user-123'
    owner=post('login',{'username':'ow','password':'synthetic-owner-123'})['session']
    def add(name):
        post('register',{'username':name,'display_name':name,'password':pw,'confirmation':pw})
        return next(x['id'] for x in post('accounts',{},owner) if x['username']==name)
    def log(name):
        return post('login',{'username':name,'password':pw})['session']
    def grant(uid,perms):
        post('admin',{'id':uid,'enabled':True,'permissions':perms},owner)
    def review(uid,status,token=owner,expected=200):
        return post('review',{'id':uid,'status':status},token,expected)
    def contribute(uid,decision,token,expected=200):
        return post('contribution',{'id':uid,'approve':decision=='approve','decision':decision},token,expected)
    def denied_contribution_sql(uid,token,enabled):
        # A trusted auth caller cannot bypass SQL's own actor/target checks.
        with psycopg.connect(base,user='auth_test',autocommit=True) as db:
            try: db.execute("SELECT ownio.v3_govern(%s,'contribution',%s,NULL,%s)",(digest(token),uid,enabled))
            except psycopg.errors.InsufficientPrivilege as exc: assert exc.sqlstate=='42501'
            else: raise AssertionError('Unauthorized contributor SQL mutation')
    admin=add('matrixadmin'); victim=add('matrixvictim'); peer=add('matrixpeer'); pending=add('matrixpending')
    review(admin,'active'); review(peer,'active')
    grant(peer,[])
    grant(admin,['accounts.review']); a=log('matrixadmin')
    # Check that wrong permission stops before SQL mutation, using a traced
    # actual database call (no mocked authority or synthetic SQL grants).
    with patch.object(i,'call',wraps=i.call) as traced:
        review(victim,'suspended',a,403)
        assert not any('v3_govern' in str(call.args[1]) for call in traced.call_args_list)
    with psycopg.connect(base,user='auth_test',autocommit=True) as db:
        try: db.execute("SELECT ownio.v3_govern(%s,'review',%s,'suspended')",(digest(a),victim))
        except psycopg.errors.InsufficientPrivilege: pass
        else: raise AssertionError('SQL allowed wrong review/suspend authority')
    review(victim,'active',a); review(victim,'suspended',a,403)
    race=add('matrixrace')
    def concurrent_review(_):
        return c.post('/account/review',json={'id':race,'status':'active'},headers={'Authorization':'Bearer '+a}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(concurrent_review,range(2)))==[200,403]

    review(pending,'rejected',a)
    grant(admin,['accounts.suspend']); post('me',{},a,401); a=log('matrixadmin')
    review(victim,'suspended',a); review(victim,'active',a)
    review(peer,'suspended',a,403)
    owner_id=post('me',{},owner)['id']; review(owner_id,'suspended',a,403)
    review(admin,'suspended',a,403)
    # Distinct contributor review/revoke via actual SQL.
    v=log('matrixvictim')
    post('apply',{},v); grant(admin,['contributors.review']); a=log('matrixadmin')
    contribute(victim,'reject',a); post('apply',{},v)
    contribute(victim,'approve',a)
    contribute(victim,'revoke',a,403)
    contribute(victim,'reject',a,403)
    denied_contribution_sql(victim,a,False) # SQL checks actual revoke authority
    grant(admin,['contributors.revoke']); a=log('matrixadmin')
    contribute(victim,'reject',a,403)
    def concurrent_revoke(_):
        return c.post('/account/contribution',json={'id':victim,'approve':False,'decision':'revoke'},headers={'Authorization':'Bearer '+a}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(concurrent_revoke,range(2)))==[200,403]
    assert not post('me',{},v)['is_contributor']
    post('apply',{},v)
    contribute(victim,'revoke',a,403)
    denied_contribution_sql(victim,a,False) # SQL checks actual review authority
    contribute(victim,'revoke',owner,403)
    contribute(victim,'reject',owner)
    post('apply',{},v)
    grant(admin,['contributors.review','contributors.revoke']); a=log('matrixadmin')
    # No view permission is required. Wrong action is rejected even with both
    # authorities, including when an approval races a pending rejection.
    post('applications',{},a,403)
    contribute(victim,'revoke',a,403)
    contribute(victim,'reject',v,403)
    denied_contribution_sql(victim,v,False)
    peer_token=log('matrixpeer')
    post('apply',{},peer_token)
    contribute(peer,'reject',a,403)
    denied_contribution_sql(peer,a,False)
    contribute(peer,'reject',owner)
    def decision_request(decision):
        return c.post('/account/contribution',json={'id':victim,'approve':decision=='approve','decision':decision},headers={'Authorization':'Bearer '+a}).status_code
    def contributor_state():
        with psycopg.connect(base,user='agent') as db:
            return db.execute('SELECT u.is_contributor, p.status FROM ownio.accounts u JOIN ownio.applications p ON p.account=u.id WHERE u.id=%s',(victim,)).fetchone()
    def change_count():
        with psycopg.connect(base,user='agent') as db:
            return db.execute("SELECT count(*) FROM ownio.audit WHERE action='contributor.change' AND target_uuid=%s",(victim,)).fetchone()[0]
    before=change_count()
    with ThreadPoolExecutor(max_workers=2) as pool:
        approved,rejected=pool.map(decision_request,('approve','reject'))
    assert sorted((approved,rejected))==[200,403]
    assert contributor_state()==((True,'approved') if approved==200 else (False,'rejected'))
    assert change_count()==before+1
    if rejected==200:
        post('apply',{},v); contribute(victim,'approve',a)
    contribute(victim,'reject',a,403)
    contribute(victim,'approve',a,403)
    contribute(victim,'revoke',v,403)
    before=change_count()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(decision_request,('revoke','revoke')))==[200,403]
    assert contributor_state()==(False,'rejected') and change_count()==before+1
    post('apply',{},v)
    before=change_count()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(decision_request,('reject','reject')))==[200,403]
    assert contributor_state()==(False,'rejected') and change_count()==before+1
    post('apply',{},v)
    stale=a
    grant(admin,[]); a=log('matrixadmin')
    post('me',{},stale,401)
    denied_contribution_sql(victim,stale,False)
    denied_contribution_sql(victim,a,False)
    contribute(victim,'reject',a,403)
    contribute(victim,'revoke',a,403)
    assert contributor_state()==(False,'pending')
    contribute(victim,'approve',owner)
    contribute(victim,'revoke',a,403)
    contribute(victim,'reject',owner,403)
    contribute(victim,'revoke',owner)
    assert contributor_state()==(False,'rejected')
    print('PASS Owner and dual/single/no-permission contributor decisions, wrong-state denial, concurrent approval/rejection/revocation and single audit mutation')
    post('accounts',{},a,403); post('quota-target',{'id':victim},a,403)
    post('reset',{'id':victim,'password':'synthetic-reset-123','confirmation':'synthetic-reset-123'},a,403)
    grant(admin,['quotas.view','audit.view','contributors.view']); a=log('matrixadmin')
    post('accounts',{},a,403)
    post('quota-target',{'id':victim},a)
    post('quota',{'id':victim,'rpm':2,'daily':20,'tokens':10000,'keys':2},a,403)
    assert all(x['visibility'] in ('shared','platform') for x in post('audit',{},a))
    post('applications',{},a)
    grant(admin,['quotas.modify']); a=log('matrixadmin')
    post('quota-target',{'id':victim},a,403)
    post('quota',{'id':victim,'rpm':2,'daily':20,'tokens':10000,'keys':2},a)
    post('audit',{},a,403)

    # Invalid shape or claimed authority never becomes a proof.
    post('register',{'username':'fake','display_name':'Fake','password':pw,'confirmation':pw,'role':'owner'},expected=400)
    post('login',{'username':'matrixvictim','password':pw,'password_hash':'forged'},expected=400)
    post('login',{'username':'matrixvictim','password':'wrong'},expected=401)
    post('login',{'username':'nobody','password':'wrong'},expected=401)
    post('quota',{'id':victim,'rpm':2,'daily':20,'tokens':10000,'keys':2},owner)
    def create(n):
        return c.post('/account/key-create',json={'label':f'Concurrent {n}'},headers={'Authorization':'Bearer '+v})
    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses=sorted(r.status_code for r in pool.map(create,range(4)))
    assert statuses==[200,200,403,403],statuses
    keys=post('keys',{},v); assert len(keys)==2 and all('verifier' not in k and 'secret' not in k for k in keys)
    post('key-rename',{'id':keys[0]['id'],'label':'Cross account'},a,403)
    post('key-revoke',{'id':keys[0]['id']},a,403)
    # Actual session expiry and stale password proof; no secrets logged.
    with psycopg.connect(base,user='agent',autocommit=True) as db:
        db.execute("UPDATE ownio.sessions SET expires=clock_timestamp()-interval '1 second' WHERE verifier=%s",(digest(v),))
    post('me',{},v,401); v=log('matrixvictim')
    old=i.proof(store,uid=UUID(victim),raw=pw)['password_hash']
    other=log('matrixvictim')
    post('password',{'current':pw,'password':'synthetic-replaced-123','confirmation':'synthetic-replaced-123'},v)
    post('me',{},other,401)
    with psycopg.connect(base,user='auth_test',autocommit=True) as db:
        try: db.execute('SELECT ownio.v3_login(%s,%s,%s)',(victim,old,'a'*64))
        except psycopg.errors.InsufficientPrivilege: pass
        else: raise AssertionError('Stale password proof accepted')
    # Actual reset revokes previously active credentials and sessions.
    post('reset',{'id':victim,'password':'synthetic-reset-123','confirmation':'synthetic-reset-123'},owner)
    post('me',{},v,401)
    v=post('login',{'username':'matrixvictim','password':'synthetic-reset-123'})['session']
    assert all(k['revoked'] for k in post('keys',{},v))
    # HTTP CSRF, Host, origin and credential confusion are rejected.
    origin={'Origin':'http://127.0.0.1:8000','X-Ownio-CSRF':'1'}
    for bad in ({'Host':'evil.invalid'},{'X-Ownio-CSRF':'0'},{'Sec-Fetch-Site':'cross-site'},{'Authorization':'Bearer '+v}):
        assert c.post('/account/browser/me',json={},headers={**origin,**bad}).status_code==403
    assert c.post('/account/me',json={},headers={'Authorization':'Bearer ownio_sk_'+'a'*43}).status_code==401
    assert c.post('/account/me',json={},headers={'Authorization':'Bearer '+v,**origin}).status_code==403
    assert post('catalog',{},v)['state']=='unavailable'
    post('delete',{'current':'synthetic-reset-123'},v)
    rec=post('login',{'username':'matrixvictim','password':'synthetic-reset-123'})['session']
    def concurrent_recover(_):
        return c.post('/account/recover',json={},headers={'Authorization':'Bearer '+rec}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(concurrent_recover,range(2)))==[200,403]
    post('me',{},rec,401)
    v=post('login',{'username':'matrixvictim','password':'synthetic-reset-123'})['session']
    def concurrent_delete(_):
        return c.post('/account/delete',json={'current':'synthetic-reset-123'},headers={'Authorization':'Bearer '+v}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes=sorted(pool.map(concurrent_delete,range(2)))
        assert codes in ([200,401],[200,403]),codes
    rec=post('login',{'username':'matrixvictim','password':'synthetic-reset-123'})['session']
    with psycopg.connect(base,user='agent',autocommit=True) as db:
        db.execute("UPDATE ownio.accounts SET deletion_requested_at=statement_timestamp()-interval '360 hours',deletion_deadline=statement_timestamp() WHERE id=%s",(victim,))
    # Deadline is the DB clock, not client time; expired recovery cannot undo deletion.
    post('recover',{},rec,403)
    post('login',{'username':'matrixvictim','password':'synthetic-reset-123'},expected=401)
    assert post('me',{},owner)['role']=='owner'
    owner_key=post('key-create',{'label':'Offline recovery test'},owner)['id']
print('PASS real restricted independent permissions, concurrent key cap, revocations, stale proof, expiry, quota and CSRF/credential boundaries')

# Real browser, with an exclusively prebound loopback socket. Never attach
# to another process. No connector listener or physical inference.
if os.environ.get('OWNIO_CHROMIUM'):
    import socket, subprocess, threading, time, uvicorn
    with TemporaryDirectory() as temp, socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        sock.bind(('127.0.0.1',8000)); sock.listen()
        browser_store=i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
        app=create_identity_app(browser_store,Path(temp))
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=8000,access_log=False,log_level='critical',proxy_headers=False))
        thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started: break
                if not thread.is_alive(): break
                time.sleep(.05)
            assert server.started and thread.is_alive()
            subprocess.run(['node','tests/phase07-identity-browser.mjs'],cwd=Path(__file__).resolve().parent.parent/'frontend',check=True,timeout=60)
        finally:
            server.should_exit=True
            thread.join(12)
            assert not thread.is_alive()
else:
    print('NOT RUN Chromium V3 browser (set OWNIO_CHROMIUM to an installed executable)')

from unittest.mock import patch
from central.managed.identity_cli import execute
with TemporaryDirectory() as temp, patch.dict(os.environ,env), patch.object(cli,'ROOT',Path(temp)):
    with patch.object(sys,'argv',['central.managed','check']):
        cli.main()
    with patch.object(sys,'argv',['central.managed','recover-owner']),patch('builtins.input',return_value='ow'),patch('getpass.getpass',side_effect=['synthetic-owner-new-123','synthetic-owner-new-123']):
        cli.main()
    check_store=i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
    check_store.open()
    try:
        try: i.action(check_store,owner,'me',{})
        except Fault as e: assert e.code=='invalid_session'
        else: raise AssertionError('Old owner session survived')
        new=i.login(check_store,{'username':'ow','password':'synthetic-owner-new-123'})['session']
        assert any(str(k['id'])==owner_key and k['revoked'] for k in i.action(check_store,new,'keys',{}))
    finally: check_store.close()
print('PASS separate offline check and owner recovery authority')
# Refuse a migration/owner identity and a misconfigured role pair.
try:
    wrong=i.IdentityStore(base+' user=agent',base+' user=auth_test',base+' user=worker_test'); wrong.open()
except Fault as exc: assert exc.code=='invalid_database_authority'
else: wrong.close(); raise AssertionError('Privileged runtime accepted')
try: i.IdentityStore(base+' user=runtime_test',base+' user=runtime_test',base+' user=worker_test')
except Fault: pass
else: raise AssertionError('Shared login accepted')
print('PASS privileged or shared runtime identities rejected')
# A version marker alone does not certify the critical new grant.
with psycopg.connect(base,user='agent',autocommit=True) as db:
    db.execute('REVOKE SELECT (is_contributor) ON ownio.accounts FROM ownio_v3_auth')
    try:
        missing=i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
        try: missing.open()
        except Fault as exc: assert exc.code=='invalid_database_authority'
        else: missing.close(); raise AssertionError('Startup accepted missing correction grant')
    finally: db.execute('GRANT SELECT (is_contributor) ON ownio.accounts TO ownio_v3_auth')
print('PASS exact history alone cannot bypass corrected auth role validation')

# A killed dedicated leader must never enable V2 writes or replay a request.
from central.managed.service import digest
def fresh(): return i.IdentityStore(base+' user=runtime_test',base+' user=auth_test',base+' user=worker_test')
s=fresh(); s.open()
old=s.pid
with psycopg.connect(base,user='agent',autocommit=True) as db:
    assert db.execute('SELECT pg_terminate_backend(%s)',(old,)).fetchone()[0]
try: s.probe()
except Fault as e: assert e.code=='central_lease_lost'
else: raise AssertionError('Lost leader accepted')
s.recover_idle(); assert not s.lost.is_set() and s.pid!=old
with psycopg.connect(base,user='worker_test') as db:
    assert db.execute('SELECT count(*) FROM ownio.requests WHERE ended IS NULL').fetchone()[0]==0
    try: db.execute('SELECT verifier FROM ownio.credentials')
    except psycopg.errors.InsufficientPrivilege: pass
    else: raise AssertionError('Worker accessed credential verifier')
with psycopg.connect(base,user='agent',autocommit=True) as db:
    aid=db.execute("SELECT id FROM ownio.accounts WHERE username='alice'").fetchone()[0]
    kid=db.execute('SELECT id FROM ownio.credentials WHERE account=%s LIMIT 1',(aid,)).fetchone()[0]
    rid=uuid4()
    db.execute('SELECT pg_terminate_backend(%s)',(s.pid,))
    db.execute("""INSERT INTO ownio.requests(id,account,key_id,model,outcome,charged,provenance,source)
        VALUES(%s,%s,%s,'synthetic-model','queued',5120,'reserved','api')""",(rid,aid,kid))
try: s.probe()
except Fault: pass
try: s.recover_idle()
except Fault as e: assert e.code=='unfinished_work',e.code
else: raise AssertionError('Unfinished request accepted')
assert s.lost.is_set()
s.close()
with psycopg.connect(base,user='agent',autocommit=True) as db:
    assert db.execute('SELECT ended,outcome,charged FROM ownio.requests WHERE id=%s',(rid,)).fetchone()==(None,'queued',5120)
s=fresh()
try: s.open()
except Fault as e: assert e.code=='unfinished_work'
else: s.close(); raise AssertionError('Startup with unfinished work accepted')
print('PASS restricted worker idle recovery, leadership loss, unfinished startup and recovery refusal, no replay or accounting mutation')
