"""Windows or Ubuntu foreground Connector: one private runtime lease, automatic reconnect."""

import argparse
import asyncio
import os
import signal

from central.config import CONNECTOR_ROOT, endpoint
from gateway.keys import STATE, Fault
from gateway.main import local_runtime
from gateway.state import lock
from .agent import reconnect
from .config import (enroll, hidden_token, load, approved_models, set_models,
                     retarget, verified_trust)
from gateway.schemas import MODELS
from .management import Denied


async def run(url, tls, token, models=None):
    async with local_runtime(STATE, None, approved=models) as runtime:
        await reconnect(url, tls, token, runtime)


async def foreground(coro, *, graceful=None):
    task = asyncio.create_task(coro)
    loop = asyncio.get_running_loop()
    stopping = False

    def stop(*_):
        nonlocal stopping
        if not stopping:
            stopping = True

            def request_shutdown():
                if graceful is not None:
                    try:
                        graceful()
                        return
                    except Exception:
                        pass
                task.cancel()

            loop.call_soon_threadsafe(request_shutdown)

    signals = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        signals.append(signal.SIGBREAK)
    previous = {sig: signal.signal(sig, stop) for sig in signals}
    try:
        await task
    except asyncio.CancelledError:
        if not stopping:
            raise
        print("Connector stopping...", flush=True)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description="Ownio Windows/Ubuntu Connector")
    sub = parser.add_subparsers(dest="action")
    setup = sub.add_parser(
        "enroll", help="Provision private trust and server credential"
    )
    setup.add_argument("--endpoint", required=True)
    setup.add_argument("--ca", required=True)
    setup.add_argument("--fingerprint", required=True)
    setup.add_argument("--replace", action="store_true")
    setup_mode = setup.add_mutually_exclusive_group()
    setup_mode.add_argument("--remote", action="store_true")
    setup_mode.add_argument("--tailnet", action="store_true")
    target = sub.add_parser("retarget", help="Explicitly change trust/endpoint while stopped; retain identity")
    target.add_argument("--endpoint", required=True)
    target.add_argument("--ca", required=True)
    target.add_argument("--fingerprint", required=True)
    target_mode = target.add_mutually_exclusive_group()
    target_mode.add_argument("--remote", action="store_true")
    target_mode.add_argument("--tailnet", action="store_true")
    setup.add_argument("--models", nargs="*", choices=list(MODELS), default=[])
    models = sub.add_parser(
        "models", help="Restrict local approved model IDs while stopped"
    )
    models.add_argument("ids", nargs="*", choices=list(MODELS))
    register = sub.add_parser("register-machine")
    register.add_argument("--endpoint", required=True)
    register_mode = register.add_mutually_exclusive_group()
    register_mode.add_argument("--remote", action="store_true")
    register_mode.add_argument("--tailnet", action="store_true")
    register.add_argument("--ca", required=True)
    register.add_argument("--fingerprint", required=True)
    register.add_argument("--models", nargs="*", default=[])
    sub.add_parser("prove-legacy")
    sub.add_parser("serve-policy").add_argument(
        "--allow-tag", action="append", default=[], metavar="ALIAS=TAG"
    )
    from .service_runtime import add_commands, dispatch

    local_commands = add_commands(sub)
    args = parser.parse_args()
    if os.name not in ("posix", "nt"):
        raise SystemExit("Unsupported runtime platform.")
    try:
        if args.action in local_commands:
            dispatch(args, CONNECTOR_ROOT, STATE, foreground)
            return
        if args.action == "register-machine":
            from central.config import client_tls
            from .policy import register

            pem = verified_trust(args.endpoint, args.ca, args.fingerprint, remote=args.remote, tailnet=args.tailnet)
            with lock(CONNECTOR_ROOT, "instance"):
                sid, en = asyncio.run(
                    register(
                        CONNECTOR_ROOT,
                        args.endpoint,
                        client_tls(pem),
                        hidden_token(),
                        args.models,
                    )
                )
                print("Registered pending approval", sid, en)
            return
        if args.action == "retarget":
            retarget(CONNECTOR_ROOT, args.endpoint, args.ca, args.fingerprint, remote=args.remote, tailnet=args.tailnet)
            print("Connector endpoint and trust updated; existing enrollment retained.")
            return
        if args.action == "enroll":
            enroll(
                CONNECTOR_ROOT,
                args.endpoint,
                args.ca,
                args.fingerprint,
                hidden_token(),
                args.replace,
                args.models,
                remote=args.remote, tailnet=args.tailnet,
            )
            print("Connector enrolled.")
            return
        if args.action == "models":
            set_models(CONNECTOR_ROOT, args.ids)
            print("Local model policy saved.")
            return
        with lock(CONNECTOR_ROOT, "instance"), lock(STATE, "instance"):
            url, tls, token = load(CONNECTOR_ROOT)
            if args.action == "prove-legacy":
                from .policy import prove_legacy

                asyncio.run(
                    prove_legacy(CONNECTOR_ROOT, url, tls, token, hidden_token())
                )
                print("Hardware reconciled. Fresh inventory required.")
                return
            models = approved_models(CONNECTOR_ROOT)
            print("Starting Connector...", flush=True)
            if args.action == "serve-policy":
                # Configured local-management mode shares the same leases and
                # durable safety flags even when run in a foreground terminal.
                if os.path.lexists(CONNECTOR_ROOT / "local-management.json"):
                    from .service_runtime import managed_session

                    asyncio.run(
                        foreground(
                            managed_session(CONNECTOR_ROOT, STATE, extra=args.allow_tag)
                        )
                    )
                    return
                from .policy import session

                async def managed():
                    import ssl
                    import socket
                    import errno
                    from time import monotonic
                    from websockets.exceptions import ConnectionClosed, InvalidStatus
                    attempt = 0
                    while True:
                        started = monotonic()
                        try:
                            async with local_runtime(STATE, None, approved=models) as runtime:
                                await session(
                                    CONNECTOR_ROOT, url, tls, token, runtime, args.allow_tag
                                )
                        except (ssl.SSLCertVerificationError, InvalidStatus, BlockingIOError):
                            raise
                        except (ConnectionClosed, TimeoutError, ConnectionError, socket.gaierror):
                            pass
                        except OSError as error:
                            if error.errno not in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT):
                                raise
                        if monotonic() - started >= 25:
                            attempt = 0
                        print("Connector link interrupted; reconnecting.", flush=True)
                        await asyncio.sleep(min(30, 2 ** attempt))
                        attempt = min(attempt + 1, 5)

                asyncio.run(foreground(managed()))
            else:
                try:
                    endpoint(url)  # Legacy CLI supports only LAN mode.
                except ValueError:
                    raise SystemExit("Remote enrollment requires serve-policy, not legacy Connector mode.") from None
                if os.path.lexists(CONNECTOR_ROOT / "local-management.json"):
                    raise ValueError("Use serve-policy for configured local management")
                asyncio.run(foreground(run(url, tls, token, models)))
            print("Connector stopped.", flush=True)
    except Denied as error:
        raise SystemExit("Connector operation refused: " + error.code) from None
    except (OSError, TimeoutError) as error:
        import ssl
        if isinstance(error, ssl.SSLCertVerificationError):
            message = "Connector TLS verification failed. Check verified CA, hostname and certificate dates."
        elif isinstance(error, BlockingIOError):
            message = "Connector instance or runtime is already owned. Stop the existing service first."
        else:
            message = "Connector could not open private state or reach Central. Check state permissions, endpoint and network."
        raise SystemExit(message) from None
    except KeyboardInterrupt:
        print("Connector stopped.")
    except Exception as error:
        from websockets.exceptions import InvalidStatus, WebSocketException
        if isinstance(error, InvalidStatus):
            message = "Central rejected Connector handshake. Check approval, credential, protocol and Central readiness."
        elif isinstance(error, WebSocketException):
            message = "Connector link failed. Check Central availability and supported WSS protocol."
        else:
            message = "Connector startup or enrollment failed. Check trust, private state and runtime lease."
        raise SystemExit(message) from None


if __name__ == "__main__":
    main()
