"""Transactional account, authorization and usage operations."""

import hashlib
import re
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from psycopg.types.json import Jsonb

from gateway.keys import Fault
from gateway.schemas import MODELS

from .reports import history, report

HASH = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
DUMMY = HASH.hash(secrets.token_urlsafe(32))
DEFAULTS = {
    "owner": (10, 200, 100000, 5),
    "admin": (10, 150, 75000, 5),
    "contributor": (5, 100, 50000, 5),
    "developer": (3, 50, 25000, 5),
}
FIELDS = ("rpm", "daily", "tokens", "keys")
PERMISSIONS = {
    "accounts",
    "reset",
    "contributions",
    "servers",
    "controls",
    "quotas",
    "usage",
    "status",
    "keys",
    "priority",
}
PUBLIC = "id,username,display_name,status,role,permissions,created"
BUDGET = 5120


def check(ok, status=403, code="forbidden"):
    if not ok:
        raise Fault(status, code)


def username(name, owner=False):
    name = name.strip().lower()
    check(
        re.fullmatch(r"[a-z][a-z0-9_.-]{1,31}", name)
        and (owner or len(name) >= 3)
        and name not in {"owner", "ownio", "root", "admin", "system", "support", "api", "null"},
        400,
        "invalid_username",
    )
    return name


def password(value, confirm, *, owner=False):
    check(value == confirm, 400, "password_mismatch" if owner else "weak_password")
    check(
        (13 if owner else 14) <= len(value) <= 128, 400, "password_length" if owner else "weak_password"
    )
    check(
        len(set(value)) >= 6
        and value.strip() == value
        and value.casefold() not in {"password123456", "1234567890123456", "qwertyuiop123456"},
        400,
        "weak_password",
    )
    return HASH.hash(value)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def audit(db, actor, action, target=None, result="ok", changes=None):
    db.execute(
        "INSERT INTO audit(actor,action,target,result,changes) VALUES(%s,%s,%s,%s,%s)",
        (actor, action, str(target) if target else None, result, Jsonb(changes or {})),
    )


def can(user, permission):
    return user["role"] == "owner" or (user["role"] == "admin" and permission in user["permissions"])


def session(db, token):
    check(re.fullmatch(r"ownio_(?:session|browser)_[A-Za-z0-9_-]{43}", token), 401, "invalid_session")
    user = db.execute(
        f"""SELECT {PUBLIC} FROM accounts WHERE status='active' AND id=(
        SELECT account FROM sessions WHERE verifier=%s AND expires>now() AND revoked IS NULL)
        FOR UPDATE""",
        (digest(token),),
    ).fetchone()
    check(
        user
        and db.execute(
            """SELECT 1 FROM sessions WHERE verifier=%s
        AND expires>clock_timestamp() AND revoked IS NULL""",
            (digest(token),),
        ).fetchone(),
        401,
        "invalid_session",
    )
    return user


def register(store, data, owner=False):
    name = username(data["username"], owner)
    display = data["display_name"].strip()
    check(display.isprintable() and 1 <= len(display) <= 64, 400, "invalid_display")
    verifier = password(data["password"], data["confirmation"], owner=owner)
    with store.tx() as db:
        if not owner:
            check(
                db.execute("SELECT registration FROM controls FOR SHARE").fetchone()["registration"],
                403,
                "registration_closed",
            )
        user = db.execute(
            """INSERT INTO accounts(username,display_name,password_hash,status,role)
            VALUES(%s,%s,%s,%s,%s) RETURNING id""",
            (
                name,
                display,
                verifier,
                "active" if owner else "pending",
                "owner" if owner else "developer",
            ),
        ).fetchone()
        audit(db, user["id"], "bootstrap" if owner else "register")
        return {"status": "active" if owner else "pending"}


def login(store, data, *, browser=False):
    with store.tx() as db:
        row = db.execute(
            "SELECT id,password_hash FROM accounts WHERE username=%s",
            (data["username"].strip().lower(),),
        ).fetchone()
    try:
        HASH.verify(row["password_hash"] if row else DUMMY, data["password"])
    except VerificationError:
        raise Fault(401, "invalid_credentials") from None
    with store.tx() as db:
        check(
            row
            and db.execute(
                """SELECT id FROM accounts WHERE id=%s AND status='active'
            AND (role='owner' OR char_length(username)>=3)
            AND password_hash=%s FOR UPDATE""",
                (row["id"], row["password_hash"]),
            ).fetchone(),
            401,
            "invalid_credentials",
        )
        token = ("ownio_browser_" if browser else "ownio_session_") + secrets.token_urlsafe(32)
        db.execute(
            """UPDATE sessions SET revoked=now() WHERE verifier IN
            (SELECT verifier FROM sessions WHERE account=%s AND revoked IS NULL ORDER BY created DESC OFFSET 7)""",
            (row["id"],),
        )
        db.execute(
            "INSERT INTO sessions(verifier,account,expires) VALUES(%s,%s,now()+interval '12 hours')",
            (digest(token), row["id"]),
        )
        audit(db, row["id"], "login")
        return {"session": token, "expires_in": 43200}


