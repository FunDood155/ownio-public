"""V3 account-only boundary. Fleet admission and control remain unavailable.

V2 service is retained for the predecessor regression harness; never route V3
requests through it. All SQL below is fixed, bound and role-specific.
"""
import re
from contextlib import contextmanager
import secrets
from uuid import uuid4

import psycopg
from argon2.exceptions import VerificationError
from psycopg.conninfo import conninfo_to_dict

from gateway.keys import Fault
from .db import Store, configured, HOLDER, LOCK
from uuid import UUID
from .service import HASH, DUMMY, check, digest, username, password

PERMISSIONS = frozenset('accounts.view accounts.review accounts.suspend accounts.reset contributors.view contributors.review contributors.revoke servers.view_shared servers.monitor_shared servers.control_shared quotas.view quotas.modify analytics.view requests.view_global audit.view'.split())
OWNER_ONLY = frozenset('admin.appoint admin.permissions machine.approve model.approve_shared private.spectate platform.maintenance emergency.global owner.credentials'.split())
SCHEMA_VERSION = 7
CAPABILITIES = ('ownio_runtime','ownio_v3_auth','ownio_v3_bootstrap','ownio_v3_registry','ownio_v3_worker','ownio_v3_cleanup','ownio_v3_writer')


def allows(actor, permission, target=None, *, shared=True):
    if not actor or actor.get('status') != 'active':
        return False
    if permission in OWNER_ONLY:
        return actor['role'] == 'owner'
    if permission == 'emergency.local':
        return target is not None and target.get('account') == actor['id'] and (actor['role'] == 'owner' or actor.get('is_contributor'))
    if permission not in PERMISSIONS or not shared:
        return False
    if target is not None and (target.get('role') == 'owner' or target.get('id') == actor['id'] or (target.get('is_admin') and actor['role'] != 'owner')):
        return False
    return actor['role'] == 'owner' or (actor.get('is_admin') and permission in actor.get('permissions', ()))


def verify_v3(db):
    row = db.execute('SELECT array_agg(version ORDER BY version) versions FROM ownio.migrations').fetchone()
    check((row['versions'] if isinstance(row, dict) else row[0]) == list(range(1, SCHEMA_VERSION + 1)), 503, 'wrong_schema')


# Exact V7 application capability matrix (001–007 grant contracts).
# Startup/reconnect validates every effective function and column privilege;
# hot paths retain the smaller role/credential/critical-function checks.
EXECUTE = {
    "ownio_runtime": frozenset("""v3_profile v3_logout v3_key v3_apply v3_recover v3_enroll_issue v3_enroll_review v3_enroll_cancel
    v3_model_create v3_model_review v3_model_policy v3_server_preference v3_admit v3_manage v3_manage_cancel
    v3_restrict v3_release v3_emergency_submit v3_control v3_notifications v3_notification_read v3_personal_daily
    v3_fleet_daily v3_review_legacy v3_audit_feed v3_history v3_models v3_servers v3_incidents v3_whoami
    v3_accounts v3_keys v3_quota v3_recovery_status v3_registry_request v3_shared_control v3_applications
    v3_quota_target v3_global_history v3_server_inventory v3_model_submission v3_model_decision v3_model_reviews
    v3_enrollment_status v3_download v3_report_rows v3_api_scope v3_my_application v3_quota_usage v3_global_history_measured""".split()),
    "ownio_v3_auth": frozenset("v3_register v3_login v3_password v3_delete v3_delete_authenticated v3_govern".split()),
    "ownio_v3_bootstrap": frozenset("v3_register v3_owner_recovery".split()),
    "ownio_v3_registry": frozenset("v3_enroll_consume v3_registry_begin v3_registry_result v3_registry_retire v3_registry_orphan v3_legacy_hardware".split()),
    "ownio_v3_worker": frozenset("v3_ready v3_dispatch v3_settle v3_manage_step v3_emergency_step v3_restrict_health v3_recovery_detect v3_recovery_step v3_retire_restriction v3_connector_presence".split()),
    "ownio_v3_cleanup": frozenset("v3_archive v3_retention v3_purge".split()),
}
FULL_READ = {
    "ownio_runtime": frozenset("migrations controls legacy_model_aliases public_model_catalog".split()),
    "ownio_v3_registry": frozenset("server_registry_operations registry_orphans server_enrollments".split()),
    "ownio_v3_worker": frozenset("management_operations runtime_recovery_incidents emergency_commands emergency_targets emergency_restrictions server_model_policies model_configurations server_ready_models controls".split()),
}
COLUMN_READ = {
    "ownio_v3_auth": {"accounts": frozenset("id username password_hash role status is_contributor".split())},
    "ownio_v3_registry": {"servers": frozenset("id account binding credential_generation authorization_epoch provisioning_state approval_state state hardware_digest".split())},
    "ownio_v3_worker": {
        "requests": frozenset("id account key_id server_id model admitted ended outcome source quota_scope route_scope configuration_id intended_server dispatch_generation dispatch_epoch".split()),
        "servers": frozenset("id account state sharing_mode provisioning_state approval_state credential_generation authorization_epoch ready_until".split())},
    "ownio_v3_cleanup": {"accounts": frozenset("id status deletion_deadline".split())},
}


