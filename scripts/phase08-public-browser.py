"""Isolated real browser + Node BFF + HTTPS proxy against exact V7 policy fixture."""
import asyncio
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

import uvicorn
from central.cloud import CloudConfig
from central.public_access import PublicConfig
from gateway.main import create_app


def exercise(app, hub, password):
    root = Path(__file__).resolve().parents[1]
    assert (root / "frontend/dist-cloud/index.html").is_file()
    private = "https://fixture.tailnet.ts.net"
    config = CloudConfig(private, secrets.token_hex(32),
        PublicConfig("https://ownio-test.vercel.app", private+":8443",
                     secrets.token_hex(32), secrets.token_hex(32)))
    cloud = create_app(app.state.root, remote=hub, cloud=config)
    # Reuse the already verified disposable leader, never start a second one.
    for name in ("root", "metrics", "runtime", "scheduler"):
        setattr(cloud.state, name, getattr(app.state, name))
    with tempfile.TemporaryDirectory() as temp, socket.socket() as sock:
        cert, key = str(Path(temp)/"cert.pem"), str(Path(temp)/"key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=fixture.tailnet.ts.net", "-addext",
            "subjectAltName=DNS:fixture.tailnet.ts.net,DNS:ownio-test.vercel.app,IP:127.0.0.1",
            "-keyout", key, "-out", cert], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sock.bind(("127.0.0.1", 18000)); sock.listen()
        server = uvicorn.Server(uvicorn.Config(cloud, host="127.0.0.1", port=18000, lifespan="off",
            proxy_headers=False, access_log=False, log_level="critical"))
        serving = asyncio.run_coroutine_threadsafe(server.serve(sockets=[sock]), hub.loop)
        try:
            for _ in range(100):
                if server.started: break
                time.sleep(.05)
            assert server.started
            env = {**os.environ, "OWNIO_WEB_ORIGIN": config.public.web_origin,
                "OWNIO_INGRESS_ORIGIN": config.public.ingress_origin,
                "OWNIO_BFF_SECRET": config.public.bff_secret,
                "FIXTURE_PROXY": config.public.proxy_secret, "FIXTURE_PRIVATE_PROXY": config.proxy_secret,
                "FIXTURE_CERT": cert, "FIXTURE_KEY": key, "NODE_EXTRA_CA_CERTS": cert}
            subprocess.run(["node", "tests/phase08-cloud-browser.mjs"], cwd=root/"frontend",
                input=password.encode(), env=env, check=True, timeout=100)
        finally:
            server.should_exit = True
            serving.result(15)