def policy(db, user):
    overrides = db.execute("SELECT * FROM limits WHERE account=%s", (user["id"],)).fetchone() or {}
    return {k: overrides.get(k) or n for k, n in zip(FIELDS, DEFAULTS[user["role"]])}


def usage(db, user):
    cap = policy(db, user)
    row = db.execute(
        """SELECT count(*) FILTER(WHERE admitted>now()-interval '60 seconds') rpm,
        count(*) FILTER(WHERE admitted>=current_date) daily,
        coalesce(sum(charged) FILTER(WHERE admitted>=current_date),0) tokens,
        (current_date+interval '1 day')::timestamptz AS reset_utc,
        array_agg(admitted ORDER BY admitted DESC) FILTER(WHERE admitted>now()-interval '60 seconds') recent FROM requests WHERE account=%s
        AND admitted>=least(current_date::timestamptz,now()-interval '60 seconds') AND outcome<>'rejected'""",
        (user["id"],),
    ).fetchone()
    row["keys"] = db.execute(
        """SELECT count(*) n FROM credentials WHERE account=%s AND revoked IS NULL
        AND (expires IS NULL OR expires>now())""",
        (user["id"],),
    ).fetchone()["n"]
    recent = row.pop("recent") or []
    retry = recent[cap["rpm"] - 1] + timedelta(seconds=60) if len(recent) >= cap["rpm"] else None
    active = db.execute(
        """SELECT id,source,model,outcome,charged,provenance FROM requests
                         WHERE account=%s AND ended IS NULL""",
        (user["id"],),
    ).fetchone()
    remaining = {k: max(0, cap[k] - row[k]) for k in FIELDS}
    eligible = not active and retry is None and remaining["daily"] > 0 and remaining["tokens"] >= BUDGET
    return {
        "limits": cap,
        "used": row,
        "remaining": remaining,
        "reservation": BUDGET,
        "outstanding": active,
        "quota_eligible": eligible,
        "rpm_retry_utc": retry,
    }


def invalidate(db, uid):
    for table in ("sessions", "credentials"):
        db.execute(f"UPDATE {table} SET revoked=now() WHERE account=%s AND revoked IS NULL", (uid,))