def exact_authority(db, expected):
    funcs = db.execute("""SELECT proname,prosecdef,pg_get_userbyid(proowner) owner,
        has_function_privilege(current_user,oid,'EXECUTE') allowed,
        has_function_privilege(current_user,oid,'EXECUTE WITH GRANT OPTION') delegable
        FROM pg_proc WHERE pronamespace='ownio'::regnamespace""").fetchall()
    allow = EXECUTE[expected]
    actual = [r for r in funcs if r["allowed"]]
    check(len(actual)==len(allow) and {r["proname"] for r in actual}==allow and
          all(r["prosecdef"] and r["owner"]=="ownio_v3_writer" and not r["delegable"] for r in actual),
          503,"invalid_database_authority")
    columns = db.execute("""SELECT c.relname,a.attname,has_column_privilege(current_user,c.oid,a.attnum,'SELECT') allowed,
        has_column_privilege(current_user,c.oid,a.attnum,'SELECT WITH GRANT OPTION') delegable
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        WHERE c.relnamespace='ownio'::regnamespace AND c.relkind IN ('r','p','v','m','f')
        AND a.attnum>0 AND NOT a.attisdropped""").fetchall()
    full=FULL_READ.get(expected,())
    partial=COLUMN_READ.get(expected,{})
    check(all(not r["delegable"] and r["allowed"]==(r["relname"] in full or r["attname"] in partial.get(r["relname"],()))
              for r in columns),503,"invalid_database_authority")
    check(not db.execute("""SELECT EXISTS(SELECT FROM pg_class c WHERE c.relnamespace='ownio'::regnamespace
        AND c.relkind='S' AND has_sequence_privilege(current_user,c.oid,'USAGE,SELECT,UPDATE')) AS allowed""").fetchone()["allowed"],
          503,"invalid_database_authority")


