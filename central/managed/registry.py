"""Trusted Central registry. Only verifiers cross the private disk boundary."""

import json
import os
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID
from psycopg.conninfo import conninfo_to_dict
from gateway.keys import Key, read_keys, registry
from gateway.state import atomic, lock, read_private, sync_dir
from .db import Store
from .identity import IdentityStore, role_check, call
from .service import check, digest


class PolicyStore(IdentityStore):
    def __init__(self, runtime_url, auth_url, worker_url, registry_url, cleanup_url):
        super().__init__(runtime_url, auth_url, worker_url)
        configs = list(map(conninfo_to_dict, (runtime_url, auth_url, worker_url, registry_url, cleanup_url)))
        reg, clean = configs[-2:]
        check(
            all(c.get("user") for c in configs)
            and len({c["user"] for c in configs}) == 5
            and all(c.get(k) == configs[0].get(k) for c in (reg, clean)
                    for k in ("host", "port", "dbname", "sslmode")),
            503,
            "invalid_database_authority",
        )
        self.registry = Store(registry_url, max_size=2)
        self.cleanup = Store(cleanup_url, max_size=1)

    def open(self):
        self.registry.pool.open()
        self.cleanup.pool.open()
        super().open()

    def close(self):
        self.lost.set()
        self.cleanup.close()
        self.registry.close()
        super().close()

    recovering = False

    def verify_operations(self, db):
        # The fleet coordinator has bounded durable scans. Never allow an
        # unverified inference request or ready lease through this exception.
        # Account-only Central and offline request recovery retain the
        # original stricter startup rule.
        if self.recovering:
            super().verify_operations(db)

    def verify_requests(self, db):
        if self.recovering:
            # Read-only candidate snapshot. Only a separate offline invocation
            # can reconcile after operator confirmation of physical cessation.
            return
        super().verify_requests(db)

    def recover_stopped(self):
        self.recovering = True
        try:
            self.open()
            with self.trusted() as db:
                db.execute("SELECT pg_advisory_xact_lock(60500432)")
                rows = call(db, "SELECT id,outcome FROM ownio.requests WHERE ended IS NULL", many=True)
                for row in rows:
                    check(row["outcome"] in ("queued", "running"))
                    kind = "released" if row["outcome"] == "queued" else "conservative"
                    call(
                        db,
                        """SELECT ownio.v3_settle(%s,'failed',NULL,NULL,%s,503,
                        'unknown_outcome',NULL,NULL,NULL)""",
                        (row["id"], kind),
                    )
                super().verify_requests(db)
            return len(rows)
        finally:
            self.recovering = False
            self.close()

    @classmethod
    def from_config(cls):
        from .db import configured
        return cls(*(configured(name) for name in (
            "OWNIO_DATABASE_URL", "OWNIO_AUTH_DATABASE_URL", "OWNIO_WORKER_DATABASE_URL",
            "OWNIO_REGISTRY_DATABASE_URL", "OWNIO_CLEANUP_DATABASE_URL")))

    @contextmanager
    def cleanup_tx(self):
        identity = self.identity
        with self.cleanup.tx() as db:
            self._guard(db, identity)
            role_check(db, "ownio_v3_cleanup")
            yield db
            self._guard(db, identity)

    def verify_candidate(self):
        super().verify_candidate()
        with self.cleanup.tx() as db:
            self.candidate_guard(db)
            role_check(db, "ownio_v3_cleanup", complete=True)
        with self.registry.tx() as db:
            self.candidate_guard(db)
            role_check(db, "ownio_v3_registry", complete=True)
        self.probe()

    @contextmanager
    def trusted(self, *, registry=False):
        identity = self.identity
        pool = self.registry if registry else self.recovery_worker
        with pool.tx() as db:
            self._guard(db, identity)
            role_check(db, "ownio_v3_registry" if registry else "ownio_v3_worker")
            yield db
            self._guard(db, identity)


def evidence(*values):
    return digest(json.dumps(values, default=str, separators=(",", ":"), sort_keys=True))