def action(store, token, op, d, root):
    with store.tx() as db:
        u = session(db, token)
        uid = u["id"]
        offset = d.get("offset", 0)
        if op in ("me", "catalog"):
            return u
        if op in ("requests", "request", "analytics", "export"):
            return report(db, u, op, d)
        if op == "profile":
            display = d["display_name"].strip()
            check(display.isprintable() and 1 <= len(display) <= 64, 400, "invalid_display")
            db.execute("UPDATE accounts SET display_name=%s WHERE id=%s", (display, uid))
        elif op == "password":
            hashed = db.execute("SELECT password_hash FROM accounts WHERE id=%s", (uid,)).fetchone()
            try:
                HASH.verify(hashed["password_hash"], d["current"])
            except VerificationError:
                raise Fault(403, "invalid_credentials") from None
            updated = password(d["password"], d["confirmation"], owner=u["role"] == "owner")
            db.execute("UPDATE accounts SET password_hash=%s WHERE id=%s", (updated, uid))
            db.execute(
                """UPDATE sessions SET revoked=now() WHERE account=%s
                       AND verifier<>%s AND revoked IS NULL""",
                (uid, digest(token)),
            )
        elif op == "key-rename":
            check(
                db.execute(
                    """UPDATE credentials SET label=%s WHERE id=%s AND account=%s
                              RETURNING id""",
                    (d["label"], d["id"], uid),
                ).fetchone(),
                404,
                "missing",
            )
        elif op == "logout":
            db.execute("UPDATE sessions SET revoked=now() WHERE verifier=%s", (digest(token),))
        elif op == "key-create":
            check(usage(db, u)["remaining"]["keys"], 409, "key_limit")
            secret = "ownio_sk_" + secrets.token_urlsafe(32)
            key = db.execute(
                """INSERT INTO credentials(account,label,verifier,expires)
                VALUES(%s,%s,%s,%s) RETURNING id""",
                (
                    uid,
                    d["label"],
                    digest(secret),
                    db.execute("SELECT now() t").fetchone()["t"] + timedelta(days=d["days"])
                    if d.get("days")
                    else None,
                ),
            ).fetchone()
            audit(db, uid, op, key["id"])
            return {**key, "secret": secret}
        elif op == "keys":
            return db.execute(
                """SELECT id,label,created,expires,revoked,last_inference_at,
                left(replace(id::text,'-',''),12) key_ref FROM credentials
                WHERE account=%s ORDER BY created DESC,id LIMIT 50 OFFSET %s""",
                (uid, offset),
            ).fetchall()
        elif op == "key-revoke":
            check(
                db.execute(
                    """UPDATE credentials SET revoked=now() WHERE id=%s AND revoked IS NULL
                AND (account=%s OR (%s AND account IN (SELECT id FROM accounts WHERE role IN ('developer','contributor')))
                OR %s) RETURNING id""",
                    (
                        d["id"],
                        uid,
                        not token.startswith("ownio_browser_") and can(u, "keys"),
                        not token.startswith("ownio_browser_") and u["role"] == "owner",
                    ),
                ).fetchone()
            )
        elif op == "apply":
            check(u["role"] == "developer")
            db.execute(
                """INSERT INTO applications(account,status) VALUES(%s,'pending')
                ON CONFLICT(account) DO UPDATE SET status='pending',updated=now() WHERE applications.status='rejected'""",
                (uid,),
            )
        elif op in ("accounts", "applications", "audit", "global", "controls", "fleet"):
            perm = {
                "accounts": "accounts",
                "applications": "contributions",
                "audit": "usage",
                "global": "usage",
                "controls": "controls",
                "fleet": "servers",
            }[op]
            check(can(u, perm))
            sql = {
                "accounts": f"SELECT {PUBLIC} FROM accounts ORDER BY created,id",
                "applications": "SELECT * FROM applications ORDER BY updated DESC,account",
                "audit": "SELECT * FROM audit ORDER BY id DESC",
                "global": "SELECT account,outcome,count(*) requests,sum(charged) tokens FROM requests GROUP BY account,outcome ORDER BY account,outcome",
                "fleet": "SELECT id,account,models,state,updated FROM servers ORDER BY id",
                "controls": "SELECT * FROM controls",
            }[op]
            return db.execute(sql + " LIMIT 50 OFFSET %s", (offset,)).fetchall()
        elif op in ("usage", "history", "summary"):
            target = d.get("id", uid)
            check(target == uid or can(u, "usage"))
            account = db.execute("SELECT id,role FROM accounts WHERE id=%s", (target,)).fetchone()
            check(account, 404, "missing")
            if op == "usage":
                return usage(db, account)
            if op == "summary":
                return db.execute(
                    """SELECT key_id,model,outcome,count(*) requests,sum(charged) tokens
                    FROM requests WHERE account=%s GROUP BY key_id,model,outcome ORDER BY key_id,model,outcome
                    LIMIT 50 OFFSET %s""",
                    (target, offset),
                ).fetchall()
            return history(db, target, offset)
        elif op == "my-servers":
            check(u["role"] in ("contributor", "owner"))
            return db.execute(
                """SELECT s.id,s.models,s.state,count(r.id) jobs,sum(r.charged) tokens
                FROM servers s LEFT JOIN requests r ON s.id=r.server_id WHERE s.account=%s
                GROUP BY s.id ORDER BY s.id LIMIT 50 OFFSET %s""",
                (uid, offset),
            ).fetchall()
        elif op == "control":
            check(can(u, "controls"))
            field = d["field"]
            check(field in ("paused", "maintenance", "registration"))
            db.execute(f"UPDATE controls SET {field}=%s", (d["value"],))
        elif op == "model":
            check(can(u, "controls"))
            db.execute(
                """UPDATE controls SET disabled=CASE WHEN %s THEN array_remove(disabled,%s)
                ELSE array_append(array_remove(disabled,%s),%s) END""",
                (d["enabled"], d["model"], d["model"], d["model"]),
            )
        elif op == "adopt":
            from gateway.keys import lock, read_keys

            check(u["role"] == "owner")
            with lock(root, "keys.lock", exclusive=False):
                key = next(
                    (k for k in read_keys(root, "server") if k.id == d["id"].hex and not k.revoked),
                    None,
                )
            check(key and set(d["models"]) <= set(MODELS if key.models is None else key.models))
            check(
                db.execute(
                    "SELECT id FROM accounts WHERE id=%s AND role IN ('owner','contributor') AND status='active' FOR SHARE",
                    (d["account"],),
                ).fetchone()
            )
            db.execute(
                """INSERT INTO servers(id,account,binding,models,state) VALUES(%s,%s,%s,%s,'enabled')""",
                (d["id"], d["account"], digest(key.verifier), d["models"]),
            )
        elif op in ("server", "assignment"):
            server = db.execute("SELECT * FROM servers WHERE id=%s FOR UPDATE", (d["id"],)).fetchone()
            check(server and server["state"] != "revoked")
            check(
                can(u, "servers")
                or (
                    server["account"] == uid
                    and u["role"] == "contributor"
                    and op == "server"
                    and d["state"] in ("disabled", "draining")
                )
            )
            if op == "assignment":
                db.execute(
                    "UPDATE servers SET models=%s,updated=now() WHERE id=%s", (d["models"], d["id"])
                )
            else:
                db.execute(
                    "UPDATE servers SET state=%s,updated=now() WHERE id=%s", (d["state"], d["id"])
                )
        else:
            govern(db, u, op, d)
        changes = {
            k: v
            for k, v in d.items()
            if k in (*FIELDS, "enabled", "permissions", "state", "models", "value", "status", "approve")
        }
        if op == "adopt":
            changes["account"] = str(d["account"])
        audit(db, uid, op, d.get("id") or d.get("field") or d.get("model"), changes=changes)
        return {"ok": True}