def role_check(db, expected, *, complete=False):
    row = db.execute('''SELECT current_user AS name, current_user=session_user AS direct,
       rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR rolreplication AS elevated,
       has_schema_privilege(current_user,'ownio','CREATE') AS schema_create,
       EXISTS(SELECT FROM pg_roles WHERE rolname IN ('pg_read_all_data','pg_write_all_data','pg_read_server_files','pg_write_server_files','pg_execute_server_program','pg_signal_backend') AND pg_has_role(current_user,oid,'MEMBER')) AS broad,
       ARRAY(SELECT r FROM unnest(%s::text[]) r WHERE pg_has_role(current_user,r,'MEMBER')) AS memberships
       FROM pg_roles WHERE rolname=current_user''', (list(CAPABILITIES),)).fetchone()
    check(row and row['direct'] and not row['elevated'] and not row['schema_create'] and not row['broad'] and row['memberships'] == [expected],503,'invalid_database_authority')
    access = db.execute("""SELECT EXISTS(SELECT FROM pg_class c WHERE c.relnamespace='ownio'::regnamespace AND c.relkind IN ('r','p','v') AND (has_table_privilege(current_user,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES') OR has_any_column_privilege(current_user,c.oid,'INSERT,UPDATE,REFERENCES'))) AS writes,
        has_column_privilege(current_user,'ownio.credentials','verifier','SELECT') AS key_read,
        has_column_privilege(current_user,'ownio.sessions','verifier','SELECT') AS session_read,
        has_column_privilege(current_user,'ownio.accounts','password_hash','SELECT') AS password_read,
        has_column_privilege(current_user,'ownio.accounts','is_contributor','SELECT') AS contributor_read""").fetchone()
    check(not access['writes'] and not access['key_read'] and not access['session_read'] and access['password_read']==(expected=='ownio_v3_auth') and access['contributor_read']==(expected=='ownio_v3_auth'),503,'invalid_database_authority')
    # Reject accidental cross-capability EXECUTE grants, not just role names.
    functions = {
        'ownio.v3_govern(text,text,uuid,text,boolean,text[],text,integer,integer,integer,integer)': {'ownio_v3_auth'},
        'ownio.v3_login(uuid,text,text)': {'ownio_v3_auth'},
        'ownio.v3_owner_recovery(uuid,text)': {'ownio_v3_bootstrap'},
        'ownio.v3_register(text,text,text,boolean)': {'ownio_v3_auth','ownio_v3_bootstrap'},
        'ownio.v3_api_scope(text)': {'ownio_runtime'},
        'ownio.v3_eligible(ownio.accounts,ownio.servers,uuid,text)': set(),
        'ownio.v3_admit(text,text,uuid,uuid,text,uuid)': {'ownio_runtime'},
        'ownio.v3_registry_begin(uuid,bigint,bigint,text,text)': {'ownio_v3_registry'},
        'ownio.v3_dispatch(uuid,uuid,bigint,bigint)': {'ownio_v3_worker'},
        'ownio.v3_request_actor(text,text)': set(),
        'ownio.v3_archive(integer)': {'ownio_v3_cleanup'},
        'ownio.v3_retention(integer)': {'ownio_v3_cleanup'},
        'ownio.v3_purge(uuid)': {'ownio_v3_cleanup'},
        'ownio.v3_whoami(text)': {'ownio_runtime'},
        'ownio.v3_my_application(text)': {'ownio_runtime'},
        'ownio.v3_quota_usage(text,uuid)': {'ownio_runtime'},
        'ownio.v3_global_history_measured(text,timestamptz,uuid,integer)': {'ownio_runtime'},
    }
    grants=db.execute("SELECT signature,has_function_privilege(current_user,signature,'EXECUTE') AS permitted FROM unnest(%s::text[]) signature",(list(functions),)).fetchall()
    check(len(grants)==len(functions) and all(r['permitted']==(expected in functions[r['signature']]) for r in grants),503,'invalid_database_authority')
    if complete:
        exact_authority(db, expected)
    return row['name']


