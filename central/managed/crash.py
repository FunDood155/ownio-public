"""Bound recovery incident transitions; one database attempt per incident."""
from uuid import UUID
from central.management_wire import AuthorityReply, ManualResolve, encode
import asyncio
from time import monotonic
from .distributed import fields, identifier
from .identity import whoami
from gateway.keys import authorize
from .identity import call
from .control import worker
from .service import check, digest


def manual_actor(hub, peer, rid):
    grant = hub.manual_recovery.get(str(rid))
    store = hub.control.store
    if not grant or grant[0] is not peer or grant[2] is not store.identity or monotonic() >= grant[3]:
        return None
    return whoami(store, grant[1]), grant


def manual_authority(hub, peer, rid, row, authorized):
    check(authorized and row["state"] in ("critical", "suppressed"))
    actor, grant = authorized
    check(hub.manual_recovery.get(str(rid)) is grant and grant[0] is peer
          and grant[2] is hub.control.store.identity and monotonic() < grant[3]
          and actor["id"] == row["account"] and (actor["is_contributor"] or actor["role"] == "owner"))
    return True


def step(hub, peer, frame):
    from .fleet import Observation
    check(peer.fresh() and peer.seen>=hub.control.fresh_after and hub.control.online and hub.sessions.get(peer.sid) is peer
          and (peer.g, peer.e) == (frame.generation, frame.epoch))
    m = hub.registry.machine(peer.sid)
    key = authorize(hub.root, peer.ws.proof, "server")
    check(m and m["binding"] == peer.binding == digest(key.verifier) and key.id == peer.sid.hex
          and (m["credential_generation"], m["authorization_epoch"]) == (peer.g, peer.e)
          and m["provisioning_state"] == "ready" and m["state"] != "revoked")
    rid = UUID(frame.id)
    store = hub.control.store
    # Actor verification takes the V3 advisory transaction lock on the
    # runtime connection. Never nest it under a worker transaction that
    # already holds that same lock.
    authorized = manual_actor(hub, peer, rid) if frame.action in ("authorize", "manual_resolve") else None
    with store.trusted() as db:
        call(db, "SELECT ownio.v3_connector_presence(%s,%s,%s,%s)",
             (peer.sid, peer.g, peer.e, peer.binding))
        row = call(db, """SELECT * FROM ownio.runtime_recovery_incidents
            WHERE server_id=%s AND resolved_at IS NULL""", (peer.sid,))
        if frame.action == "detect":
            if row:
                return row["id"] == rid
            call(db, "SELECT ownio.v3_recovery_detect(%s,%s,%s,%s,%s)",
                 (rid, peer.sid, peer.g, peer.e, frame.suppression))
            return True
        if frame.action == "authorize" and not row:
            # Only permits the local binding/detection exchange; claim still
            # requires the persisted incident and the five-second DB boundary.
            return True
        check(row and row["id"] == rid)
        if frame.action in ("authorize", "claim", "validate", "resolve", "manual_resolve"):
            flags = call(db, "SELECT paused,operating_mode FROM ownio.controls")
            check(not flags["paused"] and flags["operating_mode"] != "platform_maintenance"
                  and not (peer.shared and flags["operating_mode"] == "shared_maintenance")
                  and not call(db, """SELECT 1 FROM ownio.emergency_restrictions
                       WHERE released_at IS NULL AND (server_id=%s OR scope='platform') LIMIT 1""",
                       (peer.sid,)))
        if frame.action == "authorize":
            if row["state"] in ("critical", "suppressed"):
                return manual_authority(hub, peer, rid, row, authorized)
            return row["state"] in ("waiting", "attempting", "validating")
        if frame.action == "claim":
            check(peer.sid not in hub.reserved and peer.sid not in hub.operations.blocked)
            call(db, "SELECT ownio.v3_recovery_step(%s,%s,%s,'claim')",
                 (rid, peer.g, peer.e))
            return True
        if frame.action == "failure":
            check(frame.outcome in ("restart_failed", "readiness_failed", "uncertain"))
            call(db, "SELECT ownio.v3_recovery_step(%s,%s,%s,%s)",
                 (rid, peer.g, peer.e, frame.outcome))
            return True
        if frame.action == "validate":
            check(frame.evidence and row["state"] == "attempting")
            call(db, "SELECT ownio.v3_recovery_step(%s,%s,%s,'validate',%s)",
                 (rid, peer.g, peer.e, frame.evidence))
            return True
        if frame.action=="manual_resolve":
            manual_authority(hub, peer, rid, row, authorized)
        else:
            check(frame.action=="resolve" and row["state"]=="validating")
        check(frame.evidence and frame.observation and peer.sid not in hub.reserved)
    observation = Observation.model_validate(frame.observation)
    check(observation.reachable and observation.idle and observation.artifacts)
    # Fresh exact inventory, actual policy match and authenticated presence,
    # not a bare local process exit status.
    configs, shared = hub.observe(peer, observation)
    check(configs)
    if frame.action == "manual_resolve":
        authorized = manual_actor(hub, peer, rid)
    with store.trusted() as db:
        db.execute("SELECT pg_advisory_xact_lock(60500432)")
        check(hub.sessions.get(peer.sid) is peer and peer.fresh() and peer.sid not in hub.reserved
              and peer.sid not in hub.operations.blocked)
        row = call(db, "SELECT * FROM ownio.runtime_recovery_incidents WHERE id=%s AND resolved_at IS NULL", (rid,))
        check(row)
        if frame.action == "manual_resolve":
            manual_authority(hub, peer, rid, row, authorized)
        flags = call(db, "SELECT paused,operating_mode FROM ownio.controls")
        check(not flags["paused"] and flags["operating_mode"] != "platform_maintenance"
              and not (shared and flags["operating_mode"] == "shared_maintenance")
              and not call(db, """SELECT 1 FROM ownio.emergency_restrictions
                       WHERE released_at IS NULL AND (server_id=%s OR scope='platform') LIMIT 1""",
                       (peer.sid,)))
        call(db, "SELECT ownio.v3_recovery_step(%s,%s,%s,%s,%s)",
             (rid, peer.g, peer.e, "manual_recovered" if frame.action=="manual_resolve" else "automatic_recovered",frame.evidence))
    return True


