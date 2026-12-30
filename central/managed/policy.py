"""Bound V3 management operations for bearer sessions and CSRF-checked browsers."""

import re
import secrets
from uuid import UUID
from .identity import call, whoami
from .service import check, digest
from gateway.schemas import MODELS

READS = {
    "enrollment-status": "SELECT * FROM ownio.v3_enrollment_status(%s)",
    "servers": "SELECT * FROM ownio.v3_servers(%s)",
    "configurations": "SELECT * FROM ownio.v3_models(%s)",
    "model-reviews": "SELECT * FROM ownio.v3_model_reviews(%s)",
    "inventory": "SELECT * FROM ownio.v3_server_inventory(%s,%s)",
    "policy-history": "SELECT * FROM ownio.v3_history(%s,NULL,NULL,50)",
}
WRITES = {
    "enroll-review": ("id approve", "SELECT ownio.v3_enroll_review(%s,%s,%s)"),
    "enroll-cancel": ("id", "SELECT ownio.v3_enroll_cancel(%s,%s)"),
    "model-create": (
        "personal alias artifact_digest runtime_tag model_version quantization parameter_count supports_thinking context_limit output_limit license_identifier license_reference capabilities",
        "SELECT ownio.v3_model_create(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS id",
    ),
    "model-review": ("id decision", "SELECT ownio.v3_model_review(%s,%s,%s)"),
    "model-submit": ("id", "SELECT ownio.v3_model_submission(%s,%s) AS id"),
    "model-decision": ("id global_id", "SELECT ownio.v3_model_decision(%s,%s,%s)"),
    "model-policy": (
        "server configuration personal shared",
        "SELECT ownio.v3_model_policy(%s,%s,%s,%s,%s)",
    ),
    "server-preference": (
        "server mode desired local_opt_in",
        "SELECT ownio.v3_server_preference(%s,%s,%s,%s,%s)",
    ),
    "shared-control": ("server desired", "SELECT ownio.v3_shared_control(%s,%s,%s)"),
}
OPS = set(READS) | set(WRITES) | {"enroll-issue", "registry", "legacy-challenge", "fleet-activity"}


def validated(data, fields):
    check(isinstance(data, dict) and set(data) == set(fields.split()), 400, "invalid_request")
    for k, v in data.items():
        if k == "global_id" and v is None:
            continue
        if k in ("server", "id", "configuration", "global_id"):
            check(type(v) is str, 400, "invalid_request")
            data[k] = UUID(v)
        elif k in ("approve", "personal", "shared", "supports_thinking", "local_opt_in"):
            check(type(v) is bool, 400, "invalid_request")
        elif k in ("parameter_count", "context_limit", "output_limit"):
            check(type(v) is int and 0 < v < 2**63, 400, "invalid_request")
        elif k == "capabilities":
            check(
                type(v) is list
                and len(v) <= 6
                and all(type(x) is str for x in v)
                and len(set(v)) == len(v)
                and "chat" in v,
                400,
                "invalid_request",
            )
        else:
            check(type(v) is str and 0 < len(v) <= 512 and v.isprintable(), 400, "invalid_request")
    return tuple(data[k] for k in fields.split())


