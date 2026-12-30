"""Restricted actor operations and safe durable status projections."""
from uuid import UUID
from time import monotonic
from connector.management import proof
from gateway.keys import Fault
from .identity import call, whoami
from .service import check, digest

OPS = frozenset(("distributed-snapshot", "maintenance", "restriction-activate",
                 "restriction-release", "restriction-health", "operation-list", "operation-status", "operation-cancel", "operation-preflight"))

RESTRICTIONS = {
    "platform": {"scheduling_pause", "api_lockdown", "registration_lockdown"},
    "owner_server": {"server_isolation"},
    "contributor_server": {"local_suspend", "runtime_stop"},
}


def fields(data, expected):
    check(type(data) is dict and set(data) == set(expected.split()), 400, "invalid_request")


def identifier(value):
    check(type(value) is str, 400, "invalid_request")
    result = UUID(value)
    check(str(result) == value, 400, "invalid_request")
    return result


def execute(hub, token, op, data):
    store = hub.control.store
    v = digest(token)
    actor = whoami(store, v)
    if op == "operation-preflight":
        fields(data,"server expected_bytes")
        sid = identifier(data["server"])
        size = data["expected_bytes"]
        check(size is None or type(size) is int and 0<size<2**50,400,"invalid_request")
        machine=hub.registry.machine(sid)
        check(machine and machine["account"]==actor["id"] and (actor["role"]=="owner" or actor["is_contributor"]))
        peer=hub.sessions.get(sid)
        check(peer and peer.fresh() and peer.managed and getattr(peer,"telemetry",None) is not None
              and monotonic()-peer.telemetry_at<20 and
              (peer.g,peer.e)==(machine["credential_generation"],machine["authorization_epoch"]),503,"connector_unavailable")
        t=peer.telemetry
        reserve=512*1024*1024
        return {"server":sid,"runtime":t.runtime,"idle":t.idle,"disk_free":t.disk_free,
                "memory_available":t.memory_available,"expected_bytes":size,
                "disk_safe":t.disk_free>=size+reserve if t.disk_free is not None and size else None,
                "memory_safe":t.memory_available>=size+reserve if t.memory_available is not None and size else None,
                "confirmation_required":True,"warning":"estimate_only" if size else "requirements_unknown"}
    if op in ("operation-list", "operation-status"):
        # Durable exact ID lookup remains available even after the recent
        # fingerprint/envelope is retired and the list's 100-row window moves.
        exact = op == "operation-status"
        fields(data, "id" if exact else "")
        ident = identifier(data["id"]) if exact else None
        with store.trusted() as db:
            result = call(db, """SELECT id,server_id,operation,configuration_id,runtime_tag,
                artifact_digest,target_request_id,state,created_at,expires_at,execution_deadline,
                dispatched_at,acknowledged_at,started_at,ended_at,cancellation_requested_at,
                failure_code,verified,observed_artifact_digest FROM ownio.management_operations
                WHERE requester=%s AND (%s::uuid IS NULL OR id=%s)
                ORDER BY created_at DESC LIMIT 100""", (actor["id"],ident,ident), many=True)
        check(whoami(store,v)==actor,403,"scope_changed")
        if exact:
            check(result)
            return result[0]
        return result
    if op == "operation-cancel":
        fields(data, "id")
        with store.tx() as db:
            call(db, "SELECT ownio.v3_manage_cancel(%s,%s)", (v, identifier(data["id"])))
        return {"accepted": True}

    if op == "maintenance":
        check(type(data) is dict and set(data) <= {"confirmed","mode","registration","paused"}
              and len(data) >= 2 and data.get("confirmed") is True
              and ("mode" not in data or data["mode"] in ("normal", "shared_maintenance", "platform_maintenance"))
              and all(type(data[k]) is bool for k in ("registration","paused") if k in data),
              400, "invalid_request")
        check(actor["role"] == "owner")
        with store.tx() as db:
            db.execute("SELECT pg_advisory_xact_lock(60500432)")
            flags = call(db, "SELECT operating_mode,registration,paused FROM ownio.controls")
            call(db, "SELECT ownio.v3_control(%s,%s,%s,%s)",
                 (v, data.get("mode", flags["operating_mode"]), data.get("registration", flags["registration"]),
                  data.get("paused", flags["paused"])))
        return {"accepted": True}
    if op == "restriction-activate":
        fields(data, "id scope server kind confirmed")
        scope = data["scope"]
        check(type(scope) is str and scope in RESTRICTIONS and
              type(data["kind"]) is str and data["kind"] in RESTRICTIONS[scope]
              and data["confirmed"] is True and (data["server"] is None) == (scope == "platform"),
              400, "invalid_request")
        sid = identifier(data["server"]) if data["server"] else None
        rid = identifier(data["id"])
        with store.tx() as db:
            call(db, "SELECT ownio.v3_restrict(%s,%s,%s,%s,%s)",
                 (v, rid, scope, sid, data["kind"]))
        if sid:
            hub.fence(sid)
        return {"id": rid, "accepted": True}
    if op == "restriction-health":
        fields(data, "id")
        rid = identifier(data["id"])
        with store.trusted() as db:
            r = call(db,"SELECT id,scope,server_id,server_account,kind FROM ownio.emergency_restrictions WHERE id=%s AND released_at IS NULL",(rid,))
        check(r and ((r["scope"] in ("platform","owner_server") and actor["role"] == "owner") or
              (r["scope"] == "contributor_server" and actor["is_contributor"] and actor["id"] == r["server_account"])))
        check(hub.control.online,503,"database_unavailable")
        sid = r["server_id"]
        g = e = None
        if sid is not None:
            peer = hub.sessions.get(sid)
            check(peer and peer.fresh() and peer.managed and getattr(peer,"telemetry",None) is not None
                  and monotonic()-peer.telemetry_at < 20 and sid not in hub.reserved
                  and sid not in hub.operations.blocked and peer.telemetry.idle,409,"health_unverified")
            # Stopped is healthy evidence for a deliberate runtime-stop
            # restriction; other releases require an observed managed runtime.
            check(peer.telemetry.runtime == ("stopped" if r["kind"] == "runtime_stop" else "running"),
                  409,"health_unverified")
            machine = hub.registry.machine(sid)
            check(machine and (peer.g,peer.e)==(machine["credential_generation"],machine["authorization_epoch"])
                  and machine["binding"]==peer.binding,409,"health_unverified")
            g,e=peer.g,peer.e
            evidence=proof({"restriction":str(rid),"session":peer.session,"observation":peer.telemetry.model_dump()})
        else:
            # Platform restriction health attests Central's own database
            # authority, not the state of any unrelated host.
            with store.tx() as db:
                flags=call(db,"SELECT operating_mode,registration,paused FROM ownio.controls")
            evidence=proof({"restriction":str(rid),"controls":flags,"leadership":True})
        check(whoami(store,v)==actor,403,"scope_changed")
        with store.trusted() as db:
            call(db,"SELECT ownio.v3_restrict_health(%s,%s,%s,%s)",(rid,g,e,evidence))
        return {"id":rid,"verified":True}
    if op == "restriction-release":
        fields(data, "id confirmed")
        check(data["confirmed"] is True, 400, "invalid_request")
        rid = identifier(data["id"])
        # No direct mutation or synthetic health receipt. SQL requires current
        # verified health, matching epoch and separate authorized actor.
        with store.trusted() as db:
            r=call(db,"SELECT server_id FROM ownio.emergency_restrictions WHERE id=%s",(rid,))
        with store.tx() as db:
            call(db, "SELECT ownio.v3_release(%s,%s)", (v, rid))
        if r and r["server_id"]:
            hub.fence(r["server_id"])
        return {"id": rid, "accepted": True}
    raise Fault(404, "unsupported_route")
