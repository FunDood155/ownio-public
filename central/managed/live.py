"""Task 018 bounded, authenticated snapshot/resync stream.

Every refresh obtains a new scoped projection. There is no replay cache or
connection held across a network wait; permission loss replaces the projection.
"""
import asyncio
import json
from datetime import UTC, datetime
from time import monotonic
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from gateway.keys import Fault

from .identity import call, whoami
from .service import check, digest
from .control import worker

LIMIT = 16
POLL = 2
MAX_SNAPSHOT = 512 * 1024


def permitted(actor, name):
    return actor["role"] == "owner" or (
        actor["is_admin"] and name in actor["permissions"]
    )


def public_snapshot(hub, token):
    store = hub.control.store
    v = digest(token)
    actor = whoami(store, v)
    with store.tx() as db:
        # Only own destination labels/state and own history; no global feeds.
        servers = call(db, "SELECT * FROM ownio.v3_servers(%s)", (v,), many=True)
        flags = call(db, "SELECT operating_mode,registration,paused FROM ownio.controls")
        history = call(db, """SELECT id,key_id,model,source,route_scope,quota_scope,admitted,ended,outcome,charged,provenance,
            prompt_tokens,completion_tokens,code,status,wall_s,inference_s
            FROM ownio.v3_history(%s,NULL,NULL,50)""", (v,), many=True)
        own = [{**{k: s[k] for k in ("id", "label", "sharing_mode", "state", "approval_state", "provisioning_state")},
                "own": True, "hardware": {}} for s in servers if s["account"] == actor["id"]]
    check(whoami(store, v) == actor, 403, "scope_changed")
    with store.tx() as db:
        current = call(db, "SELECT id,account,sharing_mode FROM ownio.v3_servers(%s)", (v,), many=True)
    check({(s["id"], s["account"], s["sharing_mode"]) for s in current} ==
          {(s["id"], s["account"], s["sharing_mode"]) for s in servers}, 403, "scope_changed")
    return dict(account=actor["id"], fleet=own, maintenance=flags, requests=history,
                incidents=[], notifications=[], operations=[], restrictions=[], audit=None,
                global_requests=None, analytics=None)


