"""Private PostgreSQL connection boundary. No connection strings in diagnostics."""

import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from gateway.keys import Fault

LOCK = 60500431
LOG = logging.getLogger(__name__)
logging.getLogger("psycopg.pool").disabled = True


def configured(variable="OWNIO_DATABASE_URL"):
    url = os.environ.get(variable, "")
    cfg = conninfo_to_dict(url)
    if not cfg.get("host") or not cfg.get("dbname") or "," in cfg["host"]:
        raise ValueError
    if cfg["host"] not in ("127.0.0.1", "::1") and cfg.get("sslmode") != "verify-full":
        raise ValueError
    return url


VERSION = 2


def verify_schema(db):
    row = db.execute(
        "SELECT array_agg(version ORDER BY version) AS versions FROM ownio.migrations"
    ).fetchone()
    versions = row["versions"] if isinstance(row, dict) else row[0]
    if versions != [1, VERSION]:
        raise Fault(503, "wrong_schema")


def migrate(url):
    with psycopg.connect(url, connect_timeout=5) as conn:
        if not conn.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()[0]:
            raise ValueError
        folder = Path(__file__).with_name("migrations")
        if conn.execute("SELECT to_regclass('ownio.migrations')").fetchone()[0] is None:
            conn.execute((folder / "001_core.sql").read_text())
        versions = conn.execute("SELECT version FROM ownio.migrations ORDER BY version").fetchall()
        if versions == [(1,)]:
            conn.execute((folder / "002_console.sql").read_text())
        verify_schema(conn)


# Single bigint advisory locks use high word zero and objsubid 1 here.
# A PID alone could be reused. Match the database and unique session label too.
HOLDER = """
 SELECT a.pid, a.application_name, a.datid, a.datname
 FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_stat_activity a ON a.pid=l.pid
 WHERE l.locktype='advisory' AND l.mode='ExclusiveLock' AND l.granted
 AND l.database=a.datid AND a.datname=current_database()
 AND l.classid=0 AND l.objid=%s AND l.objsubid=1
"""


SESSION = """
 SELECT a.pid, a.application_name, a.datid, a.datname
 FROM pg_catalog.pg_stat_activity a
 WHERE a.pid=pg_backend_pid() AND a.datname=current_database()
 AND a.application_name=current_setting('application_name')
"""
EXACT = " AND a.pid=%s AND a.application_name=%s AND a.datid=%s AND a.datname=%s"


class BoundedConnection(psycopg.Connection):
    """Use psycopg 3.3's socket deadline, including on Windows worker threads."""

    io_timeout = 5.0

    def wait(self, gen, interval=0.1, timeout=None):
        try:
            return super().wait(gen, interval, self.io_timeout if timeout is None else timeout)
        except psycopg.OperationalError:
            # A timed-out protocol exchange must never return to the pool.
            self.close()
            raise