def operation(hub, token, op, data):
    store = hub.control.store
    v = digest(token)
    actor = whoami(store, v)
    if op == "legacy-challenge":
        sid, label = validated(data, "server label")
        return hub.challenge(sid, label, actor, v)
    if op == "registry":
        sid, kind = validated(data, "server operation")
        check(
            kind in ("provision", "rotate", "revoke", "deregister", "reconcile"), 400, "invalid_request"
        )
        row = hub.registry.machine(sid)
        check(
            row
            and actor["id"] == row["account"]
            and (actor["role"] == "owner" or actor["is_contributor"])
        )
        if kind in ("rotate", "revoke", "deregister") and not hub.registry.pending(sid):
            with store.tx() as db:
                call(db, "SELECT ownio.v3_registry_request(%s,%s,%s)", (v, sid, kind))
        return hub.registry.apply(sid, kind, row["account"])
    with store.tx() as db:
        if op == "fleet-activity":
            from .activity import request
            current = call(db,"SELECT * FROM ownio.v3_whoami(%s)",(v,))
            check(current==actor,403,"scope_changed")
            return request(db,v,current,data)
        if op == "enroll-issue":
            (label,) = validated(data, "label")
            secret = "ownio_enroll_" + secrets.token_urlsafe(32)
            row = call(db, "SELECT ownio.v3_enroll_issue(%s,%s,%s) AS id", (v, label, digest(secret)))
            issued = call(db, "SELECT expires_at FROM ownio.v3_enrollment_status(%s) WHERE id=%s", (v,row["id"]))
            return {**row, **issued, "token": secret}
        if op in READS:
            args = validated(data, "server" if op == "inventory" else "")
            rows = call(db, READS[op], (v, *args), many=True)
            if op == "model-reviews":
                # Review details are limited to an actual submitted record.
                # The existing worker can read configurations, but never use
                # it for discovery of another account's unsubmitted inventory.
                ids = [r["private_configuration"] for r in rows]
                if ids:
                    with store.trusted() as reader:
                        details = call(reader, """SELECT id,private_owner,model_id,artifact_digest,runtime_tag,
                            model_version,quantization,parameter_count,supports_thinking,context_limit,
                            output_limit,license_identifier,license_reference,capabilities
                            FROM ownio.model_configurations WHERE id=ANY(%s)""", (ids,),many=True)
                    by_id = {d["id"]: d for d in details}
                    for r in rows:
                        d = by_id.get(r["private_configuration"])
                        if d and d["private_owner"] == r["account"]:
                            r["configuration"] = {k: v for k,v in d.items() if k != "private_owner"}
            if op == "inventory":
                sid = args[0]
                if actor["role"] == "owner":
                    scoped = call(db,"SELECT account,sharing_mode FROM ownio.v3_servers(%s) WHERE id=%s",(v,sid))
                    check(scoped and (scoped["account"]==actor["id"] or scoped["sharing_mode"]=="shared"))
                    if scoped["account"] != actor["id"]:
                        shared = call(db,"SELECT id FROM ownio.v3_models(%s) WHERE private_owner IS NULL AND approval_state='approved'",(v,),many=True)
                        allowed = {r["id"] for r in shared}
                        rows = [r for r in rows if r["configuration_id"] in allowed and r["share_preference"]]
                peer = hub.sessions.get(sid)
                machine = hub.registry.machine(sid)
                fresh = bool(
                    machine
                    and peer
                    and peer.fresh()
                    and peer.seen >= hub.control.fresh_after
                    and (peer.g, peer.e)
                    == (machine["credential_generation"], machine["authorization_epoch"])
                )
                for row in rows:
                    item = peer.configs.get(row["configuration_id"]) if fresh else None
                    row.update(
                        connected=fresh,
                        reachable=bool(fresh and peer.reachable),
                        installed=bool(item) if fresh and peer.reachable else None,
                        loaded=bool(item and item.loaded) if fresh and peer.reachable else None,
                        ready=bool(
                            item
                            and row["ready"]
                            and machine["state"] == "enabled"
                            and peer.idle
                            and sid not in hub.reserved
                            and not hub.ledger.quarantined(sid.hex)
                        ),
                    )
                if actor["id"] == machine["account"] and fresh and peer.reachable:
                    matched = {a.runtime_tag for a in peer.configs.values()}
                    for item in peer.installed:
                        if item.runtime_tag not in matched:
                            rows.append(
                                dict(
                                    configuration_id=None,
                                    runtime_tag=item.runtime_tag,
                                    installed=True,
                                    loaded=item.loaded,
                                    ready=False,
                                    share_preference=False,
                                    personal_enabled=False,
                                    connected=True,
                                    reachable=True,
                                )
                            )
            if op == "servers":
                for row in rows:
                    if row["account"] != actor["id"]:
                        row.pop("account")
                        if row["sharing_mode"] == "private":
                            for key in ("state","approval_state","provisioning_state","ready_until"):
                                row.pop(key,None)
            return rows
        fields, sql = WRITES[op]
        args = validated(data, fields)
        if op == "model-create":
            check(
                MODELS.get(data["alias"], data["runtime_tag"]) == data["runtime_tag"],
                400,
                "invalid_configuration",
            )
            check(
                data["runtime_tag"] == data["runtime_tag"].strip()
                and ":" in data["runtime_tag"]
                and re.fullmatch(r"sha256:[0-9a-f]{64}", data["artifact_digest"])
                and data["supports_thinking"] == ("thinking" in data["capabilities"]),
                400,
                "invalid_configuration",
            )
        if op == "model-decision" and data["global_id"]:
            check(actor["role"] == "owner")
            req = call(
                db,
                "SELECT private_configuration FROM ownio.v3_model_reviews(%s) WHERE id=%s",
                (v, data["id"]),
            )
            check(req)
            with store.trusted() as reader:
                check(
                    call(
                        reader,
                        """SELECT p.id FROM ownio.model_configurations p,ownio.model_configurations g
                    WHERE p.id=%s AND g.id=%s AND p.license_identifier=g.license_identifier
                    AND p.license_reference=g.license_reference AND p.capabilities @> g.capabilities
                    AND g.capabilities @> p.capabilities""",
                        (req["private_configuration"], data["global_id"]),
                    )
                )
        result = call(db, sql, (v, *args))
        return {"ok": True, **({"id": result["id"]} if "id" in result else {})}