def snapshot(hub, token):
    store = hub.control.store
    v = digest(token)
    actor = whoami(store, v)
    with store.tx() as db:
        # The SQL functions independently reauthorize the session in this tx.
        servers = call(db, "SELECT * FROM ownio.v3_servers(%s)", (v,), many=True)
        own = {s["id"] for s in servers if s["account"] == actor["id"]}
        # Explicit projections: never expose raw worker rows or bindings.
        fleet = []
        for s in servers:
            item = {k: s[k] for k in ("id", "label", "sharing_mode")}
            item["hardware"] = {k:v for k,v in (s["hardware"] or {}).items()
                if k in ("os","cpu","ram_mib","disk_mib","vram_mib","connector_version")
                and (type(v) is int and 0<=v<2**40 or type(v) is str and len(v)<=128
                     and all(c.isalnum() or c in " ._()+@-" for c in v))}
            mine = s["id"] in own
            item["own"] = mine
            # Private spectator only receives specs and permitted inventory,
            # never operation state, instantaneous activity or telemetry.
            if mine or s["sharing_mode"] == "shared":
                item.update({k: s[k] for k in ("state", "approval_state", "provisioning_state")})
                if mine or permitted(actor, "servers.monitor_shared"):
                    item["monitor"] = True
                    item["inventory"] = call(db, """
                        SELECT configuration_id,model_id,ready
                        FROM ownio.v3_server_inventory(%s,%s) i
                        WHERE %s OR (i.share_preference AND EXISTS(SELECT 1 FROM ownio.v3_models(%s) m
                            WHERE m.id=i.configuration_id AND m.private_owner IS NULL AND m.approval_state='approved')) LIMIT 100
                        """,(v,s["id"],mine,v),many=True)
            fleet.append(item)
        incidents = call(db, """SELECT id,server_id,detected_at,restart_not_before,
            state,outcome,suppression_reason,attempt_started_at,attempt_finished_at
            FROM ownio.v3_incidents(%s) ORDER BY detected_at DESC LIMIT 64""", (v,), many=True)
        notices = call(db, """SELECT id,event_type,created_at,read_at,incident_id
            FROM ownio.v3_notifications(%s) WHERE created_at>=clock_timestamp()-interval '30 days'
            ORDER BY created_at DESC,id DESC LIMIT 100""", (v,), many=True)
        flags = call(db, "SELECT operating_mode,registration,paused FROM ownio.controls")
        history = call(db, """SELECT id,key_id,model,source,route_scope,quota_scope,admitted,ended,outcome,charged,provenance,
            prompt_tokens,completion_tokens,code,status,wall_s,inference_s
            FROM ownio.v3_history(%s,NULL,NULL,50)""", (v,), many=True)
        global_history = None
        if permitted(actor, "requests.view_global"):
            global_history = call(db, "SELECT * FROM ownio.v3_global_history_measured(%s,NULL,NULL,50)", (v,), many=True)
        analytics = None
        if actor["is_contributor"] or permitted(actor, "analytics.view"):
            from .activity import rows
            from datetime import timedelta
            today = call(db, "SELECT current_date AS day")["day"]
            analytics = rows(db,v,actor,today-timedelta(days=6),today)
            analytics = [{k:r[k] for k in ("day","server_id","projection","requests","completed","failed")}
                         for r in analytics]
        # A private spectator can view only serving model aliases and specs.
        for s, item in zip(servers, fleet):
            if s["account"] != actor["id"] and s["sharing_mode"] == "private" and actor["role"] == "owner":
                item["serving_models"] = [m["model_id"] for m in call(db,
                    "SELECT model_id FROM ownio.v3_server_inventory(%s,%s) WHERE ready LIMIT 20",
                    (v,s["id"]),many=True)]

        audits = None
        if permitted(actor, "audit.view"):
            # Do not send raw change JSON or private subject details.
            audits = call(db, """SELECT id,actor,action,target_kind,target_uuid,visibility,result,at,event_stage
                FROM ownio.v3_audit_feed(%s,NULL,100)""", (v,), many=True)
    with store.trusted() as db:
        monitored = [item["id"] for item in fleet if item.get("monitor")]
        fences = call(db, """SELECT id,credential_generation,authorization_epoch,
            EXISTS(SELECT 1 FROM ownio.emergency_restrictions r WHERE r.released_at IS NULL
                AND (r.kind IN ('api_lockdown','scheduling_pause') OR r.server_id=s.id)) AS restricted
            FROM ownio.servers s WHERE s.id=ANY(%s)""", (monitored,), many=True) if monitored else []
        by_id = {r["id"]:r for r in fences}
        for item in fleet:
            if item.get("monitor"):
                item["_fence"] = by_id.get(item["id"])
        operations = call(db, """SELECT id,server_id,operation,configuration_id,runtime_tag,
            artifact_digest,target_request_id,state,created_at,expires_at,execution_deadline,
            dispatched_at,acknowledged_at,started_at,ended_at,cancellation_requested_at,failure_code,
            verified,observed_artifact_digest FROM ownio.management_operations
            WHERE requester=%s ORDER BY created_at DESC LIMIT 100""", (actor["id"],), many=True)
        restrictions = call(db, """SELECT id,scope,server_id,kind,activated_at,health_verified_at
            FROM ownio.emergency_restrictions WHERE released_at IS NULL AND
            (actor=%s OR server_account=%s OR (%s AND scope='platform'))
            ORDER BY activated_at DESC LIMIT 100""",
            (actor["id"], actor["id"], actor["role"] == "owner"), many=True)
    # Revalidate session and permission shape after all worker projections.
    check(whoami(store, v) == actor, 403, "scope_changed")
    with store.tx() as db:
        current = call(db, "SELECT id,account,sharing_mode FROM ownio.v3_servers(%s)", (v,), many=True)
    check({(s["id"],s["account"],s["sharing_mode"]) for s in current} ==
          {(s["id"],s["account"],s["sharing_mode"]) for s in servers},403,"scope_changed")
    return dict(account=actor["id"], fleet=fleet, incidents=incidents,
                notifications=notices, maintenance=flags, requests=history,
                operations=operations, restrictions=restrictions, audit=audits,
                global_requests=global_history, analytics=analytics)


