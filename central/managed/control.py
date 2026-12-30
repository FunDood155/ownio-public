"""Database authority and live scheduler adapter."""

import asyncio
import logging
import random
import time
from contextlib import asynccontextmanager
from uuid import UUID

from psycopg.types.json import Jsonb

from gateway.keys import Fault

from .service import BUDGET, can, check, digest, usage

LOG = logging.getLogger(__name__)
PROBE_INTERVAL = 30.0
MONITOR_INTERVAL = 1.0


def retry_delay(attempt):
    ceiling = min(30, 2 ** min(attempt, 5))
    return random.uniform(ceiling / 2, ceiling)


async def worker(fn, *args):
    # Cancellation of to_thread alone leaves the worker using a connection.
    # Join the single bounded operation before closing or changing authority.
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


TIMINGS = (
    "queue_s",
    "prepare_s",
    "load_ns",
    "inference_s",
    "first_content_s",
    "wall_s",
    "input_tps",
    "output_tps",
)


def api_user(db, verifier, exclusive=False):
    mode = "UPDATE" if exclusive else "SHARE"
    result = db.execute(
        f"""SELECT a.id,a.role,a.permissions,k.id key_id FROM accounts a
        JOIN credentials k ON a.id=k.account WHERE k.verifier=%s AND a.status='active'
        AND k.revoked IS NULL AND (k.expires IS NULL OR k.expires>clock_timestamp())
        FOR {mode} OF a,k""",
        (verifier,),
    ).fetchone()
    check(result, 401, "invalid_key")
    return result


def identity(db, verifier, source, exclusive=False):
    if source == "api":
        return api_user(db, verifier, exclusive)
    check(source == "playground", 401, "invalid_session")
    mode = "UPDATE" if exclusive else "SHARE"
    user = db.execute(
        f"""SELECT a.id,a.role,a.permissions,NULL::uuid key_id FROM accounts a
        JOIN sessions s ON s.account=a.id WHERE s.verifier=%s AND a.status='active'
        AND s.revoked IS NULL AND s.expires>clock_timestamp() FOR {mode} OF a,s""",
        (verifier,),
    ).fetchone()
    check(
        user
        and db.execute(
            "SELECT 1 FROM sessions WHERE verifier=%s AND revoked IS NULL AND expires>clock_timestamp()",
            (verifier,),
        ).fetchone(),
        401,
        "invalid_session",
    )
    return user


def recheck_expiry(db, verifier, source):
    # Row locks protect revocation, but time can advance during a lock wait.
    if source == "api":
        query = "SELECT 1 FROM credentials WHERE verifier=%s AND (expires IS NULL OR expires>clock_timestamp())"
        error = "invalid_key"
    else:
        query = "SELECT 1 FROM sessions WHERE verifier=%s AND expires>clock_timestamp()"
        error = "invalid_session"
    check(db.execute(query, (verifier,)).fetchone(), 401, error)


def serving(db, model):
    state = db.execute("SELECT * FROM controls FOR SHARE").fetchone()
    check(state and not state["paused"] and not state["maintenance"], 503, "paused")
    check(model not in state["disabled"], 503, "model_disabled")


def priority(user):
    if can(user, "priority"):
        return 2
    return int(user["role"] == "contributor")


