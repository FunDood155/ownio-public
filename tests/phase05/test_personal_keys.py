"""Synthetic browser identities and loopback TLS fleet only."""

from uuid import uuid4

import pytest

from tests.phase04.test_fleet import headers
from tests.phase05.test_console import console, creds
from tests.phase05.test_managed import call, race
from tests.phase05.test_managed import store as store  # noqa: PLC0414


@pytest.mark.asyncio
async def test_personal_lifecycle(store, tmp_path, monkeypatch):
    async with console(store, tmp_path, monkeypatch) as (fleet, owner, user, browser):
        uid = call(store, user, "me")["id"]
        call(store, owner, "quota", id=uid, keys=1)
        assert (await browser("login", creds())).is_success
        assert (await browser("key-create", {"label": "test"}, headers={})).status_code == 403
        results = race(lambda i: call(store, user, "key-create", label="same", days=1), 2)
        assert results.count("key_limit") == 1
        key = next(x for x in results if isinstance(x, dict))
        kid = str(key["id"])

        async def auth():
            return (await fleet.client.get("/v1/models", headers=headers(key))).status_code

        assert await auth() == 200
        assert (await browser("key-create", {"label": "same"})).status_code == 409
        assert (await browser("key-rename", {"id": str(uuid4()), "label": "x"})).status_code == 404
        with store.tx() as db:
            db.execute("UPDATE credentials SET expires=now() WHERE id=%s", (kid,))
        assert await auth() == 401
        assert (await browser("usage")).json()["remaining"]["keys"] == 1
        new = (await browser("key-create", {"label": "same"})).json()
        assert (await browser("key-rename", {"id": new["id"], "label": "new"})).is_success
        listing = (await browser("keys")).json()
        assert len(listing) == 2 and all("secret" not in row for row in listing)
        assert listing[0]["expires"] is None and listing[1]["label"] == "same"
        assert (await browser("key-revoke", {"id": new["id"]})).is_success
        assert (await browser("key-revoke", {"id": new["id"]})).status_code == 403
        assert (await browser("logout")).is_success
        assert (await browser("login", creds("ab"))).is_success
        assert (await browser("keys")).json() == []
        assert (await browser("key-rename", {"id": kid, "label": "foreign"})).status_code == 404
        assert (await browser("key-revoke", {"id": kid})).status_code == 403
        assert call(store, user, "keys")[1]["id"] == key["id"]
