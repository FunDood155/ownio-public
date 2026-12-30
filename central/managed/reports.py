"""Account-scoped read models. No raw request rows cross the developer boundary."""

import csv
import io
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from gateway.keys import Fault
from gateway.schemas import MODELS

FIELDS = """r.id,r.admitted,r.ended,r.source,r.key_id,k.label,r.model,r.outcome,r.status,r.code,
r.prompt_tokens,r.completion_tokens,r.prompt_tokens+r.completion_tokens AS total_tokens,
r.charged,r.provenance,r.finish_reason,r.timings"""
JOIN = " FROM requests r LEFT JOIN credentials k ON (k.account,k.id)=(r.account,r.key_id) "
TIMES = (
    "queue_s",
    "prepare_s",
    "load_ns",
    "inference_s",
    "first_content_s",
    "wall_s",
    "input_tps",
    "output_tps",
)
CSV_FIELDS = (
    "id",
    "admitted",
    "ended",
    "model",
    "source",
    "key_ref",
    "key_id",
    "label",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "charged",
    "provenance",
    "wall_s",
    "outcome",
    "finish_reason",
)
EXPORT_LIMIT = 10000
PAGE = 50


def safe(row):
    row["timings"] = {k: row["timings"][k] for k in TIMES if k in row["timings"]}
    row["key_ref"] = row["key_id"].hex[:12] if row["key_id"] else None
    return row


def history(db, account, offset):
    rows = db.execute(
        f"SELECT {FIELDS} {JOIN} WHERE r.account=%s ORDER BY admitted DESC,r.id LIMIT 50 OFFSET %s",
        (account, offset),
    ).fetchall()
    return [safe(r) for r in rows]


