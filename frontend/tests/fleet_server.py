"""Real managed Central and TLS Connector, deterministic in-memory Ollama transport."""

import asyncio
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import uvicorn

from central.hub import Hub
from central.managed.control import Control
from central.managed.db import Store
from central.managed.service import action, login
from tests.phase04 import test_fleet
from tests.phase04.test_fleet import MODEL, OTHER, Fleet


async def serve(tmp: Path, url: str, pw: str):
    f = Fleet(tmp, [[MODEL, OTHER]])
    store = Store(url)
    store.pool.open()
    try:
        token = login(store, {"username": "xy", "password": pw})["session"]
        uid = action(store, token, "me", {}, f.root)["id"]
        action(
            store,
            token,
            "adopt",
            {"id": UUID(f.identity(0)), "account": uid, "models": [MODEL, OTHER]},
            f.root,
        )
    finally:
        store.close()

    def managed(*args, **kwargs):
        hub = Hub(*args, **kwargs)
        hub.control = Control(Store(url))
        return hub

    fake = f.fakes[0]

    async def delayed(request):
        if request.url.path == "/api/chat":
            await asyncio.sleep(1.5)
        return await fake(request)

    f.fakes[0] = delayed
    with patch.object(test_fleet, "Hub", managed):
        async with f.open():
            config = uvicorn.Config(
                f.app,
                host="127.0.0.1",
                port=8000,
                lifespan="off",
                proxy_headers=False,
                access_log=False,
            )
            await uvicorn.Server(config).serve()
