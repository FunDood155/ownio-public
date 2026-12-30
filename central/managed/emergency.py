"""Database-snapshotted emergency cancellation; never broad task cancellation."""
import asyncio
from uuid import UUID
from datetime import UTC,datetime
from dataclasses import asdict
from central.management_wire import EmergencyDeliver, AuthorityRequest, AuthorityReply, Outcome, encode
from connector.management import Fence, Operation
from gateway.keys import authorize
from connector.management import proof
from .distributed import fields, identifier
from .identity import call, whoami
from .service import check, digest
from .control import worker

KINDS = ("cancel_queued", "cancel_active", "runtime_stop")
SCOPES = ("platform", "owner_server", "contributor_server")


class Emergency:
    def __init__(self, hub):
        self.hub, self.store = hub, hub.control.store
        self.tasks = {}
        self.remote = {}
        self.leadership = {}
        self.submit_lock = asyncio.Lock()

    def submit(self, token, body):
        fields(body, "id scope server kind restriction confirmed")
        check(body["confirmed"] is True and body["kind"] in KINDS and body["scope"] in SCOPES
              and (body["server"] is None) == (body["scope"] == "platform"), 400, "invalid_request")
        v = digest(token)
        whoami(self.store, v)
        rid = identifier(body["id"])
        sid = identifier(body["server"]) if body["server"] else None
        restriction = identifier(body["restriction"]) if body["restriction"] else None
        with self.store.tx() as db:
            call(db, "SELECT ownio.v3_emergency_submit(%s,%s,%s,%s,%s,%s)",
                 (v,rid,body["scope"],sid,body["kind"],restriction))
        return rid

    def row(self, rid):
        with self.store.trusted() as db:
            return call(db,"SELECT * FROM ownio.emergency_commands WHERE id=%s", (rid,))

    def targets(self, rid):
        with self.store.trusted() as db:
            return call(db, """SELECT t.request_id,q.server_id,q.intended_server,q.outcome,q.ended
                FROM ownio.emergency_targets t LEFT JOIN ownio.requests q ON q.id=t.request_id
                WHERE t.command_id=%s ORDER BY t.request_id""", (rid,), many=True)

    def step(self, row, name, evidence=None):
        with self.store.trusted() as db:
            call(db, "SELECT ownio.v3_emergency_step(%s,%s,%s,%s,%s)",
                 (row["id"],row["credential_generation"],row["authorization_epoch"],name,evidence))

    def allowed(self,peer,op,v):
        actor=whoami(self.store,v)
        row=self.row(UUID(op.id))
        machine=self.hub.registry.machine(peer.sid)
        key=authorize(self.hub.root,peer.ws.proof,"server")
        check(self.leadership.get(op.id) is self.store.identity and self.hub.control.online
              and peer.seen>=self.hub.control.fresh_after
              and row and row["actor"]==actor["id"] and actor["is_contributor"]
              and row["scope"]=="contributor_server" and row["kind"]=="runtime_stop"
              and row["server_id"]==peer.sid and row["ended_at"] is None
              and row["expires_at"]>datetime.now(UTC) and row["dispatched_at"] is not None
              and row["state"] in ("submitted","acknowledged")
              and machine and machine["account"]==actor["id"]
              and (peer.g,peer.e)==(machine["credential_generation"],machine["authorization_epoch"])
              ==(row["credential_generation"],row["authorization_epoch"])
              and machine["binding"]==peer.binding==digest(key.verifier)
              and key.id==peer.sid.hex and peer.fresh() and self.hub.sessions.get(peer.sid) is peer)
        with self.store.trusted() as db:
            check(call(db,"""SELECT id FROM ownio.emergency_restrictions WHERE id=%s AND
                released_at IS NULL AND scope='contributor_server' AND kind='runtime_stop' AND server_id=%s""",
                (row["restriction_id"],peer.sid)))
        return row

    async def handle(self,peer,frame):
        item=self.remote.get(frame.id)
        check(item and item[0] is peer and frame.session==peer.session)
        _,op,v,fut=item
        if isinstance(frame,AuthorityRequest):
            allowed=False
            try:
                row=await worker(self.allowed,peer,op,v)
                if frame.action=="claim":
                    check(row["state"]=="submitted")
                    await worker(self.step,row,"acknowledge")
                else:
                    check(frame.action=="authorize")
                allowed=True
            except Exception:
                pass
            await peer.ws.send(encode(AuthorityReply(session=peer.session,id=op.id,
                correlation=frame.correlation,allowed=allowed)))
        elif isinstance(frame,Outcome):
            if not fut.done():
                fut.set_result(frame)

    async def remote_stop(self,row,v,result):
        peer=self.hub.sessions.get(row["server_id"])
        check(peer and peer.managed and peer.fresh() and peer.sid not in self.hub.reserved,503,"connector_unavailable")
        now=datetime.now(UTC).timestamp()
        op=Operation(str(row["id"]),Fence(str(peer.sid),str(row["actor"]),peer.machine,
            peer.session,peer.g,peer.e),"runtime.stop",now,now+30,min(now+75,row["expires_at"].timestamp()),
            confirmed=True)
        # Do not mint a new grant after leadership was replaced.
        await worker(self.allowed,peer,op,v)
        fut=asyncio.get_running_loop().create_future()
        self.remote[op.id]=(peer,op,v,fut)
        try:
            async with asyncio.timeout(5):
                await peer.ws.send(encode(EmergencyDeliver(session=peer.session,operation=asdict(op))))
            async with asyncio.timeout(75):
                outcome=await fut
            await worker(self.allowed,peer,op,v)
            check(outcome.state=="succeeded" and outcome.evidence and not outcome.failure)
            await worker(self.step,row,"succeeded",proof({"targets":result,"stop":outcome.evidence}))
        finally:
            self.remote.pop(op.id,None)
            self.leadership.pop(op.id,None)

    def current(self, rid):
        check(self.leadership.get(str(rid)) is self.store.identity
              and self.hub.control.online,503,"central_lease_lost")

    async def execute(self, rid, v):
        try:
            self.current(rid)
            row = await worker(self.row, rid)
            self.current(rid)
            await worker(whoami,self.store,v)
            await worker(self.step, row, "dispatch")
            self.current(rid)
            if row["kind"]!="runtime_stop":
                await worker(self.step, row, "acknowledge")
            targets = await worker(self.targets, rid)
            queue = self.hub.queue
            # Gate scheduler assignments between verifying target and cancelling.
            async with queue.gate:
                targets = await worker(self.targets, rid)
                self.current(rid)
                await worker(whoami,self.store,v)
                self.current(rid)
                for t in targets:
                    if t["ended"] is not None:
                        continue
                    if row["kind"] == "cancel_queued":
                        match = t["outcome"] == "queued" and (
                            row["server_id"] is None or t["intended_server"] == row["server_id"])
                    else:
                        match = t["outcome"] == "running" and (
                            row["server_id"] is None or t["server_id"] == row["server_id"])
                    if match:
                        queue.cancel(t["request_id"])
            # Wait for actual existing settlement path. Do not settle a second
            # time or claim an absent/unknown job was cancelled.
            for _ in range(40):
                targets = await worker(self.targets, rid)
                if all(t["ended"] is not None for t in targets):
                    self.current(rid)
                    result = [{"id":str(t["request_id"]),"outcome":t["outcome"]} for t in targets]
                    if row["kind"]=="runtime_stop":
                        await self.remote_stop(row,v,result)
                    else:
                        await worker(self.step, row, "succeeded", proof(result))
                    return
                await asyncio.sleep(.25)
            await worker(self.step, row, "uncertain")
        except Exception:
            try:
                current = await worker(self.row, rid)
                if current and current["ended_at"] is None and current["dispatched_at"] and current["state"] != "uncertain":
                    await worker(self.step, current, "uncertain")
            except Exception:
                pass
        finally:
            self.tasks.pop(rid, None)
            self.leadership.pop(str(rid),None)

    async def start(self, token, payload):
        async with self.submit_lock:
            check(len(self.tasks) < 16, 429, "emergency_capacity")
            identity = self.store.identity
            rid = await worker(self.submit, token, payload)
            check(identity is self.store.identity and self.hub.control.online,503,"central_lease_lost")
            self.leadership[str(rid)] = identity
            self.tasks[rid] = asyncio.create_task(self.execute(rid,digest(token)))
            return {"id":rid,"accepted":True}

    def status(self, token, data):
        fields(data, "id")
        actor = whoami(self.store, digest(token))
        rid = identifier(data["id"])
        row = self.row(rid)
        check(row and row["actor"] == actor["id"])
        fields_out = ("id","scope","server_id","kind","state","created_at","expires_at","ended_at","verified_at")
        return {**{k:row[k] for k in fields_out},
                "targets":[{"id":t["request_id"],"outcome":t["outcome"],"settled":t["ended"] is not None}
                           for t in self.targets(rid)]}

    def unresolved(self):
        with self.store.trusted() as db:
            return call(db,"""SELECT *,expires_at<=clock_timestamp() AS expired
                FROM ownio.emergency_commands WHERE ended_at IS NULL LIMIT 256""",many=True)

    async def sweep(self):
        for row in await worker(self.unresolved):
            if row["id"] in self.tasks:
                continue
            if row["dispatched_at"] and row["state"]!="uncertain":
                await worker(self.step,row,"uncertain")
            elif row["dispatched_at"] is None and row["expired"]:
                await worker(self.step,row,"expire")

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
