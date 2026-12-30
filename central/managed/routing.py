"""V3 admission, eligibility and terminal accounting. No network calls in transactions."""

import asyncio
from time import monotonic
from uuid import UUID
import psycopg
from gateway.keys import Fault
from .identity import IdentityControl, call, whoami
from .service import check
from .control import worker


def selector(headers):
    values = headers.getlist("x-ownio-server")
    if not values:
        return None
    try:
        check(len(values) == 1, 400, "invalid_route")
        return UUID(values[0])
    except ValueError:
        raise Fault(400, "invalid_route") from None


def current(db, rid):
    return call(
        db,
        """SELECT id,account,key_id,model,source,configuration_id,quota_scope,
        route_scope,intended_server,server_id,outcome,ended FROM ownio.requests WHERE id=%s""",
        (rid,),
    )


def destinations(db, row):
    return call(
        db,
        """SELECT s.id,s.credential_generation,s.authorization_epoch,s.sharing_mode
        FROM ownio.servers s JOIN ownio.server_model_policies p ON s.id=p.server_id
        JOIN ownio.server_ready_models i USING(server_id,configuration_id)
        JOIN ownio.model_configurations m ON m.id=p.configuration_id CROSS JOIN ownio.controls f
        WHERE p.configuration_id=%s AND s.state='enabled' AND s.ready_until>clock_timestamp()
        AND s.credential_generation=i.credential_generation AND s.authorization_epoch=i.authorization_epoch
        AND NOT f.paused AND f.operating_mode<>'platform_maintenance' AND NOT m.model_id=ANY(f.disabled)
        AND NOT EXISTS(SELECT FROM ownio.emergency_restrictions x WHERE x.released_at IS NULL
            AND (x.kind IN ('api_lockdown','scheduling_pause') OR x.server_id=s.id))
        AND ((%s::uuid IS NULL AND s.sharing_mode='shared' AND p.share_preference
            AND m.private_owner IS NULL AND m.approval_state='approved' AND f.operating_mode<>'shared_maintenance'
            AND (%s OR s.account<>%s)) OR
            (s.id=%s AND s.account=%s AND p.personal_enabled AND
             (m.private_owner=s.account OR m.private_owner IS NULL AND m.approval_state='approved')))""",
        (
            row["configuration_id"],
            row["intended_server"],
            row["quota_scope"] == "owner_exempt",
            row["account"],
            row["intended_server"],
            row["account"],
        ),
        many=True,
    )


# Only intentional SQLSTATEs from 005 are client denials. Genuine privilege
# errors must still take the store's unavailable path.
DENIALS = {
    "OA403": (403, "forbidden"),
    "OA409": (429, "account_busy"),
    "OA429": (429, "quota_rpm"),
    "OA450": (429, "quota_daily"),
    "OA451": (429, "quota_tokens"),
    "OA503": (503, "model_unavailable"),
    "OA532": (503, "queue_full"),
}


