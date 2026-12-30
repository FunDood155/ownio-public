"""Public-only build smoke with exact template rewrites/CSP on loopback.

Build with VITE_OWNIO_CONSOLE_ORIGIN=https://desktop.fixture.ts.net first;
set OWNIO_CHROMIUM to an available Chromium executable. No network links
are followed or external services contacted.
"""
import functools
import json
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "frontend" / "dist-public"
CONFIG = json.loads((ROOT / "deploy" / "vercel-public.json.example").read_text())
REWRITES = {r["source"]: r["destination"] for r in CONFIG["rewrites"]}
HEADERS = CONFIG["headers"][0]["headers"]
CONSOLE = "https://desktop.fixture.ts.net"


class Public(SimpleHTTPRequestHandler):
    def do_GET(self):
        self.path = REWRITES.get(self.path, self.path)
        super().do_GET()

    def end_headers(self):
        for header in HEADERS:
            self.send_header(header["key"], header["value"])
        super().end_headers()

    def log_message(self, *_):
        pass


assert DIST.joinpath("public-site.html").is_file()
assert not DIST.joinpath("index.html").exists()
with ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Public, directory=DIST)) as server:
    origin = f"http://127.0.0.1:{server.server_port}"
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["OWNIO_CHROMIUM"],
                                         args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                ctx = browser.new_context()
                unexpected = []
                def route_request(route):
                    url = route.request.url
                    if not (url.startswith(origin + "/") and
                            not url.startswith(origin + "/account/") and
                            not url.startswith(origin + "/v1/")):
                        unexpected.append("unexpected request")
                        route.abort()
                    else:
                        route.continue_()
                ctx.route("**/*", route_request)
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda _: errors.append("page error"))
                page.goto(origin + "/")
                assert page.get_by_role("heading", name="Connect to Ownio").is_visible()
                assert page.get_by_role("link", name="Sign in").get_attribute("href") == CONSOLE + "/login"
                assert page.get_by_role("link", name="Request access").get_attribute("href") == CONSOLE + "/register"
                assert page.get_by_role("link", name="Open developer console").get_attribute("href") == CONSOLE + "/console/"
                assert page.locator("form").count() == 0
                for path, title in (("/about", "About Ownio"), ("/privacy", "Privacy"), ("/terms", "Terms of use")):
                    page.goto(origin + path)
                    assert page.get_by_role("heading", name=title, exact=True).is_visible()
                    assert page.locator("form").count() == 0
                assert not unexpected and not errors
                assert not ctx.cookies()
                for path in ("/login", "/console", "/admin", "/account/browser/me", "/v1/models"):
                    assert ctx.request.get(origin + path).status == 404
                print("PASS public static routes, exact private HTTPS links, no forms/cookies/API requests or operational routes")
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join()