class IdentityStore(Store):
    """Account-only leader; no V2 startup repair or request replay."""
    def __init__(self, runtime_url, auth_url, worker_url):
        super().__init__(runtime_url)
        self.auth = Store(auth_url, max_size=2)
        self.recovery_worker = Store(worker_url)
        configs = list(map(conninfo_to_dict, (runtime_url,auth_url,worker_url)))
        a = configs[0]
        check(all(all(a.get(k)==c.get(k) for k in ('host','port','dbname','sslmode')) for c in configs),503,'database_identity_mismatch')
        check(all(c.get('user') for c in configs) and len({c['user'] for c in configs})==3,503,'invalid_database_authority')
        check(all(c.get('host') and c.get('dbname') and ',' not in c['host'] and (c['host'] in ('127.0.0.1','::1') or c.get('sslmode')=='verify-full') for c in configs),503,'invalid_database_connection')

    @classmethod
    def from_config(cls):
        return cls(configured('OWNIO_DATABASE_URL'),configured('OWNIO_AUTH_DATABASE_URL'),
                   configured('OWNIO_WORKER_DATABASE_URL'))

    def candidate_guard(self, db):
        # Never temporarily clear the loss fence to validate a candidate.
        identity = self.identity
        check(identity and not self.leader.closed and db.execute(
            HOLDER + " AND a.pid=%s AND a.application_name=%s AND a.datid=%s",
            (LOCK, identity[0], identity[1], identity[2])).fetchone(),
            503,'central_lease_lost')

    def verify_candidate(self):
        with self.pool.connection() as db, db.transaction():
            db.execute("SET LOCAL statement_timeout='4s'")
            self.candidate_guard(db)
            verify_v3(db)
            runtime = role_check(db,'ownio_runtime',complete=True)
        with self.auth.tx() as db:
            self.candidate_guard(db)
            auth = role_check(db,'ownio_v3_auth',complete=True)
        with self.recovery_worker.tx() as db:
            db.execute("SET TRANSACTION READ ONLY")
            self.candidate_guard(db)
            worker = role_check(db,'ownio_v3_worker',complete=True)
            check(len({runtime,auth,worker})==3,503,'invalid_database_authority')
            db.execute('SELECT pg_advisory_xact_lock(60500432)')

            self.verify_operations(db)
            check(not db.execute('SELECT 1 FROM ownio.servers WHERE ready_until>clock_timestamp() LIMIT 1').fetchone(),503,'unfinished_operations')
            self.verify_requests(db)
            self.candidate_guard(db)
        self.probe()

    def verify_operations(self, db):
        for table, condition in (
            ('management_operations',"ended_at IS NULL"),
            ('emergency_commands',"ended_at IS NULL"),
            ('runtime_recovery_incidents',"state NOT IN ('resolved','suppressed')"),
        ):
            check(not db.execute(f'SELECT 1 FROM ownio.{table} WHERE {condition} LIMIT 1').fetchone(),503,'unfinished_operations')

    def verify_requests(self, db):
        check(not db.execute('SELECT 1 FROM ownio.requests WHERE ended IS NULL LIMIT 1').fetchone(),503,'unfinished_work')

    def open(self):
        self.managed=True
        self.lost.set()
        self.pool.open()
        self.auth.pool.open()
        self.recovery_worker.pool.open()
        try:
            self._claim()
            self.verify_candidate()
            self.lost.clear()
        except Exception:
            self.close()
            raise

    def recover_idle(self):
        self.lost.set()
        self._release_leader()
        try:
            self._claim()
            self.verify_candidate()
            self.lost.clear()
        except Exception:
            self._release_leader()
            raise

    def close(self):
        self.lost.set()
        self.auth.close()
        self.recovery_worker.close()
        super().close()

    @contextmanager
    def auth_tx(self):
        identity = self.identity
        check(not self.lost.is_set() and identity is not None,503,'central_lease_lost')
        try:
            with self.auth.tx() as db:
                self._guard(db,identity)
                role_check(db,'ownio_v3_auth')
                yield db
                self._guard(db,identity)
        except Fault:
            raise

    @contextmanager
    def tx(self, *, verify_end=True):
        with super().tx(verify_end=verify_end) as db:
            verify_v3(db)
            role_check(db,'ownio_runtime')
            yield db


def call(db, sql, args=(), *, many=False):
    try:
        cur = db.execute(sql,args)
        return cur.fetchall() if many else cur.fetchone()
    except psycopg.errors.InsufficientPrivilege:
        raise Fault(403,'forbidden') from None


def display_name(value):
    result=value.strip()
    check(1<=len(result)<=64 and result.isprintable(),400,'invalid_display')
    return result