def capacity(store, token):
    from .identity import action
    from datetime import timedelta

    actor = whoami(store, digest(token))
    q = action(store, token, "usage", {})
    with store.trusted() as db:
        busy = call(
            db,
            """SELECT id,source,model,outcome,5120 AS charged,'reserved' AS provenance
            FROM ownio.requests WHERE account=%s AND ended IS NULL LIMIT 1""",
            (actor["id"],),
        )
        clock = call(
            db,
            """SELECT clock_timestamp() AS now,(SELECT admitted+interval '60 seconds'
            FROM ownio.requests WHERE account=%s AND admitted>clock_timestamp()-interval '60 seconds'
            ORDER BY admitted DESC OFFSET %s LIMIT 1) AS retry""",
            (actor["id"], q["shared_rpm"] - 1),
        )
    reset = clock["now"].replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    q["used"].update(
        rpm=q["rpm_used"], tokens=q["charged_tokens"], daily=q["daily_used"], reset_utc=reset
    )
    q["limits"].update(rpm=q["shared_rpm"], tokens=q["token_limit"], daily=q["daily_limit"])
    left = q["remaining"]
    for k, limit in q["limits"].items():
        left[k] = None if limit is None else max(0, limit - q["used"][k])
    ok = (
        left["rpm"] > 0
        and (left["daily"] is None or left["daily"] > 0)
        and (left["tokens"] is None or left["tokens"] >= 5120)
    )
    return dict(**q, outstanding=busy, reservation=5120, rpm_retry_utc=clock["retry"], quota_eligible=ok)


def history(store, token, op, data):
    from . import reports

    v = digest(token)
    actor = whoami(store, v)
    with store.tx() as db:
        if op == "request":
            from datetime import timedelta
            now = call(db,"SELECT clock_timestamp() AS now")["now"]
            floor = now-timedelta(days=90)+timedelta(seconds=1)
            lower = reports.timestamp(data["admitted"]) if "admitted" in data else floor
            upper = min(now, lower+timedelta(microseconds=1)) if "admitted" in data else now
            check(floor<=lower<upper,404,"missing")
            result = call(
                db,
                """SELECT *,prompt_tokens+completion_tokens AS total_tokens FROM
                ownio.v3_report_rows(%s,%s,%s,n=>10000) WHERE id=%s""",
                (v, lower, upper, data["id"]),
            )
            check(result, 404, "missing")
            return reports.safe(result)
        info, _, _ = reports.bounds(db, actor, data, scoped=True, daily=op == "analytics")
        if op == "analytics":
            return {**info, **reports.daily_aggregate(db, v, info, data)}
        before = rid = None
        if "cursor" in data:
            check("as_of" in data, 400, "invalid_cursor")
            stamp, ref = data["cursor"].split("|")
            before, rid = reports.timestamp(stamp), UUID(ref)
        args = (
            v,
            info["start"],
            info["end_exclusive"],
            before,
            rid,
            data.get("model"),
            data.get("key_id"),
            data.get("source"),
            data.get("outcome"),
            10000 if op == "export" else 51,
        )
        rows = call(
            db,
            """SELECT *,prompt_tokens+completion_tokens AS total_tokens
            FROM ownio.v3_report_rows(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            args,
            many=True,
        )
        if op == "export":
            check(len(rows) < 10000, 413, "narrow_export")
            return reports.export(rows), info
        cursor = None
        if len(rows) > 50:
            cursor = rows[49]["admitted"].isoformat() + "|" + str(rows[49]["id"])
        return dict(**info, items=[reports.safe(r) for r in rows[:50]], next=cursor)
