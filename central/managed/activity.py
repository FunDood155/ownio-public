"""Separate fleet aggregate perspectives using the existing scoped V7 contracts."""
from datetime import date
from uuid import UUID

from .identity import call
from .service import check
from gateway.keys import Fault


def permitted(actor, name):
    return actor["role"] == "owner" or (actor["is_admin"] and name in actor["permissions"])


def rows(db, verifier, actor, start, end, view=None, server=None, source=None, outcome=None, model=None):
    owner = actor["role"] == "owner"
    own = owner or actor["is_contributor"]
    shared = permitted(actor, "analytics.view")
    if view is not None:
        check((view == "own" and own) or (view == "shared" and shared)
              or (view == "private" and owner and server is not None))
        check(view != "private" or source is None and outcome is None and model is None,400,"invalid_request")
        if server is not None and view in ("own","private"):
            target = call(db,"SELECT id,account,sharing_mode FROM ownio.v3_servers(%s) WHERE id=%s",(verifier,server))
            check(target and ((view=="own" and target["account"]==actor["id"]) or
                              (view=="private" and target["account"]!=actor["id"] and target["sharing_mode"]=="private")))
    # v3_fleet_daily itself requires the actor's fresh role/session, and restricts
    # foreign rows for delegates to current Shared servers + historical Shared routes.
    # Own hardware is a distinct projection even for dual-role delegates.
    result = call(db, """WITH visible AS MATERIALIZED (
          SELECT id,account,sharing_mode FROM ownio.v3_servers(%s)
        ), facts AS MATERIALIZED (
          SELECT f.*,s.account,s.sharing_mode FROM ownio.v3_fleet_daily(%s,%s,%s,%s) f
          LEFT JOIN visible s ON s.id=f.server_id
          WHERE (%s::text IS NULL OR f.source=%s) AND (%s::text IS NULL OR f.outcome=%s)
          AND (%s::text IS NULL OR f.model=%s)
        ), scoped AS (
          SELECT *, 'own' AS projection FROM facts WHERE %s AND account=%s
          UNION ALL
          SELECT *, 'shared' AS projection FROM facts WHERE %s AND route_scope='shared'
            AND (sharing_mode='shared' OR (sharing_mode IS NULL AND NOT %s AND server_id IS NOT NULL))
          UNION ALL
          SELECT *, 'private' AS projection FROM facts WHERE %s AND sharing_mode='private' AND account<>%s
        )
        SELECT day,server_id,projection,sum(requests)::bigint AS requests,
          coalesce(sum(requests) FILTER(WHERE outcome='completed'),0)::bigint AS completed,
          coalesce(sum(requests) FILTER(WHERE outcome='failed'),0)::bigint AS failed,
          CASE WHEN projection<>'private' THEN sum(measured_tokens)::bigint END AS measured_tokens,
          CASE WHEN projection<>'private' THEN sum(measured_samples)::bigint END AS measured_samples,
          CASE WHEN projection<>'private' THEN sum(charged)::bigint END AS charged,
          CASE WHEN projection<>'private' THEN sum(wall_sum)/nullif(sum(wall_samples),0) END AS avg_wall_s,
          CASE WHEN projection<>'private' THEN sum(wall_samples)::bigint END AS wall_samples,
          CASE WHEN projection<>'private' THEN sum(inference_sum)/nullif(sum(inference_samples),0) END AS avg_inference_s,
          CASE WHEN projection<>'private' THEN sum(inference_samples)::bigint END AS inference_samples
        FROM scoped WHERE (%s::text IS NULL OR projection=%s)
        GROUP BY day,server_id,projection ORDER BY day,server_id,projection LIMIT 2049""",
        (verifier,verifier,start,end,server,source,source,outcome,outcome,model,model,
         own,actor["id"],shared,owner,owner,actor["id"],view,view),many=True)
    if len(result)>2048:
        raise Fault(413,"narrow_report")
    return result


def request(db, verifier, actor, data):
    check(type(data) is dict and {"view","start","end"}<=data.keys() and
          data.keys()<={"view","start","end","server","source","outcome","model"},400,"invalid_request")
    check(data["view"] in ("own","shared","private"),400,"invalid_request")
    start,end=date.fromisoformat(data["start"]),date.fromisoformat(data["end"])
    today=call(db,"SELECT current_date AS day")["day"]
    check(0<=(end-start).days<=366 and end<=today,400,"invalid_request")
    server=UUID(data["server"]) if data.get("server") else None
    source=data.get("source");outcome=data.get("outcome");model=data.get("model")
    check(source is None or source in ("api","playground"),400,"invalid_request")
    check(outcome is None or outcome in ("queued","running","completed","cancelled","failed","rejected"),400,"invalid_request")
    check(model is None or type(model) is str and 0<len(model)<=128 and model.isprintable(),400,"invalid_request")
    return rows(db,verifier,actor,start,end,data["view"],server,source,outcome,model)