def proof(store, name=None, uid=None, raw=''):
    with store.auth_tx() as db:
        row=call(db, 'SELECT id,username,role,status,password_hash FROM ownio.accounts WHERE username=%s' if uid is None else 'SELECT id,username,role,status,password_hash FROM ownio.accounts WHERE id=%s', (name.strip().lower() if uid is None else uid,))
    try:
        HASH.verify(row['password_hash'] if row else DUMMY, raw)
    except VerificationError:
        raise Fault(401,'invalid_credentials') from None
    check(row,401,'invalid_credentials')
    return row


def register(store,data):
    n=username(data['username']); d=display_name(data['display_name']); h=password(data['password'],data['confirmation'])
    with store.auth_tx() as db:
        call(db,'SELECT ownio.v3_register(%s,%s,%s,false)',(n,d,h))
    return {'status':'pending'}


def login(store,data,*,browser=False):
    row=proof(store,name=data['username'],raw=data['password'])
    check(row['status'] in ('active','deleting') and (row['role']=='owner' or len(row['username'])>=3),401,'invalid_credentials')
    s=('ownio_browser_' if browser else 'ownio_session_')+secrets.token_urlsafe(32)
    try:
        with store.auth_tx() as db:
            p=call(db,'SELECT ownio.v3_login(%s,%s,%s) AS purpose',(row['id'],row['password_hash'],digest(s)))['purpose']
    except Fault as e:
        if e.status == 403:
            raise Fault(401,'invalid_credentials') from None
        raise
    expires=43200
    if p=='recovery':
        with store.tx() as db:
            r=call(db,'SELECT ownio.v3_recovery_status(%s) AS deadline, clock_timestamp() AS now',(digest(s),))
            expires=max(0,min(expires,int((r['deadline']-r['now']).total_seconds())))
    return {'session':s,'expires_in':expires,'purpose':p}


def delete_authenticated(store,data):
    row=proof(store,name=data['username'],raw=data['password'])
    try:
        with store.auth_tx() as db:
            call(db,'SELECT ownio.v3_delete_authenticated(%s,%s)',(row['id'],row['password_hash']))
    except Fault as e:
        if e.status==403:
            raise Fault(401,'invalid_credentials') from None
        raise
    return {'status':'deleting'}


def whoami(store, v):
    try:
        with store.tx() as db:
            return call(db,'SELECT * FROM ownio.v3_whoami(%s)',(v,))
    except Fault as e:
        if e.status==403:
            raise Fault(401,'invalid_session') from None
        raise


# Only actions below may dispatch to the database. No client SQL or function names.
NORMAL = frozenset('me profile password delete keys key-create key-rename key-revoke apply my-application accounts applications review contribution admin reset usage quota quota-target quota-usage global-history audit notification-read notification-page'.split())


