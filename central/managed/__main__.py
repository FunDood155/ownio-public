"""Offline operator commands. Never accept passwords in argv."""

import argparse
import getpass
import warnings

from central.config import ROOT
from gateway.keys import Fault
from gateway.state import lock

from .db import Store, configured, migrate, verify_schema
from .service import audit, check, invalidate, password, register, username


def cleanup(db):
    counts = []
    for table, field, days in (
        ("requests", "ended", 30),
        ("audit", "at", 90),
        ("sessions", "expires", 1),
    ):
        counts.append(
            db.execute(f"""DELETE FROM {table} WHERE ctid IN
            (SELECT ctid FROM {table} WHERE {field}<now()-interval '{days} days'
             ORDER BY {field} LIMIT 500 FOR UPDATE SKIP LOCKED)""").rowcount
        )
    return counts


def manage(command):
    if command == "migrate":
        migrate(configured("OWNIO_MIGRATION_URL"))
        return
    store = Store(configured())
    store.pool.open()
    try:
        with store.tx() as db:
            verify_schema(db)
            check(db.execute("SELECT 1 FROM controls").fetchone())
            if command == "cleanup":
                print("Expired requests, audit events, sessions", cleanup(db))
                return
        if command == "check":
            return
        with lock(ROOT, "instance"):
            (ROOT / "managed").touch()
            warnings.simplefilter("error", getpass.GetPassWarning)
            name = username(input("Owner username: "), owner=True)
            pw = getpass.getpass("New password: ")
            confirm = getpass.getpass("Confirm: ")
            if command == "bootstrap":
                register(
                    store,
                    {"username": name, "display_name": name, "password": pw, "confirmation": confirm},
                    True,
                )
            else:
                verifier = password(pw, confirm, owner=True)
                with store.tx() as db:
                    user = db.execute(
                        """UPDATE accounts SET password_hash=%s
                        WHERE username=%s AND role='owner' RETURNING id""",
                        (verifier, name),
                    ).fetchone()
                    check(user, 400, "owner_not_found")
                    invalidate(db, user["id"])
                    audit(db, user["id"], "local_owner_recovery")
    finally:
        store.close()


FAILURE = "Operation failed. Check database, schema, instance lock and account policy."
OWNER_ERRORS = {
    "password_length": "Owner password must contain 13 to 128 characters.",
    "password_mismatch": "Passwords do not match. Enter the same password twice.",
    "weak_password": "Use at least six distinct characters, no surrounding whitespace and no common password.",
    "invalid_username": "Choose a non-reserved username of 2 to 32 characters starting with an ASCII letter. "
    "Use letters, digits, periods, underscores or hyphens.",
    "owner_not_found": "Owner username not found. Check the existing owner username.",
}


def _main(run, version):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", choices=["migrate", "check", "bootstrap", "recover-owner", "cleanup"]
    )
    args = parser.parse_args()
    try:
        run(args.command)
    except Fault as exc:
        if exc.code == "wrong_schema":
            raise SystemExit(
                f"Incompatible schema. Expected Ownio v{version}. Check migration history offline."
            ) from None
        if args.command in ("bootstrap", "recover-owner"):
            raise SystemExit(OWNER_ERRORS.get(exc.code, FAILURE)) from None
        raise SystemExit(FAILURE) from None
    except Exception:
        raise SystemExit(FAILURE) from None
    print("Operation complete.")


def legacy_main():
    """V2-only regression entry; never selected by the executable."""
    _main(manage,2)


def main():
    from .identity import SCHEMA_VERSION
    from .identity_cli import execute
    def run(command):
        with lock(ROOT,"instance"):
            execute(command)
            (ROOT / "managed").touch(exist_ok=True)
    _main(run,SCHEMA_VERSION)


if __name__ == "__main__":
    main()