class Control:
    def __init__(self, store):
        self.store = store
        self.updated = 0
        self.refresh_lock = asyncio.Lock()
        self.servers = {}
        self.flags = {}
        self.valid = {}
        self.watching = {}
        self.failed = False
        self.admitting = 0
        self.fresh_after = 0.0
        self.attempts = 0
        self.retry_at = 0.0
        self.state = "starting"
        self.reported = {}

    def transition(self, state):
        if self.state == state:
            return
        self.state = state
        now = time.monotonic()
        if now - self.reported.get(state, -float("inf")) >= 60:
            self.reported[state] = now
            LOG.warning("Central database state=%s", state)

    def invalidate(self, hub):
        self.updated = 0
        self.store.lost.set()
        if self.watching or self.admitting or hub.reserved or hub.recovery:
            self.failed = True
        if self.failed:
            self.transition("operator_recovery_required")
        elif not self.retry_at:
            self.transition("leadership_unavailable")
            self.defer()
        hub.changed()

    def defer(self):
        self.attempts += 1
        self.retry_at = time.monotonic() + retry_delay(self.attempts)

    @property
    def online(self):
        return (
            bool(self.updated)
            and not self.failed
            and not self.store.lost.is_set()
            and time.monotonic() - self.updated < 5
            and time.monotonic() - self.store.last_probe < PROBE_INTERVAL + 5
        )

    @property
    def serving(self):
        return self.online and not self.flags["paused"] and not self.flags["maintenance"]

    def server(self, key, dispatch=False):
        row = self.servers.get(key.id)
        check(
            self.online
            and row
            and row["binding"] == digest(key.verifier)
            and row["state"] in ("enabled", "draining"),
            503,
            "server_disabled",
        )
        if dispatch:
            check(self.serving and row["state"] == "enabled", 503, "server_disabled")
        return [
            m
            for m in row["models"]
            if m not in self.flags["disabled"] and (key.models is None or m in key.models)
        ]

    def read(self, watch):
        with self.store.tx() as db:
            flags = db.execute("SELECT * FROM controls").fetchone()
            check(flags, 503, "configuration_missing")
            servers = db.execute("""SELECT s.* FROM servers s JOIN accounts a ON s.account=a.id
                WHERE a.status='active' AND a.role IN ('contributor','owner')""").fetchall()
            valid = {}
            for source, table in (("api", "credentials"), ("playground", "sessions")):
                refs = [ref for kind, ref in watch.values() if source == kind]
                if not refs:
                    continue
                rows = db.execute(
                    f"""SELECT k.verifier,a.role,a.permissions FROM {table} k JOIN accounts a
                    ON a.id=k.account WHERE k.verifier=ANY(%s) AND a.status='active' AND k.revoked IS NULL
                    AND (k.expires IS NULL OR k.expires>clock_timestamp())""",
                    (refs,),
                ).fetchall()
                ranks = {r["verifier"]: priority(r) for r in rows}
                for rid, (kind, ref) in watch.items():
                    if source == kind and ref in ranks:
                        valid[rid] = ranks[ref]
            return flags, {s["id"].hex: s for s in servers}, valid

    async def refresh(self, hub):
        async with self.refresh_lock:
            await self._refresh(hub)

    async def _refresh(self, hub):
        if self.failed or self.store.lost.is_set():
            self.invalidate(hub)
            return
        watch = self.watching.copy()
        try:
            flags, servers, valid = await worker(self.read, watch)
        except Exception:
            if self.store.lost.is_set():
                self.invalidate(hub)
                return
            # Pool failures do not establish that the dedicated session died.
            self.updated = 0
            self.transition("pool_or_query_unavailable")
        else:
            self.flags, self.servers = flags, servers
            for key in watch:
                if key in self.watching:
                    self.valid[key] = valid.get(key)
            self.updated = time.monotonic()
            self.transition("authority_verified")
        hub.changed()

    async def tick(self, hub):
        async with self.refresh_lock:
            if self.failed or hub.closing:
                return
            if self.store.lost.is_set():
                self.invalidate(hub)
                if self.failed or time.monotonic() < self.retry_at:
                    return
                try:
                    await worker(self.store.recover_idle)
                except Exception as exc:
                    code = exc.code if isinstance(exc, Fault) else None
                    if code in ("unfinished_work", "unfinished_operations", "wrong_schema", "identity_changed", "invalid_database_authority"):
                        self.failed = True
                        self.transition("operator_recovery_required")
                    else:
                        self.transition(
                            "lock_occupied"
                            if code == "central_already_running"
                            else "reconnect_unavailable"
                        )
                        self.defer()
                    return
                self.fresh_after = time.monotonic()
                self.retry_at = self.attempts = 0
            elif time.monotonic() - self.store.last_probe >= PROBE_INTERVAL:
                try:
                    await worker(self.store.probe)
                except Exception:
                    self.invalidate(hub)
                    return
            if not hub.closing:
                await self._refresh(hub)

    async def monitor(self, hub):
        while not hub.closing and not self.failed:
            await asyncio.sleep(MONITOR_INTERVAL)
            await self.tick(hub)

    @asynccontextmanager
    async def lifecycle(self, hub):
        try:
            await worker(self.store.open)
            await self.refresh(hub)
            task = asyncio.create_task(self.monitor(hub))
            try:
                yield
            finally:
                self.updated = 0
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        finally:
            await worker(self.store.close)

    def authenticate(self, verifier, status=False):
        check(self.online, 503, "database_unavailable")
        with self.store.tx() as db:
            user = api_user(db, verifier)
            if status:
                check(can(user, "status"))
            return user

    def play_user(self, verifier):
        check(self.online, 503, "database_unavailable")
        with self.store.tx() as db:
            return identity(db, verifier, "playground")

    async def reserve_account(self, verifier, record):
        check(self.online, 503, "database_unavailable")
        self.admitting += 1
        try:
            # A disconnected client cannot stop an already running transaction.
            admission = asyncio.create_task(asyncio.to_thread(self.admit, verifier, record))
            try:
                rank = await asyncio.shield(admission)
            except asyncio.CancelledError:
                await admission
                record["reserved"] = True
                raise
            rid = record["id"]
            record.update(reserved=True, priority=rank)
            self.watching[rid] = (record.get("source", "api"), verifier)
            self.valid[rid] = rank
        finally:
            self.admitting -= 1

    def admit(self, verifier, record):
        with self.store.tx(verify_end=True) as db:
            source = record.get("source", "api")
            user = identity(db, verifier, source, True)
            serving(db, record["model"])
            check(
                not db.execute(
                    "SELECT 1 FROM requests WHERE account=%s AND ended IS NULL", (user["id"],)
                ).fetchone(),
                429,
                "account_busy",
            )
            remaining = usage(db, user)["remaining"]
            for field, n in (("rpm", 1), ("daily", 1), ("tokens", BUDGET)):
                check(remaining[field] >= n, 429, "quota_" + field)
            recheck_expiry(db, verifier, source)
            admitted = db.execute(
                """INSERT INTO requests(id,account,key_id,model,outcome,charged,provenance,source)
                VALUES(%s,%s,%s,%s,'queued',%s,'reserved',%s) RETURNING admitted""",
                (UUID(record["id"]), user["id"], user["key_id"], record["model"], BUDGET, source),
            ).fetchone()["admitted"]
            if source == "api":
                db.execute(
                    "UPDATE credentials SET last_inference_at=%s WHERE id=%s",
                    (admitted, user["key_id"]),
                )
            return priority(user)

    def dispatch(self, verifier, record, binding):
        check(self.serving, 503, "database_unavailable")
        with self.store.tx(verify_end=True) as db:
            u = identity(db, verifier, record.get("source", "api"))
            serving(db, record["model"])
            check(
                db.execute(
                    """SELECT 1 FROM servers s JOIN accounts a ON a.id=s.account
                WHERE s.id=%s AND s.state='enabled' AND s.binding=%s AND %s=ANY(s.models)
                AND a.status='active' AND a.role IN ('owner','contributor') FOR SHARE""",
                    (UUID(record["server_id"]), digest(binding), record["model"]),
                ).fetchone(),
                503,
                "server_disabled",
            )
            check(
                db.execute(
                    """UPDATE requests SET outcome='running',server_id=%s
                WHERE id=%s AND account=%s AND key_id IS NOT DISTINCT FROM %s AND outcome='queued' RETURNING id""",
                    (UUID(record["server_id"]), UUID(record["id"]), u["id"], u["key_id"]),
                ).fetchone(),
                503,
                "reservation_lost",
            )
            recheck_expiry(db, verifier, record.get("source", "api"))

    def finish(self, row):
        p, c = row.get("prompt_tokens"), row.get("completion_tokens")
        if p is not None and not 0 <= p <= 4096:
            p = None
        if c is not None and not 0 <= c <= 1024:
            c = None
        known = p is not None and c is not None
        charge, source = (p + c, "measured") if known else (BUDGET, "conservative")
        if not row.get("dispatched"):
            charge, source = 0, "released"
        with self.store.tx() as db:
            db.execute(
                """UPDATE requests SET ended=clock_timestamp(),outcome=%s,charged=%s,provenance=%s,
                prompt_tokens=%s,completion_tokens=%s,code=%s,status=%s,finish_reason=%s,timings=%s WHERE id=%s AND ended IS NULL""",
                (
                    row["outcome"],
                    charge,
                    source,
                    p,
                    c,
                    row.get("code"),
                    row.get("status"),
                    row.get("finish_reason"),
                    Jsonb({k: row[k] for k in TIMINGS if row.get(k) is not None}),
                    UUID(row["id"]),
                ),
            )

    async def settle(self, row):
        if not row.get("reserved"):
            return
        try:
            await worker(self.finish, row.copy())
        except Exception:
            self.failed = True
            self.transition("settlement_uncertain_operator_required")
        finally:
            self.watching.pop(row["id"], None)
            self.valid.pop(row["id"], None)