def timestamp(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo != UTC:
        raise ValueError
    return t


def bounds(db, user, data, *, scoped=False, daily=False):
    now = db.execute("SELECT clock_timestamp() t").fetchone()["t"]
    cut = timestamp(data["as_of"]) if "as_of" in data else now
    if cut > now or cut < now - timedelta(minutes=15):
        raise Fault(400, "expired_window")
    period = data.get("period", "30d")
    if period == "custom":
        start = date.fromisoformat(data.get("start", ""))
        end = date.fromisoformat(data.get("end", ""))
        if not 0 <= (end - start).days < (367 if daily else 90 if scoped else 30) or end > cut.date():
            raise ValueError
    else:
        days = {"today": 1, "7d": 7, "30d": 30, **({"90d": 90} if scoped else {})}.get(period)
        if not days or "start" in data or "end" in data:
            raise ValueError
        end = cut.date()
        start = end - timedelta(days=days - 1)
    lower = datetime.combine(start, time.min, UTC)
    upper = min(cut, datetime.combine(end + timedelta(days=1), time.min, UTC))
    floor = now - timedelta(days=90 if scoped else 30)
    if lower >= upper or (not daily and lower < floor):
        raise Fault(400, "outside_retention")
    clauses = ["r.account=%s", "r.admitted>=%s", "r.admitted<%s"]
    args = [user["id"], lower, upper]
    for key, options in (
        ("model", None if scoped else MODELS),
        ("source", ("api", "playground")),
        ("outcome", ("queued", "running", "completed", "cancelled", "failed", "rejected")),
        ("key_id", None),
    ):
        if key in data:
            if options and data[key] not in options:
                raise ValueError
            clauses.append(f"r.{key}=%s")
            args.append(data[key])
    info = {
        "start": lower,
        "end_exclusive": upper,
        "as_of": cut,
        "retention_floor": floor,
        "account_created": user.get("created"),
        "partial": "created" not in user or lower < user["created"],
    }
    return info, " AND ".join(clauses), args


def aggregate(db, where, args, *, scoped=False):
    source = "ownio.v3_report_rows(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)" if scoped else "requests"
    # One statement snapshot across totals and every dimension, including NULL key.
    rows = db.execute(
        f"""
        SELECT grouping(admitted::date,model,key_id,source,outcome) AS mask,
        admitted::date AS day,model,key_id,source,outcome,count(*) requests,
        sum(prompt_tokens) prompt_tokens,sum(completion_tokens) completion_tokens,
        sum(prompt_tokens+completion_tokens) total_tokens,count(prompt_tokens+completion_tokens) measured_samples,
        sum(charged) charged,avg((timings->>'wall_s')::float8) avg_wall_s,
        count(timings->>'wall_s') wall_samples,
        avg((timings->>'inference_s')::float8) avg_inference_s,
        count(timings->>'inference_s') inference_samples
        FROM {source} r WHERE {where}
        GROUP BY GROUPING SETS ((),(admitted::date),(model),(key_id),(source),(outcome))
        ORDER BY mask,day,model,key_id,source,outcome LIMIT 5001""",
        args,
    ).fetchall()
    if len(rows) > 5000:
        raise Fault(413, "narrow_report")
    groups = {15: "days", 23: "models", 27: "keys", 29: "sources", 30: "outcomes"}
    result = {v: [] for v in groups.values()}
    for row in rows:
        mask = row.pop("mask")
        if mask == 31:
            if scoped and row["requests"] >= 10000:
                raise Fault(413, "narrow_report")
            result["totals"] = row
        else:
            result[groups[mask]].append(row)
    return result


def cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(CSV_FIELDS)
    for row in rows:
        row["wall_s"] = safe(row)["timings"].get("wall_s")
        writer.writerow(cell(row[k]) for k in CSV_FIELDS)
    return out.getvalue()


def report(db, user, op, data):
    if op == "request":
        row = db.execute(
            f"SELECT {FIELDS} {JOIN} WHERE r.account=%s AND r.id=%s", (user["id"], data["id"])
        ).fetchone()
        if not row:
            raise Fault(404, "missing")
        return safe(row)
    info, where, args = bounds(db, user, data)
    if op == "analytics":
        return {**info, **aggregate(db, where, args)}
    if "cursor" in data:
        if "as_of" not in data:
            raise ValueError
        t, rid = data["cursor"].split("|")
        where += " AND (r.admitted,r.id)<(%s,%s)"
        args.extend([timestamp(t), UUID(rid)])
    limit = EXPORT_LIMIT if op == "export" else PAGE
    rows = db.execute(
        f"SELECT {FIELDS} {JOIN} WHERE {where} ORDER BY r.admitted DESC,r.id DESC LIMIT %s",
        [*args, limit + 1],
    ).fetchall()
    if op == "export":
        if len(rows) > limit:
            raise Fault(413, "narrow_export")
        return export(rows), info
    cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        cursor = f"{last['admitted'].isoformat()}|{last['id']}"
    return {**info, "items": [safe(row) for row in rows[:limit]], "next": cursor}


def daily_aggregate(db, verifier, info, data):
    """Whole UTC days compose archive and recent facts. Today's partial day
    uses detail at the exact cutoff, so the same filters/history remain valid."""
    start, end = info["start"], info["end_exclusive"]
    midnight = datetime.combine(info["as_of"].date(), time.min, UTC)
    past_end = min((end - timedelta(microseconds=1)).date(),
                   midnight.date() - timedelta(days=1))
    sources, args = [], []
    if start.date() <= past_end:
        sources.append("""SELECT day,model,key_id,source,outcome,requests,
             input_tokens AS prompt_tokens,output_tokens AS completion_tokens,
             measured_tokens AS total_tokens,measured_samples,charged,
             wall_sum,wall_samples,inference_sum,inference_samples,0 AS partial_rows
             FROM ownio.v3_personal_daily(%s,%s,%s)""")
        args.extend((verifier, start.date(), past_end))
    if end > midnight:
        sources.append("""SELECT (admitted AT TIME ZONE 'UTC')::date AS day,
             model,key_id,source,outcome,1 AS requests,prompt_tokens,completion_tokens,
             prompt_tokens::bigint+completion_tokens AS total_tokens,
             (prompt_tokens IS NOT NULL AND completion_tokens IS NOT NULL)::int AS measured_samples,
             charged,(timings->>'wall_s')::float8 AS wall_sum,
             (timings?'wall_s')::int AS wall_samples,(timings->>'inference_s')::float8 AS inference_sum,
             (timings?'inference_s')::int AS inference_samples,1 AS partial_rows
             FROM ownio.v3_report_rows(%s,%s,%s,n=>10000)""")
        args.extend((verifier, max(start, midnight), end))
    clauses = ["TRUE"]
    for key in ("model", "key_id", "source", "outcome"):
        if key in data:
            clauses.append(f"{key}=%s")
            args.append(data[key])
    rows = db.execute(f"""
        WITH facts AS MATERIALIZED ({" UNION ALL ".join(sources)}),
        grouped AS (
            SELECT grouping(day,model,key_id,source,outcome) AS mask,
            day,model,key_id,source,outcome,coalesce(sum(requests),0)::bigint requests,
            sum(prompt_tokens)::bigint prompt_tokens,sum(completion_tokens)::bigint completion_tokens,
            sum(total_tokens)::bigint total_tokens,coalesce(sum(measured_samples),0)::bigint measured_samples,
            sum(charged)::bigint charged,sum(wall_sum)/nullif(sum(wall_samples),0) avg_wall_s,
            coalesce(sum(wall_samples),0)::bigint wall_samples,
            sum(inference_sum)/nullif(sum(inference_samples),0) avg_inference_s,
            coalesce(sum(inference_samples),0)::bigint inference_samples
            FROM facts WHERE {" AND ".join(clauses)}
            GROUP BY GROUPING SETS ((),(day),(model),(key_id),(source),(outcome))
        )
        SELECT *, (SELECT coalesce(sum(partial_rows),0) FROM facts) AS partial_rows
        FROM grouped ORDER BY mask,day,model,key_id,source,outcome LIMIT 5001
        """, args).fetchall()
    if len(rows)>5000 or any(r["partial_rows"]>=10000 for r in rows):
        raise Fault(413,"narrow_report")
    groups = {15:"days",23:"models",27:"keys",29:"sources",30:"outcomes"}
    result = {v:[] for v in groups.values()}
    for row in rows:
        row.pop("partial_rows")
        mask = row.pop("mask")
        if mask == 31:
            result["totals"] = row
        else:
            result[groups[mask]].append(row)
    return result
