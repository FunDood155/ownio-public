"""Disposable browser fixture. Never connect to configured Central or a project database."""

import os
import tempfile
from pathlib import Path

import psycopg
import uvicorn

from central.config import provision, server_tls
from central.hub import Hub
from central.managed.control import Control
from central.managed.db import Store, migrate
from central.managed.service import register
from gateway.main import create_app
from gateway.state import atomic, ensure_root

from .report_seed import seed_reports


def run():
    if any(
        os.getenv(k)
        for k in [
            "OWNIO_DATABASE_URL",
            "OWNIO_MIGRATION_URL",
            "PGSERVICE",
            "PGHOSTADDR",
        ]
    ):
        raise RuntimeError("Remove non-test connection settings first")
    url = os.environ["OWNIO_TEST_DATABASE"]
    cfg = psycopg.conninfo.conninfo_to_dict(url)
    if (
        cfg.get("host") != "127.0.0.1"
        or cfg.get("dbname") != "ownio_test"
        or set(cfg) - {"dbname", "user", "host", "password", "port"}
    ):
        raise RuntimeError("Disposable loopback database required")
    existing = os.getenv("OWNIO_EMPTY_V2") == "1"
    with psycopg.connect(url) as db:
        if db.execute(
            "SELECT current_database(),inet_server_addr()::text,to_regnamespace('ownio')"
        ).fetchone() != ("ownio_test", "127.0.0.1/32", "ownio" if existing else None):
            raise RuntimeError("Require a fresh isolated cluster")
        if existing and (
            db.execute("SELECT version FROM ownio.migrations ORDER BY version").fetchall()
            != [(1,), (2,)]
            or db.execute("SELECT 1 FROM ownio.accounts LIMIT 1").fetchone()
        ):
            raise RuntimeError("Empty disposable v2 fixture required")
    if not existing:
        migrate(url)
    store = Store(url)
    store.pool.open()
    try:
        pw = os.environ["OWNIO_FIXTURE_PASSWORD"]
        for name in ("firstdev", "seconddev", "reportdev", "xy"):
            register(
                store,
                {
                    "username": name,
                    "password": pw,
                    "confirmation": pw,
                    "display_name": name,
                },
                owner=name == "xy",
            )
        with store.tx() as db:
            db.execute(
                "UPDATE accounts SET status='active',created=now()-interval '10 days'"
            )
            db.execute("""INSERT INTO requests(id,account,source,model,ended,outcome,charged,provenance,prompt_tokens,completion_tokens)
            SELECT gen_random_uuid(),id,'playground','fixture-small',now(),'completed',75,'measured',50,25
            FROM accounts WHERE username='firstdev'""")
            seed_reports(db)
    finally:
        store.close()
    with tempfile.TemporaryDirectory() as tmp:
        if os.environ.get("OWNIO_FAKE_FLEET") == "1":
            import asyncio

            from .fleet_server import serve

            asyncio.run(serve(Path(tmp), url, pw))
            return
        root = Path(tmp) / "state"
        ensure_root(root)
        atomic(root / "servers.json", b"[]")
        provision(root, "127.0.0.1", 8001)
        hub = Hub(root, "127.0.0.1", 0, server_tls(root), max_servers=1)
        hub.control = Control(Store(url))
        uvicorn.run(
            create_app(root, remote=hub),
            host="127.0.0.1",
            port=8000,
            proxy_headers=False,
            access_log=False,
        )


if __name__ == "__main__":
    run()