class FleetControl(IdentityControl):
    def authenticate(self, verifier, status=False):
        check(self.online, 503, "database_unavailable")
        with self.store.tx() as db:
            scope = db.execute("SELECT * FROM ownio.v3_api_scope(%s)", (verifier,)).fetchone()
        check(scope, 401, "invalid_key")
        with self.store.trusted() as db:
            check(not call(db, """SELECT 1 FROM ownio.emergency_restrictions
                 WHERE scope='platform' AND kind='api_lockdown' AND released_at IS NULL LIMIT 1"""),
                 503, "api_lockdown")
        check(not status or scope["is_owner"], 403, "forbidden")
        return dict(
            id=scope["id"],
            role="owner" if scope["is_owner"] else "developer",
            is_contributor=scope["is_contributor"],
        )

    def authorize_route(self, verifier, source, chat, sid):
        actor = self.authenticate(verifier) if source == "api" else whoami(self.store, verifier)
        # Validate ownership before existence, connectivity or queue feedback.
        if sid:
            check(actor["is_contributor"] or actor["role"] == "owner")
            with self.store.trusted() as db:
                check(
                    call(
                        db, "SELECT id FROM ownio.servers WHERE id=%s AND account=%s", (sid, actor["id"])
                    )
                )
        return self.resolve(chat, sid)

    @property
    def serving(self):
        return (
            self.online
            and not self.flags["paused"]
            and self.flags["operating_mode"] != "platform_maintenance"
        )

    def resolve(self, chat, sid):
        with self.store.trusted() as db:
            # Bind the personal alias only to the specified server owner's namespace.
            choices = call(
                db,
                """SELECT m.* FROM ownio.model_configurations m
                WHERE m.model_id=%s AND ((m.private_owner IS NULL AND m.approval_state='approved'
                AND m.publication_eligible) OR m.private_owner=(SELECT account FROM ownio.servers WHERE id=%s))
                AND (%s::uuid IS NULL OR EXISTS(SELECT FROM ownio.server_model_policies p
                WHERE p.server_id=%s AND p.configuration_id=m.id AND p.personal_enabled)) LIMIT 2""",
                (chat.model, sid, sid, sid),
                many=True,
            )
        check(len(choices) == 1, 403, "forbidden")
        m = choices[0]
        size = (
            sum(len(x.content.encode()) for x in chat.messages)
            + 256
            + 32 * (len(chat.messages) + 1)
            + chat.max_tokens
        )
        check(
            m["license_identifier"]
            and "chat" in m["capabilities"]
            and (not chat.stream or "streaming" in m["capabilities"])
            and (not chat.think or m["supports_thinking"])
            and size <= (m["context_limit"] or 0)
            and chat.max_tokens <= (m["output_limit"] or 0),
            403,
            "forbidden",
        )
        return m["id"]

    def admit_route(self, v, row, cid, sid):
        rid = UUID(row["id"])
        with self.store.tx() as db:
            try:
                db.execute(
                    "SELECT ownio.v3_admit(%s,%s,%s,%s,%s,%s)",
                    (v, row["source"], rid, cid, "personal" if sid else "shared", sid),
                )
            except psycopg.Error as exc:
                if exc.sqlstate == "OA401":
                    raise Fault(
                        401, "invalid_key" if row["source"] == "api" else "invalid_session"
                    ) from None
                if exc.sqlstate in DENIALS:
                    raise Fault(*DENIALS[exc.sqlstate]) from None
                raise
        with self.store.trusted() as db:
            q = current(db, rid)
            check(
                q
                and q["outcome"] == "queued"
                and q["configuration_id"] == cid
                and q["source"] == row["source"]
                and q["intended_server"] == sid,
                503,
                "admission_unavailable",
            )
            row.update(
                account_id=q["account"].hex,
                key_id=q["key_id"].hex if q["key_id"] else None,
                priority=q["quota_scope"] != "standard",
                accepted=True,
            )
            return q

    def dispatch_to(self, q, peer):
        from gateway.keys import authorize
        from .service import digest

        key = authorize(self.fleet.root, peer.ws.proof, "server")
        check(key.id == peer.sid.hex and digest(key.verifier) == peer.binding)
        with self.store.trusted() as db:
            call(db, "SELECT ownio.v3_dispatch(%s,%s,%s,%s)", (q["id"], peer.sid, peer.g, peer.e))

    def finish(self, row):
        with self.store.trusted() as db:
            db.execute("SELECT pg_advisory_xact_lock(60500432)")
            q = current(db, UUID(row["id"]))
            if not q or q["ended"]:
                return
            p, c = row.get("prompt_tokens"), row.get("completion_tokens")
            if q["outcome"] == "queued" or not row.get("sent") or row.get("not_executed"):
                kind, p, c = "released", None, None
            else:
                kind = "measured" if p is not None and c is not None else "conservative"
            outcome = row["outcome"]
            code = {
                "queue_timeout": "timeout",
                "timeout": "timeout",
                "queue_full": "overloaded",
                "forbidden": "fenced",
                "connector_unavailable": "offline",
                "model_unavailable": "offline",
            }.get(row.get("code"), "unknown_outcome" if kind == "conservative" else "runtime_error")
            if outcome == "cancelled":
                code = "cancelled"
            ok = outcome == "completed"
            wall = row.get("wall_s")
            infer = row.get("inference_s")
            if infer is not None and (wall is None or infer > wall):
                infer = None
            call(
                db,
                "SELECT ownio.v3_settle(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    q["id"],
                    outcome,
                    p,
                    c,
                    kind,
                    row.get("status"),
                    None if ok else code,
                    row.get("finish_reason") if ok else None,
                    wall,
                    infer,
                ),
            )

    async def settle(self, row):
        if row.get("attempted"):
            try:
                await worker(self.finish, row)
            except Fault:
                # Re-read under transaction lock before any second attempt.
                try:
                    await worker(self.finish, row)
                except Fault:
                    self.failed = True
                    self.transition("operator_recovery_required")
            finally:
                self.admitting -= 1
                if row.get("server_id"):
                    sid = UUID(row["server_id"])
                    if self.fleet.reserved.get(sid) == UUID(row["id"]):
                        self.fleet.reserved.pop(sid)
                self.fleet.changed()