def action(store, token, op, data):
    check(re.fullmatch(r'ownio_(session|browser)_[A-Za-z0-9_-]{43}',token),401,'invalid_session')
    v=digest(token)
    if op in ('logout','recovery-status','recover'):
        with store.tx() as db:
            if op=='logout':
                call(db,'SELECT ownio.v3_logout(%s)',(v,)); return {'status':'ok','ok':True}
            if op=='recovery-status':
                return call(db,'SELECT ownio.v3_recovery_status(%s) AS deadline',(v,))
            call(db,'SELECT ownio.v3_recover(%s)',(v,)); return {'status':'recovered','ok':True}
    check(op in NORMAL,503,'integration_pending')
    actor=whoami(store,v)
    if op=='me': return actor
    if op in ('password','delete'):
        check(actor['role']!='owner',403,'owner_offline_only')
        row=proof(store,uid=actor['id'],raw=data['current'])
        if op=='password':
            h=password(data['password'],data['confirmation'])
            with store.auth_tx() as db:
                call(db,'SELECT ownio.v3_password(%s,%s,%s)',(v,row['password_hash'],h))
        else:
            with store.auth_tx() as db:
                call(db,'SELECT ownio.v3_delete(%s,%s)',(v,row['password_hash']))
        return {'status':'ok' if op=='password' else 'deleting','ok':True}
    if op in ('review','contribution','admin','reset','quota'):
        return govern(store,actor,v,op,data)
    with store.tx() as db:
        if op=='profile': call(db,'SELECT ownio.v3_profile(%s,%s)',(v,display_name(data['display_name'])))
        elif op=='apply': call(db,'SELECT ownio.v3_apply(%s)',(v,))
        elif op=='my-application': return call(db,'SELECT * FROM ownio.v3_my_application(%s)',(v,))
        elif op=='notification-page':
            rows=call(db, """SELECT id,event_type,created_at,read_at,incident_id
                FROM ownio.v3_notifications(%s) WHERE created_at>=clock_timestamp()-interval '30 days'
                AND (%s::timestamptz IS NULL OR (created_at,id)<(%s,%s))
                ORDER BY created_at DESC,id DESC LIMIT 51""",
                (v,data.get('before_time'),data.get('before_time'),data.get('before_id')),many=True)
            return {'items':rows[:50], 'next':rows[49]['created_at'].isoformat()+'|'+str(rows[49]['id']) if len(rows)>50 else None}
        elif op=='notification-read': call(db,'SELECT ownio.v3_notification_read(%s,%s)',(v,data['id']))
        elif op=='keys':
            rows=call(db,'SELECT * FROM ownio.v3_keys(%s) LIMIT 50 OFFSET %s',(v,data.get('offset',0)),many=True)
            for row in rows: row['key_ref']=row['id'].hex[:12]
            return rows
        elif op=='key-create':
            secret='ownio_sk_'+secrets.token_urlsafe(32); k=uuid4()
            call(db,'SELECT ownio.v3_key(%s,\'create\',%s,%s,%s,%s)',(v,k,data['label'],digest(secret),data.get('days')))
            return {'id':k,'secret':secret}
        elif op=='key-rename': call(db,"SELECT ownio.v3_key(%s,'rename',%s,%s)",(v,data['id'],data['label']))
        elif op=='key-revoke': call(db,"SELECT ownio.v3_key(%s,'revoke',%s)",(v,data['id']))
        elif op=='accounts':
            check(allows(actor,'accounts.view')); return call(db,'SELECT * FROM ownio.v3_accounts(%s,50,%s)',(v,data.get('offset',0)),many=True)
        elif op=='applications':
            check(allows(actor,'contributors.view')); return call(db,'SELECT * FROM ownio.v3_applications(%s,50,%s)',(v,data.get('offset',0)),many=True)
        elif op=='quota-target':
            check(allows(actor,'quotas.view')); return call(db,'SELECT * FROM ownio.v3_quota_target(%s,%s)',(v,data['id']),many=True)
        elif op=='quota-usage':
            check(allows(actor,'quotas.view')); return call(db,'SELECT ownio.v3_quota_usage(%s,%s) AS usage',(v,data['id']))['usage']
        elif op=='usage':
            check('id' not in data or data['id']==actor['id'])
            quota=call(db,'SELECT ownio.v3_quota(%s) AS quota',(v,))['quota']
            used=call(db,'SELECT count(*) AS n FROM ownio.v3_keys(%s) WHERE revoked IS NULL AND (expires IS NULL OR expires>clock_timestamp())',(v,))['n']
            return {**quota,'schema':3,'used':{'keys':used},'limits':{'keys':quota['key_limit']},'remaining':{'keys':max(0,quota['key_limit']-used)}}
        elif op=='global-history':
            check(allows(actor,'requests.view_global'))
            before, rid = data.get('before_time'), data.get('before_id')
            rows=call(db,'SELECT * FROM ownio.v3_global_history_measured(%s,%s,%s,51)',(v,before,rid),many=True)
            next_cursor=rows[49]['admitted'].isoformat()+'|'+str(rows[49]['id']) if len(rows)>50 else None
            return {'items':rows[:50],'next':next_cursor}
        elif op=='audit':
            check(allows(actor,'audit.view')); return call(db,'SELECT * FROM ownio.v3_audit_feed(%s,%s,50)',(v,data.get('before_id')),many=True)
    return {'status':'ok','ok':True}


