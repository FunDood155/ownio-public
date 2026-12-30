"""Local administration; never expose these operations on the network."""
import argparse
import json

from gateway.keys import manage, read_keys
from gateway.schemas import MODELS
from gateway.state import lock
from .config import ROOT, provision
from .limits import Limits, load_limits, save_limits
from .recovery import recover


def main():
    parser = argparse.ArgumentParser(description="Ownio Central local administration")
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("setup", help="Create app-local CA and LAN listener")
    setup.add_argument("--bind", required=True)
    setup.add_argument("--port", type=int, default=8001)
    setup.add_argument("--advertise", help="Advertised endpoint DNS/IPv4; bind remains private")
    setup.add_argument("--tailnet", action="store_true", help="Bind only an assigned Tailscale device IPv4")
    limits = sub.add_parser("limits", help="Inspect or set private fleet limits while stopped")
    limits.add_argument("--servers", type=int)
    limits.add_argument("--waiting", type=int)
    limits.add_argument("--models-per-server", type=int)
    for group in ("key", "server"):
        actions = sub.add_parser(group).add_subparsers(dest="action", required=True)
        create = actions.add_parser("create")
        create.add_argument("value", metavar="LABEL")
        if group == "key":
            create.add_argument("--owner", action="store_true")
        else:
            create.add_argument("--models", nargs="*", choices=list(MODELS))
            policy = actions.add_parser("models", help="Set approved models for an identity")
            policy.add_argument("value", metavar="ID")
            policy.add_argument("--models", nargs="*", choices=list(MODELS), required=True)
        actions.add_parser("list")
        actions.add_parser("revoke").add_argument("value", metavar="ID")
    recovery = sub.add_parser("recover")
    recovery.add_argument("--verified-idle", required=True, action="store_true")
    recovery.add_argument("--server", metavar="SERVER_ID")
    args = parser.parse_args()
    try:
        if args.command in ("setup", "recover", "limits"):
            with lock(ROOT, "instance"):
                if args.command == "setup":
                    print("CA SHA-256:", provision(ROOT, args.bind, args.port, advertise=args.advertise, tailnet=args.tailnet))
                    print("Copy only the public CA file:", ROOT / "ca.pem")
                elif args.command == "recover":
                    recover(ROOT, args.server)
                    print("Operator recovery acknowledged.")
                else:
                    old = load_limits(ROOT)
                    changes = {field: getattr(args, field) for field in
                               ("servers", "waiting", "models_per_server")
                               if getattr(args, field) is not None}
                    new = Limits.model_validate({**old.model_dump(), **changes})
                    if changes:
                        with lock(ROOT, "keys.lock", wait=True):
                            try:
                                keys = read_keys(ROOT, "server")
                            except FileNotFoundError:
                                keys = []
                            if sum(k.revoked is None for k in keys) > new.servers:
                                raise ValueError("Revoke surplus identities first")
                            save_limits(ROOT, new)
                    print(new.model_dump_json(indent=2))
        else:
            kind = "server" if args.command == "server" else "developer"
            policy = load_limits(ROOT) if kind == "server" else Limits()
            models = getattr(args, "models", None)
            if models is not None and len(models) > policy.models_per_server:
                raise ValueError("Model approval limit")
            print(json.dumps(manage(ROOT, args.action, getattr(args, "value", ""),
                getattr(args, "owner", False), kind, server_limit=policy.servers, models=models),
                indent=2))
    except (OSError, ValueError):
        raise SystemExit("Operation failed. Check private state, configuration, locks and registry.") from None


if __name__ == "__main__":
    main()