async def handle(hub, peer, frame):
    allowed = False
    if frame.action == "detect":
        peer.idle = False
        peer.configs = {}
        hub.operations.recovery_blocked.add(peer.sid)
    try:
        allowed = await worker(step, hub, peer, frame)
    except Exception:
        pass
    if frame.action=="manual_resolve":
        hub.manual_recovery.pop(frame.id,None)
    await peer.ws.send(encode(AuthorityReply(session=peer.session, id=frame.id,
                correlation=frame.correlation, allowed=allowed)))

def manual_target(hub,token,rid):
    v=digest(token)
    actor=whoami(hub.control.store,v)
    with hub.control.store.tx() as db:
        r=call(db,"SELECT id,server_id FROM ownio.v3_incidents(%s) WHERE id=%s AND state IN ('critical','suppressed')",(v,rid))
    check(r and (actor["is_contributor"] or actor["role"]=="owner"))
    return r["server_id"],v


async def manual(hub,token,data):
    fields(data,"id confirmed")
    check(data["confirmed"] is True,400,"invalid_request")
    rid=identifier(data["id"])
    sid,v=await worker(manual_target,hub,token,rid)
    peer=hub.sessions.get(sid)
    check(peer and peer.managed and peer.fresh(),503,"connector_unavailable")
    check(sid not in hub.reserved and sid not in hub.operations.blocked,409,"operation_busy")
    check(len(hub.manual_recovery)<64 and str(rid) not in hub.manual_recovery,409,"operation_busy")
    hub.manual_recovery[str(rid)]=(peer,v,hub.control.store.identity,monotonic()+30)
    try:
        async with asyncio.timeout(5):
            await peer.ws.send(encode(ManualResolve(session=peer.session,id=str(rid))))
    except BaseException:
        hub.manual_recovery.pop(str(rid),None)
        raise
    return {"id":rid,"accepted":True}