def govern(store,actor,v,op,d):
    from .api import BOUNDS
    h=None; enabled=None; grants=None; status=None
    check(isinstance(d.get('id'),UUID),400,'invalid_request')
    if op=='admin':
        check(allows(actor,'admin.appoint')); enabled=d['enabled']; grants=d['permissions']
        check(type(enabled) is bool and isinstance(grants,list) and all(type(p) is str for p in grants)
              and len(set(grants))==len(grants) and set(grants)<=PERMISSIONS,400,'invalid_permissions')
    elif op=='review':
        status=d['status']; check(status in ('active','rejected','suspended'),400,'invalid_status')
    elif op=='contribution':
        enabled=d['approve']
        check(type(enabled) is bool,400,'invalid_request')
        decision=d.get('decision','approve' if enabled else None)
        check(decision in ('approve','reject','revoke') and enabled==(decision=='approve'),400,'invalid_contribution_decision')
        permission='contributors.revoke' if decision=='revoke' else 'contributors.review'
        check(allows(actor,permission))
    elif op=='reset':
        check(allows(actor,'accounts.reset')); h=password(d['password'],d['confirmation'])
    elif op=='quota':
        check(allows(actor,'quotas.modify'))
        check(set(d)=={'id','rpm','daily','tokens','keys'},400,'full_quota_replacement_required')
        for k in ('rpm','daily','tokens','keys'):
            low,high=BOUNDS[k]
            check(d[k] is None or (type(d[k]) is int and low<=d[k]<=high),400,'invalid_quota')
    else:
        raise Fault(400,'invalid_request')
    with store.auth_tx() as db:
        # This is the same transaction lock taken by the authoritative SQL
        # actor/target functions. Preflight state cannot race a governance write.
        db.execute('SELECT pg_advisory_xact_lock(60500432)')
        target=call(db,'SELECT id,role,status FROM ownio.accounts WHERE id=%s',(d['id'],))
        check(target and target['role']!='owner' and target['id']!=actor['id']
              or (op=='quota' and actor['role']=='owner' and d['id']==actor['id']))
        if target and target['status']=='deleting':
            raise Fault(403,'forbidden')
        if op=='review':
            permission='accounts.suspend' if status=='suspended' or target['status']=='suspended' else 'accounts.review'
            check(allows(actor,permission))
            check((target['status'],status) in {('pending','active'),('pending','rejected'),
                  ('active','suspended'),('suspended','active')})
        elif op=='contribution':
            # Migration 004 permits only this additional column read. Validate
            # the explicit decision for every actor under the SQL governance
            # lock, so false cannot silently change a rejection into revocation.
            flag=call(db,'SELECT is_contributor FROM ownio.accounts WHERE id=%s',(d['id'],))
            check(target['status']=='active' and flag and flag['is_contributor']==(decision=='revoke'))
            # SQL still verifies current session, independent authority, peer
            # restrictions and pending application before updating/auditing.
        call(db,'SELECT ownio.v3_govern(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',(v,op,d['id'],status,enabled,grants,h,d.get('rpm'),d.get('daily'),d.get('tokens'),d.get('keys')))
    return {'status':'ok','ok':True}

from .control import Control


class IdentityControl(Control):
    """Use Central's existing monitor/lifespan, but never V2 fleet authority."""
    account_only = True

    def read(self, watch):
        check(not watch,503,'unfinished_work')
        with self.store.tx() as db:
            flags=db.execute('SELECT * FROM ownio.controls').fetchone()
            check(flags,503,'configuration_missing')
        return flags,{}, {}

    @property
    def serving(self):
        return False

    def unavailable(self,*args,**kwargs):
        raise Fault(503,'integration_pending')

    server=authenticate=play_user=dispatch=admit=finish=unavailable

    async def reserve_account(self,*args):
        self.unavailable()

    async def settle(self,row):
        if row.get('reserved'):
            self.failed=True
            self.transition('settlement_uncertain_operator_required')
            self.unavailable()