async def projection(hub, token, public=False):
    check(hub.control.online, 503, "database_unavailable")
    data = await worker(public_snapshot if public else snapshot, hub, token)
    for item in data["fleet"]:
        if item.pop("monitor", False):
            peer = hub.sessions.get(item["id"])
            fence = item.pop("_fence")
            current = bool(peer and peer.fresh() and fence and peer.seen >= hub.control.fresh_after
                           and (peer.g,peer.e)==(fence["credential_generation"],fence["authorization_epoch"]))
            assigned = item["id"] in hub.reserved
            eligible = bool(current and item["state"] == "enabled" and not fence["restricted"]
                            and not data["maintenance"]["paused"]
                            and data["maintenance"]["operating_mode"] != "platform_maintenance"
                            and item["id"] not in hub.operations.blocked
                            and item["id"] not in hub.operations.recovery_blocked
                            and hub.operations.initialized
                            and not hub.ledger.quarantined(item["id"].hex))
            item.update(connected=current, reachable=bool(current and peer.reachable),
                        idle=bool(current and peer.idle and not assigned), assigned=assigned)
            for model in item["inventory"]:
                artifact = peer.configs.get(model["configuration_id"]) if current and peer.reachable else None
                model["loaded"] = bool(artifact and artifact.loaded) if current and peer.reachable else None
                model["ready"] = bool(artifact and model["ready"])
                # Server readiness is separate from route-specific admission.
                model["available"] = bool(model["ready"] and eligible and peer.idle and not assigned)
            # A disconnected peer has no current snapshot. No unscoped cache.
            latest = hub.telemetry.get(item["id"])
            if latest:
                session, generation, epoch, received, frame = latest
                stale = not current or session != peer.session or (generation, epoch) != (peer.g, peer.e) or monotonic() - received > 30
                item["resources"] = frame.resources.model_dump()
                item["resources"].update(stale=stale)
                item["runtime_status"] = frame.runtime if not stale else "unknown"
                if not stale:
                    item["capacity"] = {"disk_free":frame.disk_free,"memory_available":frame.memory_available}
    queue = getattr(hub, "queue", None)
    data["queue"] = {
        "waiting": sum(t.q["account"] == data["account"] for t in queue.pending) if queue else 0,
        "active": sum(q["account"] == data["account"] for q in queue.running.values()) if queue else 0,
    }
    # Progress is explicitly transient and only for the actor's own active
    # operation, exact session/epoch, not a spectator or historical receipt.
    for operation in data["operations"]:
        peer = hub.sessions.get(operation["server_id"])
        latest = hub.telemetry.get(operation["server_id"])
        ident = str(operation["id"])
        active = hub.operations.active.get(ident)
        if (peer and latest and active and active[0] is peer and peer.fresh()
            and latest[0] == peer.session and latest[1:3] == (peer.g, peer.e)
            and monotonic() - latest[3] < 20 and latest[4].progress
            and latest[4].progress.id == ident
            and operation["state"] in ("acknowledged", "executing")):
            operation["progress"] = latest[4].progress.model_dump(exclude={"id"})
        else:
            operation["progress"] = None
    return data


def encode(data):
    raw = json.dumps(jsonable_encoder(data), separators=(",", ":"), allow_nan=False)
    check(len(raw.encode()) <= MAX_SNAPSHOT, 503, "snapshot_too_large")
    return raw


class Streams:
    def __init__(self):
        self.active = 0

    async def response(self, hub, token, request, public=False):
        check(self.active < LIMIT, 429, "subscription_capacity")
        # Authenticate before starting response headers.
        encode(await (projection(hub, token, public=True) if public else projection(hub, token)))
        check(self.active < LIMIT, 429, "subscription_capacity")

        self.active += 1
        released = False
        def release():
            nonlocal released
            if not released:
                released = True
                self.active -= 1

        async def events():
            previous = None
            try:
                while not hub.closing and not await request.is_disconnected():
                    # Reauthorize even for the first frame, not just subscription.
                    current = json.loads(encode(await (projection(hub, token, public=True) if public else projection(hub, token))))
                    if previous is None:
                        previous = current
                        yield "event: snapshot\ndata: " + encode(current) + "\n\n"
                    elif previous != current:
                        # Top-level replacements, not append-only deltas. This
                        # also removes data after a sharing/permission change.
                        changed = {k: value for k, value in current.items()
                                   if previous.get(k) != value}
                        previous = current
                        yield "event: update\ndata: " + encode(changed) + "\n\n"
                    else:
                        yield ": keepalive\n\n"
                    await asyncio.sleep(POLL)
            except (Fault, ValueError):
                # Client discards cached projection on stream termination.
                yield "event: reset\ndata: {}\n\n"
            finally:
                release()

        from starlette.background import BackgroundTask
        return StreamingResponse(events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}, background=BackgroundTask(release))
