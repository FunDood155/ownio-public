"""Single launcher: loopback REST and dedicated authenticated WSS."""
import argparse
import os
import signal
import threading
from contextlib import contextmanager

import uvicorn

from gateway.main import create_app
from gateway.state import ensure_root, lock
from .config import ROOT, listener, listener_config, server_tls
from .cloud import CloudConfig
from .public_access import PUBLIC_ENV
from .hub import Hub
from .limits import load_limits


class CentralServer(uvicorn.Server):
    """Handle expected signals once, without Uvicorn's post-cleanup re-raise.

    Uvicorn 0.58 restores original handlers and raises the captured signal
    after serving. That can interrupt asyncio.run itself on Windows. We own
    the foreground process lifecycle and retain bounded Uvicorn shutdown.
    """
    def __init__(self, config, hub):
        super().__init__(config)
        self.hub = hub
        self.stopping = False

    @contextmanager
    def capture_signals(self):
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        signals = [signal.SIGINT, signal.SIGTERM]
        if hasattr(signal, "SIGBREAK"):
            signals.append(signal.SIGBREAK)
        previous = {sig: signal.signal(sig, self.handle_exit) for sig in signals}
        try:
            yield
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    def handle_exit(self, sig, frame):
        # Multiple interrupts request the same bounded graceful stop, never
        # skip lifespan cleanup and never re-raise the captured signal.
        self.should_exit = True
        self.hub.closing = True

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            print("Central started. REST 127.0.0.1:8000; " + ("account-only; fleet fenced." if self.hub.account_only else "authenticated WSS ready."), flush=True)

    async def shutdown(self, sockets=None):
        if not self.stopping:
            self.stopping = True
            print("Central stopping...", flush=True)
        self.hub.closing = True
        self.hub.changed()
        await super().shutdown(sockets=sockets)
        if getattr(self.lifespan, "shutdown_failed", False) or getattr(self.lifespan, "error_occured", False):
            raise RuntimeError("Central lifespan cleanup failed; verify recovery state")


def main():
    parser=argparse.ArgumentParser(description="Ownio Central Platform (loopback REST and LAN WSS)")
    parser.add_argument("--recover-stopped-policy",action="store_true",
                        help="Offline only. Confirm all Connectors and inference have physically stopped")
    parser.add_argument("--cloud", action="store_true", help="Explicit HTTPS proxy and remote Connector mode")
    args=parser.parse_args()
    if args.recover_stopped_policy and 'OWNIO_REGISTRY_DATABASE_URL' not in os.environ:
        parser.error("V3 policy configuration required")
    try:
        try:
            cloud = CloudConfig.configured() if args.cloud else None
            if cloud:
                cloud.verify_database_config()
        except ValueError:
            raise SystemExit("Cloud configuration refused. Check canonical HTTPS origin, private proxy secret and verified TLS database configuration.") from None
        if not args.cloud and any(k in os.environ for k in ("OWNIO_PUBLIC_ORIGIN", "OWNIO_PROXY_SECRET", *PUBLIC_ENV)):
            raise ValueError("Explicit cloud mode required")
        if cloud and "advertise" not in listener_config(ROOT):
            raise ValueError("Cloud requires remote listener configuration")
        limits = load_limits(ROOT)
        marker = ROOT / "managed"
        if os.path.lexists(marker) or any(n in os.environ for n in ("OWNIO_DATABASE_URL","OWNIO_AUTH_DATABASE_URL","OWNIO_WORKER_DATABASE_URL","OWNIO_BOOTSTRAP_DATABASE_URL","OWNIO_REGISTRY_DATABASE_URL","OWNIO_CLEANUP_DATABASE_URL")):
            try:
                from .managed.registry import PolicyStore
                from .managed.fleet import PolicyHub
                store=PolicyStore.from_config()
                if args.recover_stopped_policy:
                    with lock(ROOT,"instance"):
                        count=store.recover_stopped()
                    print(f"Reconciled {count} requests. Recovery markers retained.")
                    return
                if ("advertise" in listener_config(ROOT)) != bool(cloud):
                    raise ValueError("Explicit cloud mode and remote listener must match")
                host,port=listener(ROOT)
                hub=PolicyHub(ROOT,host,port,server_tls(ROOT),store,max_servers=limits.servers,
                              models_per_server=limits.models_per_server)
                ensure_root(ROOT)
                if not os.path.lexists(marker):
                    marker.touch(mode=0o600,exist_ok=False)
            except Exception:
                raise SystemExit("V3 managed database configuration required.") from None
        else:
            if cloud or "advertise" in listener_config(ROOT):
                raise ValueError("Remote mode requires V3 managed Central")
            host, port = listener(ROOT)
            hub = Hub(ROOT, host, port, server_tls(ROOT), max_servers=limits.servers,
                      models_per_server=limits.models_per_server)
        print("Starting Central...", flush=True)
        server = CentralServer(uvicorn.Config(create_app(ROOT, remote=hub, cloud=cloud, capacity=limits.waiting),
                    host="127.0.0.1", port=8000, workers=1, access_log=False,
                    proxy_headers=False, timeout_graceful_shutdown=8, log_level="critical"), hub)
        try:
            server.run()
        except SystemExit as error:
            if error.code:
                raise SystemExit("Central listener or lifespan startup failed; review private configuration.") from None
            raise
        if not server.started or not server.stopping:
            raise ValueError("Listener startup or cleanup failed")
        print("Central stopped.", flush=True)
    except KeyboardInterrupt:
        # An interrupt outside the installed foreground handlers is not proof
        # of graceful application cleanup.
        raise SystemExit("Central interrupted outside normal shutdown; verify listeners and recovery.") from None
    except (OSError, ValueError):
        raise SystemExit("Central startup failed. Check private TLS configuration and listener.") from None


if __name__ == "__main__":
    main()
