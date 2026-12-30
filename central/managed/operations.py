"""Actor-bound management coordination using the immutable V3 SQL contract.

The coordinator does not recover an execution grant or repeat a side effect
from memory after a lost connection. Durable SQL rows retain uncertainty.
"""
import asyncio
import os
from time import monotonic
from dataclasses import asdict
from uuid import UUID

from connector.management import DEADLINES, Fence, Operation, proof, tag, digest as artifact_digest, canonical, decode
from central.management_wire import Deliver, Reconcile, AuthorityRequest, AuthorityReply, Outcome, Abort, encode
from gateway.keys import Fault, authorize
from gateway.state import atomic, read_private, lock, private, sync_dir
from .identity import call, whoami
from .service import check, digest
from .control import worker
from .distributed import fields, identifier


# At most this many operation identities (two small files each). Older
# terminal IDs remain reserved for the immutable SQL retention window.
INTENT_LIMIT = 4096
TERMINAL_RETAIN = 256
MAX_INTENT_SCAN = 8192
CLEAN_INTERVAL = 60


class Operations:
    def __init__(self, hub):
        self.hub = hub
        self.store = hub.control.store
        self.active = {}
        self.finishing = {}
        self.reconciling = set()
        self.leadership = {}
        self.blocked = set()
        self.recovery_blocked = set()
        self.initialized = False
        self.lock = asyncio.Lock()
        self.cleaned_at = 0

    def row(self, rid):
        with self.store.trusted() as db:
            return call(db, "SELECT * FROM ownio.management_operations WHERE id=%s", (UUID(rid),))

    def step(self, op, step, evidence=None, failure=None, observed=None):
        with self.store.trusted() as db:
            call(db, "SELECT ownio.v3_manage_step(%s,%s,%s,%s,%s,%s,%s)",
                 (UUID(op.id), op.fence.generation, op.fence.epoch, step, evidence, failure, observed))

    def verify_actor(self, v, sid):
        actor = whoami(self.store, v)
        row = self.hub.registry.machine(sid)
        check(row and row["account"] == actor["id"] and
              (actor["role"] == "owner" or actor["is_contributor"]))
        return actor, row

    def intent_paths(self, rid):
        return tuple(self.hub.root / (prefix + rid.hex)
                     for prefix in ("management-intent-", "management-envelope-"))

    def remove_intent(self, rid, *, envelope_only=False):
        paths = self.intent_paths(rid)
        changed = False
        for path in paths[1:] if envelope_only else paths:
            if os.path.lexists(path):
                private(path)
                path.unlink()
                changed = True
        if changed:
            sync_dir(self.hub.root)

    def prune_intents(self, *, reserve=0):
        """Called under the disk writer lock and current verified DB authority.

        Retain every unresolved ID, including uncertain and unsent work.
        Absence means either an interrupted pre-submission write or an ID
        already removed under the immutable SQL retention/account-purge
        contract. Retained terminal rows are SQL tombstones.
        No filesystem timestamps, local receipt, or failed SQL read is
        sufficient evidence to remove an unresolved intent.
        """
        ids = set()
        for prefix in ("management-intent-", "management-envelope-"):
            for path in self.hub.root.glob(prefix + "*"):
                suffix = path.name[len(prefix):]
                check(len(suffix) == 32, 503, "management_storage_invalid")
                rid = UUID(hex=suffix)
                check(rid.hex == suffix, 503, "management_storage_invalid")
                ids.add(rid)
                check(len(ids) <= MAX_INTENT_SCAN, 503, "management_storage_invalid")
        if not ids:
            return 0
        with self.store.trusted() as db:
            rows = call(db, """SELECT id,ended_at FROM ownio.management_operations
                WHERE id=ANY(%s)""", (list(ids),), many=True)
        found = {row["id"]: row for row in rows}
        unresolved = {rid for rid in found if found[rid]["ended_at"] is None}
        terminal = sorted((rid for rid in found if rid not in unresolved),
                          key=lambda rid: (found[rid]["ended_at"], rid), reverse=True)
        keep_count = max(0, min(TERMINAL_RETAIN, INTENT_LIMIT - reserve - len(unresolved)))
        keep = set(terminal[:keep_count])
        for rid in ids - unresolved - keep:
            self.remove_intent(rid)
        for rid in keep:
            self.remove_intent(rid, envelope_only=True)
        return len(unresolved) + len(keep)

    def cleanup(self):
        with lock(self.hub.root, "management-intents.lock", wait=True):
            self.prune_intents()

    def persist(self, v, body, peer):
        with lock(self.hub.root, "management-intents.lock", wait=True):
            return self._persist(v, body, peer)

    def _persist(self, v, body, peer):
        sid, rid = identifier(body["server"]), identifier(body["id"])
        actor, machine = self.verify_actor(v, sid)
        cmd = body["operation"]
        check(type(cmd) is str and cmd in DEADLINES and body["confirmed"] is True,
              400, "invalid_request")
        config = identifier(body["configuration"]) if body["configuration"] is not None else None
        job = identifier(body["job"]) if body["job"] is not None else None
        name, expected, size = body["runtime_tag"], body["artifact_digest"], body["expected_bytes"]
        if cmd.startswith("model."):
            tag(name)
            if expected is not None:
                artifact_digest(expected)
            check(job is None, 400, "invalid_request")
            if cmd == "model.download":
                check(type(size) is int and 0 < size < 2**50, 400, "invalid_request")
            else:
                check(config and expected and size is None, 400, "invalid_request")
        else:
            check(config is None and name is None and expected is None and size is None
                  and (job is not None) == (cmd == "inference.cancel"), 400, "invalid_request")
        if config:
            with self.store.tx() as db:
                m = call(db, """SELECT id,runtime_tag,artifact_digest FROM ownio.v3_models(%s)
                    WHERE id=%s""", (v, config))
                check(m and m["runtime_tag"] == name and m["artifact_digest"] == expected, 400, "invalid_target")
        # Exact immutable client payload fingerprint retained on protected disk.
        # No session verifier, credential, or model content is written here.
        path, _ = self.intent_paths(rid)
        fingerprint = proof({"actor": str(actor["id"]), "payload": body})
        prior = self.row(str(rid))
        if prior:
            check(prior["requester"] == actor["id"] and prior["server_id"] == sid)
            # A retired fingerprint is not reconstructed from incomplete SQL
            # arguments (notably expected_bytes). Fail closed, never resubmit.
            check(os.path.lexists(path), 409, "operation_retired")
            check(read_private(path, 64).decode() == fingerprint, 409, "operation_conflict")
            return prior, False
        check(peer and peer.fresh() and peer.managed and peer.sid == sid and
              (peer.g, peer.e) == (machine["credential_generation"], machine["authorization_epoch"]),
              503, "connector_unavailable")
        check(cmd == "inference.cancel" or sid not in self.hub.reserved, 409, "server_busy")
        # Bound unresolved work against the sweeper's complete scan budget.
        # Multiple client-generated IDs may not queue parallel cancels of the
        # same exact job; the first ID remains available for status/retry.
        with self.store.trusted() as db:
            pending = call(db, """SELECT count(*) AS n FROM
                (SELECT id FROM ownio.management_operations WHERE ended_at IS NULL LIMIT 255) q""")
            check(pending["n"] < 255, 503, "management_capacity")
            if job:
                check(not call(db, """SELECT 1 FROM ownio.management_operations
                    WHERE target_request_id=%s AND operation='inference.cancel' AND ended_at IS NULL LIMIT 1""",
                    (job,)),409,"operation_busy")
        # Reclaim abandoned pre-commit intents and bounded terminal history,
        # including old-version orphan files. Only a verified SQL read can
        # prove absence; no dispatch is possible before a committed row.
        count = self.prune_intents(reserve=1)
        check(count < INTENT_LIMIT, 503, "management_capacity")
        atomic(path, fingerprint.encode())
        try:
            with self.store.tx() as db:
                if cmd == "model.download" and config is None:
                    call(db, "SELECT ownio.v3_download(%s,%s,%s,%s,%s,%s)",
                         (v, rid, sid, name, expected, DEADLINES[cmd]))
                else:
                    call(db, "SELECT ownio.v3_manage(%s,%s,%s,%s,%s,%s,%s)",
                         (v, rid, sid, cmd, config, job, DEADLINES[cmd]))
            return self.row(str(rid)), True
        except BaseException:
            # A connection error may occur *after* commit. Retain the
            # fingerprint unless current authority proves no row exists.
            try:
                if self.row(str(rid)) is None:
                    self.remove_intent(rid)
            except Exception:
                pass
            raise

    def bound(self, peer, op, verifier):
        actor, machine = self.verify_actor(verifier, peer.sid)
        key = authorize(self.hub.root, peer.ws.proof, "server")
        check(key.id == peer.sid.hex and digest(key.verifier) == peer.binding == machine["binding"])
        check(self.leadership.get(op.id) is self.store.identity and self.hub.control.online
              and peer.seen >= self.hub.control.fresh_after
              and peer.fresh() and not peer.closed and self.hub.sessions.get(peer.sid) is peer
              and str(actor["id"]) == op.fence.account and peer.session == op.fence.session
              and (peer.g, peer.e) == (machine["credential_generation"], machine["authorization_epoch"])
              and machine["provisioning_state"] == "ready" and machine["state"] != "revoked")
        return actor

    def allowed(self, peer, op, verifier):
        actor = self.bound(peer, op, verifier)
        with self.store.trusted() as db:
            r = call(db, """SELECT *,clock_timestamp() AS now FROM ownio.management_operations WHERE id=%s""",
                     (UUID(op.id),))
            check(r and r["ended_at"] is None and r["cancellation_requested_at"] is None
                  and r["state"] in ("submitted", "acknowledged", "executing")
                  and r["dispatched_at"] is not None and r["now"] < r["execution_deadline"])
            if op.operation not in ("runtime.stop", "inference.cancel"):
                check(not call(db, """SELECT 1 FROM ownio.emergency_restrictions
                    WHERE released_at IS NULL AND (server_id=%s OR scope='platform') LIMIT 1""",
                    (peer.sid,)))
                flags = call(db, "SELECT paused,operating_mode FROM ownio.controls")
                check(not flags["paused"] and flags["operating_mode"] != "platform_maintenance"
                      and not (flags["operating_mode"] == "shared_maintenance" and peer.shared))
            if op.configuration:
                c = call(db, """SELECT id FROM ownio.model_configurations WHERE id=%s
                    AND artifact_digest=%s AND runtime_tag=%s
                    AND (private_owner=%s OR private_owner IS NULL AND approval_state='approved')""",
                    (UUID(op.configuration), op.artifact_digest, op.runtime_tag, actor["id"]))
                check(c)
        return r

    async def submit(self, token, body):
        fields(body, "id server operation configuration job runtime_tag artifact_digest expected_bytes confirmed")
        sid = identifier(body["server"])
        async with self.lock:
            v = digest(token)
            identity = self.store.identity
            await worker(self.verify_actor, v, sid)
            check(self.initialized,503,"management_reconciling")
            peer = self.hub.sessions.get(sid)
            # Fence before the DB submission and any await to avoid assignment race.
            routine = body["operation"] != "inference.cancel"
            if routine:
                self.blocked.add(sid)
            try:
                row, new = await worker(self.persist, v, body, peer)
                if not new:
                    return {"id": row["id"], "state": row["state"], "accepted": True}
                check(identity is self.store.identity and self.hub.control.online
                      and self.hub.sessions.get(sid) is peer and peer.fresh()
                      and peer.seen >= self.hub.control.fresh_after,503,"central_lease_lost")
                op = Operation(
                    id=str(row["id"]), fence=Fence(str(sid), str(row["requester"]),
                    peer.machine, peer.session, row["credential_generation"], row["authorization_epoch"]),
                    operation=row["operation"], submitted=row["created_at"].timestamp(),
                    expires=row["expires_at"].timestamp(), deadline=row["execution_deadline"].timestamp(),
                    configuration=str(row["configuration_id"]) if row["configuration_id"] else None,
                    job=str(row["target_request_id"]) if row["target_request_id"] else None,
                    runtime_tag=row["runtime_tag"], artifact_digest=row["artifact_digest"],
                    confirmed=True, expected_bytes=body["expected_bytes"])
                await worker(self.save_envelope, op)
                self.active[op.id] = (peer, op, v)
                self.leadership[op.id] = identity
                await worker(self.bound, peer, op, v)
                await worker(self.step, op, "dispatch")
                check(identity is self.store.identity and self.hub.control.online
                      and self.hub.sessions.get(sid) is peer and peer.fresh(),503,"central_lease_lost")
                async with asyncio.timeout(5):
                    await peer.ws.send(encode(Deliver(session=peer.session, operation=asdict(op))))
                return {"id": op.id, "state": "submitted", "accepted": True}
            except BaseException:
                # A persisted dispatch is never repeated; sweeper retains its fence.
                raise
            finally:
                if routine and not await worker(self.has_unresolved, sid):
                    self.blocked.discard(sid)
                self.hub.changed()

    def save_envelope(self, op):
        with lock(self.hub.root, "management-intents.lock", wait=True):
            row = self.row(op.id)
            check(row and row["ended_at"] is None and row["dispatched_at"] is None)
            atomic(self.intent_paths(UUID(op.id))[1], canonical(asdict(op)))

    def has_unresolved(self, sid):
        with self.store.trusted() as db:
            return bool(call(db, """SELECT id FROM ownio.management_operations WHERE
                server_id=%s AND ended_at IS NULL AND operation<>'inference.cancel' LIMIT 1""", (sid,)))

    def reconciliation(self, peer, op, v):
        actor,machine = self.verify_actor(v,peer.sid)
        key=authorize(self.hub.root,peer.ws.proof,"server")
        check(peer.fresh() and self.hub.control.online and peer.seen>=self.hub.control.fresh_after and self.hub.sessions.get(peer.sid) is peer
              and machine["binding"]==peer.binding==digest(key.verifier)
              and (peer.g,peer.e)==(machine["credential_generation"],machine["authorization_epoch"])
              and str(actor["id"])==op.fence.account and str(peer.sid)==op.fence.server
              and peer.machine==op.fence.machine and peer.sid not in self.hub.reserved)
        row=self.row(op.id)
        check(row and row["state"]=="uncertain" and row["ended_at"] is None)
        return True

    async def reconcile(self,token,data):
        fields(data,"id confirmed")
        check(data["confirmed"] is True,400,"invalid_request")
        ident=identifier(data["id"])
        v=digest(token)
        actor=await worker(whoami,self.store,v)
        row=await worker(self.row,str(ident))
        check(row and row["requester"]==actor["id"] and row["state"]=="uncertain")
        peer=self.hub.sessions.get(row["server_id"])
        check(peer and peer.managed and peer.fresh(),503,"connector_unavailable")
        op=Operation.parse(decode(read_private(self.hub.root/("management-envelope-"+ident.hex),16384)))
        await worker(self.reconciliation,peer,op,v)
        async with self.lock:
            check(op.id not in self.active,409,"operation_busy")
            self.active[op.id]=(peer,op,v)
            self.leadership[op.id]=self.store.identity
            self.reconciling.add(op.id)
            try:
                async with asyncio.timeout(5):
                    await peer.ws.send(encode(Reconcile(session=peer.session,operation=asdict(op))))
            except BaseException:
                self.active.pop(op.id,None)
                self.leadership.pop(op.id,None)
                self.reconciling.discard(op.id)
                raise
        return {"id":op.id,"accepted":True}

    async def handle(self, peer, frame):
        check(frame.session == peer.session)
        item = self.active.get(frame.id)
        if not item:
            # A late duplicate cannot mutate durable state or receive authority.
            # Only acknowledge a known ID for this exact hardware; reject unknown
            # or misdirected messages. No stale frame can close a healthy session.
            row = await worker(self.row, frame.id)
            check(row and row["server_id"] == peer.sid and
                  (row["ended_at"] is not None or row["state"] == "uncertain"))
            if isinstance(frame, AuthorityRequest):
                await peer.ws.send(encode(AuthorityReply(session=peer.session, id=frame.id,
                    correlation=frame.correlation, allowed=False)))
            return
        check(item[0] is peer)
        _, op, v = item
        if isinstance(frame, AuthorityRequest):
            allowed = False
            try:
                if frame.action == "reconcile":
                    check(op.id in self.reconciling)
                    await worker(self.reconciliation,peer,op,v)
                else:
                    check(op.id not in self.reconciling)
                    r = await worker(self.allowed, peer, op, v)
                if frame.action == "claim":
                    check(r["state"] == "submitted")
                    await worker(self.step, op, "acknowledge")
                    # Revalidate session, policy and new state before execute.
                    await worker(self.allowed, peer, op, v)
                    await worker(self.step, op, "execute")
                allowed = True
            except Exception:
                pass
            await peer.ws.send(encode(AuthorityReply(session=peer.session, id=op.id,
                        correlation=frame.correlation, allowed=allowed)))
        elif isinstance(frame, Outcome):
            if op.operation == "inference.cancel" and frame.state == "succeeded":
                if op.id not in self.finishing:
                    task = asyncio.create_task(self.finish(peer, op, v, frame))
                    self.finishing[op.id] = task
                    task.add_done_callback(lambda t: self.finishing.pop(op.id, None))
            else:
                await self.finish(peer, op, v, frame)

    def cancelled_request(self, op):
        with self.store.trusted() as db:
            return bool(call(db, """SELECT 1 FROM ownio.requests WHERE id=%s AND
                server_id=%s AND ended IS NOT NULL AND outcome='cancelled'""",
                (UUID(op.job), UUID(op.fence.server))))

    async def finish(self, peer, op, v, frame):
        if op.operation == "inference.cancel" and frame.state == "succeeded":
            for _ in range(20):
                if await worker(self.cancelled_request, op):
                    break
                await asyncio.sleep(.25)
        row = await worker(self.row, op.id)
        try:
            if not row or row["ended_at"]:
                return
            if op.id not in self.reconciling:
                await worker(self.bound, peer, op, v)
                # A stale or failed execution alone is not proof to close an
                # already uncertain operation. Ask for explicit reconciliation.
                check(row["state"] != "uncertain")
            if frame.state == "succeeded":
                await worker(self.allowed, peer, op, v)
                check(row["state"] == "executing" and frame.evidence and frame.failure is None)
                if op.operation == "model.download":
                    check(frame.observed_digest and op.artifact_digest in (None, frame.observed_digest))
                else:
                    check(frame.observed_digest is None)
            if op.id in self.reconciling:
                await worker(self.reconciliation,peer,op,v)
                check(frame.state == "failed" and frame.evidence and frame.failure)
            await worker(self.step, op, frame.state, frame.evidence, frame.failure, frame.observed_digest)
        except Exception:
            # Never turn missing, stale, ambiguous or invalid proof into success.
            row = await worker(self.row, op.id)
            if row and not row["ended_at"] and row["dispatched_at"] and row["state"] != "uncertain":
                await worker(self.step, op, "uncertain")
        finally:
            self.active.pop(op.id, None)
            self.leadership.pop(op.id,None)
            self.reconciling.discard(op.id)
            if not await worker(self.has_unresolved, peer.sid):
                self.blocked.discard(peer.sid)
            self.hub.changed()

    def scan(self):
        with self.store.trusted() as db:
            incidents = call(db,"SELECT server_id FROM ownio.runtime_recovery_incidents WHERE resolved_at IS NULL LIMIT 256",many=True)
            rows = call(db, """SELECT id,server_id,credential_generation,authorization_epoch,
                 operation,state,dispatched_at,cancellation_requested_at,
                 expires_at<=clock_timestamp() AS expired,execution_deadline<=clock_timestamp() AS overdue
                 FROM ownio.management_operations WHERE ended_at IS NULL LIMIT 256""", many=True)
            return rows, incidents

    def scan_step(self, row, step):
        try:
            with self.store.trusted() as db:
                call(db, "SELECT ownio.v3_manage_step(%s,%s,%s,%s)",
                     (row["id"], row["credential_generation"], row["authorization_epoch"], step))
        except Fault:
            # The scan and transition are deliberately separate transactions.
            # A verified concurrent settlement or uncertainty transition makes
            # the stale scan item obsolete, not all management unavailable.
            current = self.row(str(row["id"]))
            if current and (current["ended_at"] is not None or
                            (step == "uncertain" and current["state"] == "uncertain")):
                return
            raise

    async def sweep(self):
        while not self.hub.closing:
            try:
                if self.hub.control.online:
                    async with self.lock:
                        await self.sweep_once()
                        await self.hub.emergency.sweep()
                else:
                    self.initialized = False
            except Exception:
                self.initialized = False
            await asyncio.sleep(1)

    async def sweep_once(self):
        for ident,grant in list(self.hub.manual_recovery.items()):
            if monotonic()>=grant[3]:
                self.hub.manual_recovery.pop(ident,None)
        if not self.initialized or monotonic() - self.cleaned_at >= CLEAN_INTERVAL:
            await worker(self.cleanup)
            self.cleaned_at = monotonic()
        rows, incidents = await worker(self.scan)
        self.recovery_blocked = {r["server_id"] for r in incidents}
        for r in rows:
            oid = str(r["id"])
            item = self.active.get(oid)
            if r["operation"] != "inference.cancel":
                self.blocked.add(r["server_id"])
            if not r["dispatched_at"] and r["expired"]:
                await worker(self.scan_step, r, "expire")
            elif r["state"] == "uncertain" and item and (
                not item[0].fresh() or self.hub.sessions.get(item[0].sid) is not item[0]
                or self.leadership.get(oid) is not self.store.identity):
                self.active.pop(oid,None)
                self.leadership.pop(oid,None)
                self.reconciling.discard(oid)
            elif r["dispatched_at"] and r["state"] != "uncertain":
                if (not item or not item[0].fresh() or self.hub.sessions.get(item[0].sid) is not item[0]
                    or r["overdue"] or self.leadership.get(oid) is not self.store.identity):
                    await worker(self.scan_step, r, "uncertain")
                    self.active.pop(oid, None)
                    self.leadership.pop(oid,None)
                elif r["cancellation_requested_at"]:
                    await item[0].ws.send(encode(Abort(session=item[0].session, id=oid)))
        # No SQL lock is held while sending; stale block remains
        # conservative until the next complete bounded scan.
        self.initialized = len(rows) < 256 and len(incidents) < 256
        if len(rows) < 256:
            unresolved = {str(r["id"]) for r in rows}
            for ident in list(self.active):
                if ident not in unresolved:
                    self.active.pop(ident,None)
                    self.leadership.pop(ident,None)
                    self.reconciling.discard(ident)
            self.blocked.intersection_update(r["server_id"] for r in rows
                if r["operation"] != "inference.cancel")
        self.hub.changed()