def govern(db, u, op, d):
    perm = {
        "review": "accounts",
        "reset": "reset",
        "contribution": "contributions",
        "quota": "quotas",
        "admin": "owner",
    }[op]
    check(can(u, perm))
    target = d["id"]
    a = db.execute("SELECT * FROM accounts WHERE id=%s FOR UPDATE", (target,)).fetchone()
    check(a and (u["role"] == "owner" or (a["role"] not in ("owner", "admin") and target != u["id"])))
    check(a["role"] != "owner" or op == "quota")
    if op == "review":
        allowed = {
            "pending": ["active", "rejected"],
            "active": ["suspended"],
            "suspended": ["active"],
            "rejected": [],
        }
        check(d["status"] in allowed[a["status"]], 409, "invalid_transition")
        db.execute("UPDATE accounts SET status=%s WHERE id=%s", (d["status"], target))
        if d["status"] == "suspended":
            invalidate(db, target)
    elif op == "reset":
        db.execute(
            "UPDATE accounts SET password_hash=%s WHERE id=%s",
            (password(d["password"], d["confirmation"]), target),
        )
        invalidate(db, target)
    elif op == "contribution":
        if a["role"] == "contributor" and not d["approve"]:
            db.execute("UPDATE accounts SET role='developer' WHERE id=%s", (target,))
            db.execute(
                "UPDATE applications SET status='rejected',updated=now() WHERE account=%s", (target,)
            )
            db.execute(
                "UPDATE servers SET state='disabled',updated=now() WHERE account=%s AND state!='revoked'",
                (target,),
            )
            return
        check(a["role"] == "developer" and a["status"] == "active")
        check(
            db.execute(
                """UPDATE applications SET status=%s,updated=now() WHERE account=%s AND status='pending'
            RETURNING account""",
                ("approved" if d["approve"] else "rejected", target),
            ).fetchone()
        )
        if d["approve"]:
            db.execute("UPDATE accounts SET role='contributor' WHERE id=%s", (target,))
    elif op == "admin":
        check(u["role"] == "owner" and a["status"] == "active" and set(d["permissions"]) <= PERMISSIONS)
        check(d["enabled"] or a["role"] == "admin")
        # Existing API keys must never silently gain delegated status access.
        invalidate(db, target)
        if a["role"] == "contributor":
            db.execute(
                "UPDATE applications SET status='rejected',updated=now() WHERE account=%s", (target,)
            )
            db.execute(
                "UPDATE servers SET state='disabled',updated=now() WHERE account=%s AND state!='revoked'",
                (target,),
            )
        db.execute(
            "UPDATE accounts SET role=%s,permissions=%s WHERE id=%s",
            (
                "admin" if d["enabled"] else "developer",
                d["permissions"] if d["enabled"] else [],
                target,
            ),
        )
    elif op == "quota":
        db.execute(
            """INSERT INTO limits(account,rpm,daily,tokens,keys) VALUES(%s,%s,%s,%s,%s)
           ON CONFLICT(account) DO UPDATE SET rpm=excluded.rpm,daily=excluded.daily,
           tokens=excluded.tokens,keys=excluded.keys""",
            (target, *(d.get(k) for k in FIELDS)),
        )
