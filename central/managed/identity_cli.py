"""Offline V3 operator operations under Central's existing instance lock."""
import getpass
import warnings
from psycopg.rows import dict_row
from psycopg.conninfo import conninfo_to_dict
from .db import configured, BoundedConnection
from .identity import role_check, call
from .service import check, username, password


def execute(command):
    check(command in ('check','bootstrap','recover-owner','cleanup'),503,'operation_not_authorized_in_v3')
    from .registry import PolicyStore
    store = PolicyStore.from_config()
    if command == 'cleanup':
        from .maintenance import Maintenance
        # Offline CLI never asserts external registry/session cessation.
        # The running Central coordinator owns those operations.
        store.open()
        try:
            print("Retention counts:", Maintenance(store, None).retention())
        finally:
            store.close()
        return
    if command=='check':
        store.open(); store.close(); return
    boot=configured('OWNIO_BOOTSTRAP_DATABASE_URL')
    urls = [store.url, store.auth.url, store.recovery_worker.url]
    urls.extend((store.registry.url, store.cleanup.url))
    configs=list(map(conninfo_to_dict,(*urls,boot)))
    a=configs[0]; b=configs[-1]
    check(all(a.get(k)==b.get(k) for k in ('host','port','dbname','sslmode')),503,'database_identity_mismatch')
    check(b.get('user') and len({c.get('user') for c in configs})==len(configs),503,'invalid_database_authority')
    warnings.simplefilter('error',getpass.GetPassWarning)
    name=username(input('Owner username: '),owner=True)
    h=password(getpass.getpass('New password: '),getpass.getpass('Confirm: '),owner=True)
    store.open()
    try:
        uid=None
        if command=='recover-owner':
            with store.auth_tx() as db:
                row=call(db,"SELECT id FROM ownio.accounts WHERE username=%s AND role='owner'",(name,))
                check(row,400,'owner_not_found')
                uid=row['id']
        with BoundedConnection.connect(boot,row_factory=dict_row,connect_timeout=4) as db:
            db.execute("SET LOCAL statement_timeout='4s'"); db.execute("SET LOCAL lock_timeout='2s'")
            role_check(db,'ownio_v3_bootstrap',complete=True)
            store._guard(db,store.identity)
            if command=='bootstrap': call(db,'SELECT ownio.v3_register(%s,%s,%s,true)',(name,name,h))
            else: call(db,'SELECT ownio.v3_owner_recovery(%s,%s)',(uid,h))
            store._guard(db,store.identity)
    finally:
        store.close()


def main():
    from .__main__ import main as central_manage
    central_manage()


if __name__=='__main__': main()
