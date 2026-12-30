"""Optional managed-only build. Never mount the repository or a root fallback."""

import re
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
PAGES = (
    "/",
    "/models",
    "/console/models",
    "/console/playground",
    "/console/keys",
    "/console/docs",
    "/console/analytics",
    "/console/history",
    "/about",
    "/privacy",
    "/terms",
    "/register",
    "/login",
    "/pending",
    "/console/",
    "/console/settings",
    "/console/contributor",
    "/console/servers",
    "/console/model-management",
    "/console/performance",
    "/console/server-settings",
    "/console/notifications",
    "/recovery",
    "/admin",
    "/admin/",
    "/admin/users",
    "/admin/contributors",
    "/admin/infrastructure",
    "/admin/quotas",
    "/admin/analytics",
    "/admin/requests",
    "/admin/audit",
    "/admin/administrators",
    "/admin/enrollments",
    "/admin/catalog",
    "/admin/private",
    "/admin/platform",
)
ASSET = re.compile(r"[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8,}\.(?:js|css|woff2|svg)")
HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def install_site(app, dist=DIST):
    if not (dist / "index.html").is_file() or (dist / "index.html").is_symlink():
        return

    def page():
        return FileResponse(
            dist / "index.html",
            headers={
                **HEADERS,
                "Cache-Control": "no-cache",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'",
            },
        )

    for path in PAGES:
        app.add_api_route(path, page, methods=["GET", "HEAD"], include_in_schema=False)

    @app.api_route(
        "/ui-assets/{filename}", methods=["GET", "HEAD"], include_in_schema=False
    )
    def asset(filename: str):
        immutable = ASSET.fullmatch(filename)
        if not immutable and filename not in {"theme.js", "favicon.svg"}:
            raise HTTPException(404)
        path = dist / "ui-assets" / filename
        if (
            path.is_symlink()
            or not path.is_file()
            or path.resolve().parent != dist.resolve() / "ui-assets"
        ):
            raise HTTPException(404)
        cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
        return FileResponse(path, headers={**HEADERS, "Cache-Control": cache})