class Store:
    def __init__(self, url, *, max_size=4):
        self.url = url
        self.pool = ConnectionPool(
            url,
            connection_class=BoundedConnection,
            min_size=0,
            max_size=max_size,
            max_waiting=16,
            timeout=3,
            open=False,
            kwargs={"row_factory": dict_row, "connect_timeout": 4},
        )
        self.leader = None
        self.managed = False  # CLI transactions use only the pool.
        self.lost = threading.Event()
        self.identity = None
        self._claim_identity = None  # This attempt, including before candidate verification.
        self.last_probe = 0.0

    def _holder(self):
        return self.leader.execute(HOLDER + " AND a.pid=pg_backend_pid()", (LOCK,)).fetchone()

    def _claim(self):
        if self.leader is not None and not self.leader.closed:
            raise Fault(503, "central_already_running")
        label = "ownio-leader-" + secrets.token_hex(12)
        self.leader = BoundedConnection.connect(
            self.url, autocommit=True, connect_timeout=4, application_name=label
        )
        self.leader.io_timeout = 3.0
        try:
            self.leader.execute("SET statement_timeout = '2500ms'")
            before = self.leader.execute(SESSION).fetchone()
            if not before or (self.identity and before[2:] != self.identity[2:]):
                raise Fault(503, "identity_changed")
            # A session pooler may return a backend with a retained lock. Do
            # not relabel or recursively acquire a previous attempt's lock.
            if self._holder():
                raise Fault(503, "central_already_running")
            # Session poolers can override the startup application_name.
            # Set it explicitly, outside a transaction, then verify the server.
            value = self.leader.execute(
                "SELECT pg_catalog.set_config('application_name', %s, false)", (label,)
            ).fetchone()
            candidate = (before[0], label, *before[2:])
            if value != (label,) or self.leader.execute(SESSION).fetchone() != candidate:
                raise Fault(503, "identity_changed")
            # Guard acquisition on the same backend, in the same statement.
            # NULL means identity changed or this backend already owns a lock.
            self._claim_identity = candidate
            acquired = self.leader.execute(
                "SELECT CASE WHEN EXISTS (" + SESSION + EXACT + ") AND NOT EXISTS ("
                + HOLDER + " AND a.pid=pg_backend_pid()) THEN pg_try_advisory_lock(%s) END",
                (*candidate, LOCK, LOCK),
            ).fetchone()[0]
            if acquired is not True:
                self._claim_identity = None
                raise Fault(503, "central_already_running" if acquired is False else "identity_changed")
            identity = self._holder()
            if identity != candidate:
                raise Fault(503, "identity_changed")
            self.identity = identity
            self.pid = identity[0]
            self.last_probe = time.monotonic()
        except Exception:
            self._release_leader()
            raise

    def _release_leader(self):
        # Fence first. Callers stop/join work before release. A server backend
        # may outlive its client in a session pooler, so closing is not proof.
        self.lost.set()
        candidate = self._claim_identity
        self._claim_identity = None  # Never retry an uncertain unlock.
        if self.leader is None:
            return
        try:
            if candidate is not None:
                if self.leader.closed:
                    raise Fault(503, "central_lease_lost")
                # The exact holder check and unlock must execute on the same
                # dedicated backend. Never unlock merely by PID or lock key.
                released = self.leader.execute(
                    "SELECT CASE WHEN EXISTS (" + HOLDER
                    + " AND a.pid=pg_backend_pid()" + EXACT
                    + ") THEN pg_advisory_unlock(%s) END",
                    (LOCK, *candidate, LOCK),
                ).fetchone()[0]
                if (
                    released is not True
                    or self.leader.execute(SESSION).fetchone() != candidate
                    or self._holder() is not None
                ):
                    raise Fault(503, "central_lease_lost")
        except Exception:
            # No connection details or false assertion that the lock is gone.
            # A fresh contender must independently acquire/verify the lock.
            LOG.warning("Central leadership release unconfirmed")
        finally:
            self.leader.close()

    def probe(self):
        # Never acquire again on this connection. Advisory locks are recursive.
        try:
            if not self.identity or self._holder() != self.identity:
                raise Fault(503, "central_lease_lost")
            self.last_probe = time.monotonic()
        except Exception:
            self.lost.set()
            raise Fault(503, "central_lease_lost") from None

    def open(self):
        self.managed = True
        self.pool.open()
        try:
            self._claim()
            with self.tx() as db:
                verify_schema(db)
                db.execute("""UPDATE requests SET ended=now(), outcome='failed', code='interrupted',
                    charged=CASE WHEN outcome='queued' THEN 0 ELSE charged END,
                    provenance=CASE WHEN outcome='queued' THEN 'released' ELSE 'conservative' END
                    WHERE ended IS NULL""")
        except Exception:
            self.close()
            raise

    def recover_idle(self):
        """Never reconcile, write, or replay a request during automatic recovery."""
        self.lost.set()
        self._release_leader()
        try:
            self._claim()
            verify_schema(self.leader)
            if self.leader.execute(
                "SELECT 1 FROM ownio.requests WHERE ended IS NULL LIMIT 1"
            ).fetchone():
                raise Fault(503, "unfinished_work")
            self.probe()
            self.lost.clear()
        except Exception:
            self._release_leader()
            raise

    def close(self):
        self.lost.set()
        try:
            self.pool.close()
        finally:
            self._release_leader()

    def _guard(self, db, identity):
        if (
            self.lost.is_set() or not identity or identity is not self.identity
            or self.leader is None or self.leader.closed
        ):
            self.lost.set()
            raise Fault(503, "central_lease_lost")
        row = db.execute(
            HOLDER + " AND a.pid=%s AND a.application_name=%s AND a.datid=%s",
            (LOCK, identity[0], identity[1], identity[2]),
        ).fetchone()
        if not row:
            self.lost.set()
            raise Fault(503, "central_lease_lost")

    @contextmanager
    def tx(self, *, verify_end=False):
        identity = self.identity
        if self.managed and self.lost.is_set():
            raise Fault(503, "central_lease_lost")
        try:
            with self.pool.connection() as db, db.transaction():
                db.execute("SET LOCAL search_path=pg_catalog,ownio")
                db.execute("SET LOCAL statement_timeout='4s'")
                db.execute("SET LOCAL lock_timeout='2s'")
                db.execute("SET LOCAL TIME ZONE 'UTC'")
                if self.managed:
                    self._guard(db, identity)
                yield db
                # The holder can disappear while admission or dispatch waits on rows.
                if self.managed and verify_end:
                    self._guard(db, identity)
                if self.managed and (self.lost.is_set() or self.identity is not identity):
                    raise Fault(503, "central_lease_lost")
        except psycopg.IntegrityError:
            raise Fault(409, "conflict") from None
        except psycopg.Error:
            raise Fault(503, "database_unavailable") from None
