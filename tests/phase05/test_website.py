from types import SimpleNamespace

import httpx
import pytest

from central.managed.website import PAGES, install_site
from gateway.main import create_app


@pytest.mark.asyncio
async def test_site(tmp_path):
    async def snapshot(state):
        return {"ready": False}, None

    app = create_app(remote=SimpleNamespace(control=None, snapshot=snapshot))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as c:
        install_site(app, tmp_path)
        assert (await c.get("/")).status_code == 404
        assert (await c.get("/docs")).is_success
        assert (await c.get("/health")).json() == {"alive": True, "ready": False}
        (tmp_path / "index.html").write_text("<title>Test UI</title>")
        folder = tmp_path / "ui-assets"
        folder.mkdir()
        for name in [
            "app-12345678.js",
            "secret.env",
            "app-12345678.js.map",
            ".hidden.js",
            "theme.js",
        ]:
            (folder / name).write_text("sample")
        install_site(app, tmp_path)
        assert (await c.get("/health")).json() == {"alive": True, "ready": False}
        assert (await c.head("/login")).status_code == 200
        assert (await c.get("/ui-assets/theme.js")).headers[
            "cache-control"
        ] == "no-cache"
        assert {"/models", "/console/models", "/console/playground"} <= set(PAGES)
        assert {"/console/keys", "/console/docs"} <= set(PAGES)
        assert {"/console/analytics", "/console/history"} <= set(PAGES)
        for path in PAGES:
            assert (await c.head(path)).status_code == 200
            r = await c.get(path)
            assert r.status_code == 200 and "text/html" in r.headers["content-type"]
            assert r.headers["cache-control"] == "no-cache"
        for path in ["/console", "/login/", "/console/settings/"]:
            redirect = await c.get(path)
            assert redirect.status_code == 307
            target = "/console/" if path == "/console" else path.rstrip("/")
            assert redirect.headers["location"] == "http://127.0.0.1" + target
        for path in [
            "/console/missing",
            "/ui-assets/missing.js",
            "/ui-assets/secret.env",
            "/ui-assets/.hidden.js",
            "/ui-assets/app-12345678.js.map",
            "/ui-assets/%2e%2e%2findex.html",
            "/index.html",
            "/.env",
            "/account/not-found",
            "/public/unknown",
            "/v1/unknown",
            "/unknown",
        ]:
            r = await c.get(path)
            assert r.status_code == 404 and "Test UI" not in r.text
        js = await c.get("/ui-assets/app-12345678.js")
        assert (
            "javascript" in js.headers["content-type"]
            and "immutable" in js.headers["cache-control"]
        )
        assert (await c.post("/login")).status_code == 405
        assert (await c.get("/assets/swagger-ui.css")).is_success
        assert "/console/" not in (await c.get("/openapi.json")).json()["paths"]
        assert (await c.get("/v1/missing")).json()["error"][
            "code"
        ] == "unsupported_route"


def test_only_managed():
    for remote in [None, SimpleNamespace(control=None)]:
        assert "/console/" not in [r.path for r in create_app(remote=remote).routes]
