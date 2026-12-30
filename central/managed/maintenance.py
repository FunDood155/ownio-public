"""Bounded V3 maintenance; only restricted cleanup and registry contracts."""
import asyncio
import logging
from collections import OrderedDict
from gateway.state import lock, read_private, sync_dir
from itertools import islice
from uuid import UUID
from .registry import evidence

from gateway.keys import Fault
from .control import worker
from .identity import call

LOG = logging.getLogger(__name__)
BATCH = 100
ACCOUNTS = 4
MACHINES = 1
INTERVAL = 300
RETRY = 60


class Maintenance:
    def __init__(self, store, registry):
        self.store, self.registry = store, registry
        self.cursor = None
        self.machine_cursors = OrderedDict()

    def retention(self):
        # v3_retention itself calls v3_archive; do not archive twice.
        with self.store.cleanup_tx() as db:
            return call(db, "SELECT ownio.v3_retention(%s) AS counts", (BATCH,))["counts"]

    def due(self):
        cursor = self.cursor
        with self.store.cleanup_tx() as db:
            rows = call(db, """SELECT id,deletion_deadline FROM ownio.accounts
                WHERE status='deleting' AND deletion_deadline<=clock_timestamp()
                AND (%s::timestamptz IS NULL OR (deletion_deadline,id)>(%s,%s))
                ORDER BY deletion_deadline,id LIMIT %s""",
                (cursor[0] if cursor else None, cursor[0] if cursor else None,
                 cursor[1] if cursor else None, ACCOUNTS), many=True)
        self.cursor = (rows[-1]["deletion_deadline"], rows[-1]["id"]) if len(rows) == ACCOUNTS else None
        return rows

    def purge(self, uid):
        # SQL is authoritative, but a restored/corrupt registry file must not
        # pass merely because old SQL evidence still matches. Hold the private
        # registry lock through the purge transaction.
        with lock(self.registry.root,"keys.lock",wait=True):
            keys = {UUID(k.id) for k in self.registry.keys()}
            staged = list(islice(self.registry.root.glob("registry-stage-*"),65))
            if len(staged)>64:
                raise Fault(403,"registry_evidence_pending")
            journals = {}
            for path in staged:
                try:
                    sid=UUID(path.name.removeprefix("registry-stage-"))
                except ValueError:
                    raise Fault(403,"registry_evidence_pending") from None
                if path.name != "registry-stage-"+sid.hex:
                    raise Fault(403,"registry_evidence_pending")
                journals[sid]=path
            artifacts = list(keys|journals.keys())
            verified_journals = []
            with self.store.trusted(registry=True) as db:
                owned = call(db,"""SELECT id,binding,state,provisioning_state,
                    credential_generation,authorization_epoch FROM ownio.servers
                    WHERE account=%s AND id=ANY(%s)""",(uid,artifacts),many=True) if artifacts else []
                for machine in owned:
                    sid=machine["id"]
                    if sid in keys or machine["binding"] is not None or machine["state"]!="revoked" or machine["provisioning_state"]!="deregistered":
                        raise Fault(403,"registry_evidence_pending")
                    proof = call(db,"""SELECT id FROM ownio.server_registry_operations
                        WHERE server_id=%s AND account=%s AND operation='purge' AND state='complete'
                        AND target_generation=%s AND authorization_epoch=%s AND expected_binding IS NULL
                        AND evidence_digest IS NOT NULL""",(sid,uid,machine["credential_generation"],machine["authorization_epoch"]))
                    if not proof:
                        raise Fault(403,"registry_evidence_pending")
                    # Only the exact verified retired machine's stale stage
                    # file may be removed; never touch unrelated local files.
                    verified_journals.append(journals[sid])
            for journal in verified_journals:
                read_private(journal,64)
                journal.unlink()
                sync_dir(self.registry.root)
            with self.store.cleanup_tx() as db:
                call(db, "SELECT ownio.v3_purge(%s)", (uid,))

    def machines(self, uid, deadline):
        # A completed operation at the current epoch is durable evidence; never
        # rotate the epoch merely because an unrelated purge precondition fails.
        cursor = self.machine_cursors.get(uid)
        with self.store.trusted(registry=True) as db:
            rows = call(db, """SELECT s.id FROM ownio.servers s WHERE s.account=%s
                AND (%s::uuid IS NULL OR s.id>%s)
                AND NOT (s.state='revoked' AND s.provisioning_state='deregistered'
                    AND s.binding IS NULL AND EXISTS(
                    SELECT FROM ownio.server_registry_operations j
                    WHERE j.server_id=s.id AND j.account=s.account
                    AND j.operation='purge' AND j.state='complete'
                    AND j.target_generation=s.credential_generation
                    AND j.authorization_epoch=s.authorization_epoch
                    AND j.registry_verified_at>=%s AND j.sessions_fenced_at>=%s
                    AND j.evidence_digest IS NOT NULL AND j.expected_binding IS NULL))
                ORDER BY s.id LIMIT %s""", (uid, cursor, cursor, deadline, deadline, MACHINES), many=True)
        self.machine_cursors[uid] = rows[-1]["id"] if rows else None
        self.machine_cursors.move_to_end(uid)
        if len(self.machine_cursors)>64:
            self.machine_cursors.popitem(last=False)
        return rows

    def machine_busy(self, sid):
        # Do not remove the means to reconcile an ambiguous external action.
        with self.store.trusted() as db:
            return call(db, """SELECT EXISTS(SELECT FROM ownio.requests
                    WHERE ended IS NULL AND (server_id=%s OR intended_server=%s))
                OR EXISTS(SELECT FROM ownio.management_operations WHERE server_id=%s AND ended_at IS NULL)
                OR EXISTS(SELECT FROM ownio.runtime_recovery_incidents WHERE server_id=%s AND resolved_at IS NULL)
                OR EXISTS(SELECT FROM ownio.emergency_commands j WHERE ended_at IS NULL
                    AND (j.server_id=%s OR EXISTS(SELECT FROM ownio.emergency_targets t
                        WHERE t.command_id=j.id AND t.server_id=%s))) AS blocked""",
                (sid,sid,sid,sid,sid,sid))["blocked"]

    def retire_restriction(self, uid, deadline):
        # A restriction on a fully retired machine has no executable target.
        # Never clear a platform restriction or unresolved recovery incident.
        with self.store.trusted() as db:
            row = call(db, """SELECT r.id,r.server_id FROM ownio.emergency_restrictions r
                JOIN ownio.servers s ON s.id=r.server_id
                WHERE s.account=%s AND r.released_at IS NULL AND s.state='revoked'
                AND s.provisioning_state='deregistered' ORDER BY r.id LIMIT 1""",(uid,))
        if not row:
            return
        sid = row["server_id"]
        with lock(self.registry.root,"keys.lock",wait=True):
            machine = self.registry.machine(sid)
            if not machine or machine["account"] != uid or machine["binding"] is not None:
                return
            if any(k.id == sid.hex for k in self.registry.keys()) or self.machine_busy(sid):
                return
            with self.store.trusted(registry=True) as db:
                proof = call(db, """SELECT id,evidence_digest FROM ownio.server_registry_operations
                    WHERE server_id=%s AND account=%s AND operation='purge' AND state='complete'
                    AND target_generation=%s AND authorization_epoch=%s AND expected_binding IS NULL
                    AND registry_verified_at>=%s AND sessions_fenced_at>=%s""",
                    (sid,uid,machine["credential_generation"],machine["authorization_epoch"],deadline,deadline))
            if proof:
                self.registry.fence(sid)
                with self.store.trusted() as db:
                    call(db,"SELECT ownio.v3_retire_restriction(%s,%s)",
                        (row["id"],evidence(row["id"],sid,proof["id"],proof["evidence_digest"])))

    def account(self, row):
        uid = row["id"]
        try:
            self.purge(uid)
            self.machine_cursors.pop(uid,None)
            return True
        except Fault as exc:
            if exc.status != 403:
                raise
        # SQL independently rechecks expiry, ownership, current generation and
        # no unfinished server work. Registry.apply reconciles pending durable
        # intents from observed disk state, not by replaying a remote command.
        for machine in self.machines(uid, row["deletion_deadline"]):
            try:
                if not self.machine_busy(machine["id"]):
                    self.registry.apply(machine["id"], "purge", uid)
            except (Fault, ValueError, OSError):
                # Preserve uncertain evidence. A later pass may reconcile it.
                continue
        self.retire_restriction(uid,row["deletion_deadline"])
        # Restrictions/operations/foreign requests must be terminal before
        # purge. Do not manufacture remote cessation or release evidence.
        try:
            self.purge(uid)
            self.machine_cursors.pop(uid,None)
            return True
        except Fault as exc:
            if exc.status != 403:
                raise
            return False

    def accounts(self):
        due = self.due()
        completed = 0
        for row in due:
            try:
                completed += int(self.account(row))
            except (Fault, ValueError, OSError):
                pass
        return {"examined": len(due), "purged": completed, "blocked": len(due)-completed}

    async def loop(self, hub):
        # Low-rate maintenance independent of browser or Connector presence.
        # Cancel joins the bounded worker before Control releases leadership.
        while not hub.closing:
            delay = INTERVAL
            if hub.control.online:
                for fn in (self.retention, self.due):
                    try:
                        result = await worker(fn)
                    except Exception:
                        LOG.warning("V3 maintenance deferred; inspect restricted authority and pending evidence")
                        delay = RETRY
                    else:
                        if fn == self.retention:
                            if any(result.values()):
                                LOG.info("V3 retention counts=%s", result)
                        else:
                            completed = 0
                            for row in result:
                                if hub.closing or not hub.control.online:
                                    break
                                try:
                                    completed += int(await worker(self.account, row))
                                except Exception:
                                    delay = RETRY
                            if result:
                                LOG.info("V3 purge examined=%s completed=%s blocked=%s",
                                         len(result), completed, len(result)-completed)
                                if completed < len(result):
                                    delay = RETRY
            else:
                delay = RETRY
            await asyncio.sleep(delay)