def pick(tickets, options, streak, now):
    # Compare only waiters eligible for the same free machine. Aging ties use FIFO.
    ordered = sorted(
        tickets, key=lambda t: (-min(2, int(t.priority) * 2 + int((now - t.start) // 15)), t.start)
    )
    for ticket in ordered:
        for peer in options[ticket]:
            rivals = [t for t in tickets if not t.priority and peer in options[t]]
            contested = bool(peer.shared and ticket.priority and rivals)
            if contested and streak >= 3:
                return min(rivals, key=lambda t: t.start), peer, False
            return ticket, peer, contested
    return None


def assigned(streak, peer, contested):
    if not peer.shared:
        return streak
    return streak + 1 if contested else 0


class Ticket:
    def __init__(self, q, row):
        self.q, self.row, self.priority = q, row, row["priority"]
        self.start = monotonic()
        self.task = asyncio.current_task()


class Queue:
    def __init__(self, hub, capacity=3, wait=180, deadline=240):
        check(0 <= capacity <= 32 and 0 < wait <= 180 and 0 < deadline <= 240)
        self.hub, self.capacity, self.wait, self.deadline = hub, capacity, wait, deadline
        self.pending = []
        self.streak = 0
        self.gate = asyncio.Lock()
        self.event = asyncio.Event()
        hub.changed = self.event.set
        self.tasks = {}
        self.running = {}
        self.refresh_at = 0
        self.rows = {}

    def options(self):
        with self.hub.control.store.trusted() as db:
            return {t: destinations(db, t.q) for t in tuple(self.pending)}

    async def run(self, v, chat, row, sid, reply):
        hub = self.hub
        cid = await worker(hub.control.authorize_route, v, row["source"], chat, sid)
        check(hub.control.serving and not hub.closing, 503, "inference_unavailable")
        ticket = peer = None
        try:
            async with self.gate:
                # A residual SQL lease after disconnect is insufficient even for admission.
                check(
                    any(
                        p.fresh()
                        and p.seen >= hub.control.fresh_after
                        and p.reachable
                        and (p.sid == sid if sid else p.shared)
                        and cid in p.configs
                        and chat.think in p.configs[cid].thinking
                        and hub.operations.initialized
                        and p.sid not in hub.operations.blocked
                        and p.sid not in hub.operations.recovery_blocked
                        and not hub.ledger.quarantined(p.sid.hex)
                        for p in hub.sessions.values()
                    ),
                    503,
                    "model_unavailable",
                )
                check(len(self.pending) < self.capacity + hub.max_servers, 503, "queue_full")
                hub.control.admitting += 1
                row["attempted"] = True
                q = await worker(hub.control.admit_route, v, row, cid, sid)
                q["think"] = chat.think
                ticket = Ticket(q, row)
                self.pending.append(ticket)
                self.refresh_at = 0
                self.tasks[q["id"]] = ticket.task
            while True:
                async with self.gate:
                    self.event.clear()
                    check(hub.control.serving and not hub.closing, 503, "inference_unavailable")
                    now = monotonic()
                    check(now - ticket.start < self.wait, 504, "queue_timeout")
                    # One bounded fleet scan per interval, even with many waiters.
                    if now >= self.refresh_at:
                        self.rows = await worker(self.options)
                        self.refresh_at = monotonic() + 0.5
                    rows = self.rows
                    now = monotonic()
                    check(now - ticket.start < self.wait, 504, "queue_timeout")
                    options = {t: hub.matches(t.q, rows[t]) for t in self.pending}
                    check(hub.matches(q, rows[ticket], free=False), 503, "model_unavailable")
                    choice = pick(self.pending, options, self.streak, now)
                    if choice and choice[0] is ticket:
                        _, chosen, contested = choice
                        hub.reserved[chosen.sid] = q["id"]
                        peer = chosen
                        row["server_id"] = peer.sid.hex
                        await worker(hub.control.dispatch_to, q, peer)
                        check(
                            peer.idle and peer in hub.matches(q, rows[ticket], free=False),
                            503,
                            "connector_unavailable",
                        )
                        hub.ledger.reserve(peer.sid.hex, row["id"])
                        row.update(
                            dispatched=True, server_id=peer.sid.hex, queue_s=monotonic() - ticket.start
                        )
                        self.pending.remove(ticket)
                        self.running[q["id"]] = q
                        self.streak = assigned(self.streak, peer, contested)
                        self.event.set()
                        break
                    if (
                        len(self.pending) > self.capacity
                        and ticket not in self.pending[: self.capacity]
                        and not options[ticket]
                    ):
                        raise Fault(503, "queue_full")
                try:
                    await asyncio.wait_for(self.event.wait(), 0.2)
                except TimeoutError:
                    pass
            async with asyncio.timeout(self.deadline):
                await hub.deliver(peer, chat, row, reply, cid)
        finally:
            if ticket:
                async with self.gate:
                    if ticket in self.pending:
                        self.pending.remove(ticket)
                    self.rows.pop(ticket, None)
                    self.running.pop(ticket.q["id"], None)
                    self.tasks.pop(ticket.q["id"], None)
                    self.event.set()

    def cancel(self, rid):
        # Overlapping emergency snapshots can include the same unsettled job.
        # Do not inject a second cancellation into its settlement/finally path.
        task = self.tasks.get(rid)
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    async def shutdown(self):
        self.hub.closing = True
        self.event.set()
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