class Registry:
    def __init__(self, store, root, limit, fence):
        self.store, self.root, self.limit, self.fence = store, root, limit, fence
        self.path = root / "servers.json"

    def keys(self):
        return read_keys(self.root, "server") if os.path.lexists(self.path) else []

    def machine(self, sid):
        with self.store.trusted(registry=True) as db:
            return call(
                db,
                """SELECT id,account,binding,credential_generation,authorization_epoch,
                provisioning_state,approval_state,state,hardware_digest FROM ownio.servers WHERE id=%s""",
                (sid,),
            )

    def pending(self, sid):
        with self.store.trusted(registry=True) as db:
            return call(
                db,
                """SELECT id,operation,target_generation,authorization_epoch,expected_binding
                FROM ownio.server_registry_operations WHERE server_id=%s AND ended_at IS NULL""",
                (sid,),
            )

    def apply(self, sid, op, account, hardware=None, label=None, expected_row=None):
        # Single registry writer. No SQL transaction spans disk operations.
        with lock(self.root, "keys.lock", wait=True):
            row = self.machine(sid)
            check(row and row["account"] == account and (expected_row is None or row == expected_row))
            keys = self.keys()
            old = next((k for k in keys if k.id == sid.hex), None)
            bound = digest(old.verifier) if old and not old.revoked else None
            g, e = row["credential_generation"], row["authorization_epoch"]
            journal = self.root / ("registry-stage-" + sid.hex)
            job = self.pending(sid)
            check(hardware is None or not job)
            secret = None
            if job and (g, e) != (job["target_generation"], job["authorization_epoch"]):
                self.fence(sid)
                with self.store.trusted(registry=True) as db:
                    call(
                        db,
                        "SELECT ownio.v3_registry_retire(%s,%s)",
                        (job["id"], evidence(job["id"], sid, g, e, bound)),
                    )
                raise ValueError("Stale registry operation retired")
            if not job:
                check(op in ("provision", "rotate", "reconcile", "revoke", "deregister", "purge"))
                consistent = bound == row["binding"] and (old is None or old.revoked is None)
                if not consistent and op == "purge" and old is None and bound is None:
                    # A concurrent fence can invalidate a durable purge intent
                    # after disk removal but before result commit. Only a
                    # previously retired purge with exact observed-absence
                    # evidence at the current fence permits a new attestation.
                    # No destructive action is repeated and no missing file is
                    # accepted as proof without such a durable predecessor.
                    with self.store.trusted(registry=True) as db:
                        prior = call(db, """SELECT id,evidence_digest FROM ownio.server_registry_operations
                            WHERE server_id=%s AND account=%s AND operation='purge'
                            AND state='failed' AND expected_binding IS NULL
                            ORDER BY ended_at DESC,id DESC LIMIT 1""",(sid,account))
                    consistent = bool(prior and prior["evidence_digest"] == evidence(prior["id"],sid,g,e,None))
                check(consistent)
                if hardware is not None:
                    check(op == "reconcile" and bound and not row["hardware_digest"])
                    with self.store.trusted(registry=True) as db:
                        call(
                            db,
                            "SELECT ownio.v3_legacy_hardware(%s,%s,%s,%s,%s,%s)",
                            (sid, g, e, hardware, label, evidence(sid, g, e, hardware, bound)),
                        )
                if op in ("rotate", "provision"):
                    check(old or (len(keys) < 64 and sum(k.revoked is None for k in keys) < self.limit))
                    secret = "ownio_srv_" + secrets.token_urlsafe(32)
                    verifier = digest(secret)
                    atomic(journal, verifier.encode())
                    expected = digest(verifier)
                else:
                    expected = bound if op == "reconcile" else None
                with self.store.trusted(registry=True) as db:
                    call(db, "SELECT ownio.v3_registry_begin(%s,%s,%s,%s,%s)", (sid, g, e, op, expected))
                job = self.pending(sid)
            check(job and job["operation"] == op)
            self.fence(sid)
            expected = job["expected_binding"]
            if bound != expected:
                check(bound == row["binding"])
                if expected:
                    check(op in ("provision", "rotate"))
                    verifier = read_private(journal, 64).decode("ascii")
                    check(digest(verifier) == expected)
                    new = Key(
                        id=sid.hex,
                        label=old.label if old else "Ownio server",
                        owner=False,
                        created=datetime.now(UTC),
                        revoked=None,
                        verifier=verifier,
                        models=[],
                    )
                    keys = [k for k in keys if k.id != sid.hex] + [new]
                else:
                    keys = [k for k in keys if k.id != sid.hex]
                atomic(self.path, registry.dump_json(keys, exclude_defaults=True))
            observed = next((k for k in self.keys() if k.id == sid.hex), None)
            actual = digest(observed.verifier) if observed and not observed.revoked else None
            check(actual == expected and (expected or observed is None))
            args = (job["id"], job["target_generation"], job["authorization_epoch"], actual)
            with self.store.trusted(registry=True) as db:
                call(
                    db,
                    "SELECT ownio.v3_registry_result(%s,%s,%s,%s,%s,'complete')",
                    (*args, evidence(sid, account, op, *args)),
                )
            if os.path.lexists(journal):
                journal.unlink()
                sync_dir(self.root)
            return {"operation_id": job["id"], **({"secret": secret} if secret else {})}

    def orphan(self, sid, remove=False):
        with lock(self.root, "keys.lock", wait=True):
            check(not self.machine(sid))
            keys = self.keys()
            key = next((k for k in keys if k.id == sid.hex), None)
            check(key or remove)
            self.fence(sid)
            if key:
                with self.store.trusted(registry=True) as db:
                    call(
                        db,
                        "SELECT ownio.v3_registry_orphan(%s,%s,false)",
                        (sid, evidence(sid, key.verifier)),
                    )
            if remove:
                atomic(self.path, registry.dump_json([k for k in keys if k.id != sid.hex]))
                check(all(k.id != sid.hex for k in self.keys()))
                with self.store.trusted(registry=True) as db:
                    call(
                        db, "SELECT ownio.v3_registry_orphan(%s,%s,true)", (sid, evidence(sid, "absent"))
                    )
