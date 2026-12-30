"""Portable private state and local credential administration."""

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .state import atomic, lock, private, read_private, sync_dir

STATE = Path.home() / ".ownio"
LABEL = r"^[a-zA-Z0-9 ._-]{1,48}$"


class Fault(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


class Key(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    label: str = Field(pattern=LABEL)
    owner: bool
    created: datetime
    revoked: datetime | None
    verifier: str = Field(pattern=r"^[a-f0-9]{64}$")
    # Missing field in a Phase 03 record means its original approved model map.
    models: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def approved_models(self):
        if self.models is not None:
            from .schemas import MODELS
            if len(set(self.models)) != len(self.models) or any(m not in MODELS for m in self.models):
                raise ValueError("Invalid approved models")
        return self


registry = TypeAdapter(list[Key])


def read_keys(root, kind="developer"):
    path = root / ("servers.json" if kind == "server" else "keys.json")
    keys = registry.validate_json(read_private(path, 65536), strict=True)
    if ((kind == "server" and (any(k.owner for k in keys) or
                              sum(k.revoked is None for k in keys) > 16))
            or (kind == "developer" and any(k.models is not None for k in keys))):
        raise ValueError
    if len(keys) > 64 or any(len({getattr(k, attr) for k in keys}) != len(keys)
                             for attr in ("id", "verifier")):
        raise ValueError
    return keys


def credential(header, kind="developer"):
    prefix = "ownio_srv_" if kind == "server" else "ownio_sk_"
    if not re.fullmatch(r"(?i:Bearer) " + prefix + r"[A-Za-z0-9_-]{43}", header):
        raise Fault(401, "invalid_key")
    return hashlib.sha256(header[7:].encode()).hexdigest()


def authorize(root, digest, kind="developer"):
    try:
        with lock(root, "keys.lock", exclusive=False):
            for key in read_keys(root, kind):
                if hmac.compare_digest(key.verifier, digest) and key.revoked is None:
                    return key
    except (OSError, ValueError):
        raise Fault(503, "registry_unavailable") from None
    raise Fault(401, "invalid_key")


def manage(root, action, value="", owner=False, kind="developer", *, server_limit=1, models=None):
    if not 1 <= server_limit <= 16 or (kind != "server" and models is not None):
        raise ValueError("Invalid server policy")
    with lock(root, "keys.lock", wait=True):
        path = root / ("servers.json" if kind == "server" else "keys.json")
        keys = [] if action == "create" and not os.path.lexists(path) else read_keys(root, kind)
        if action == "list":
            return [dict(k.model_dump(mode="json", exclude={"verifier"}),
                         status="revoked" if k.revoked else "active") for k in keys]
        now = datetime.now(timezone.utc)
        if action == "create":
            if len(keys) >= 64 or not value.strip():
                raise ValueError
            if kind == "server" and (owner or sum(k.revoked is None for k in keys) >= server_limit):
                raise ValueError
            secret = ("ownio_srv_" if kind == "server" else "ownio_sk_") + secrets.token_urlsafe(32)
            key = Key(id=uuid4().hex, label=value, owner=owner, created=now,
                      revoked=None, verifier=credential("Bearer " + secret, kind), models=models)
            keys.append(key)
            result = {"id": key.id, "secret": secret}
        elif action == "models" and kind == "server":
            key = next((k for k in keys if k.id == value and k.revoked is None), None)
            if key is None:
                raise ValueError
            updated = Key.model_validate({**key.model_dump(), "models": models})
            keys[keys.index(key)] = updated
            result = {"id": key.id, "models": models}
        elif action == "revoke":
            key = next((k for k in keys if k.id == value), None)
            if key is None:
                raise ValueError
            key.revoked = key.revoked or now
            result = {"revoked": key.id}
        else:
            raise ValueError
        atomic(path, registry.dump_json(keys, exclude_defaults=True))
        return result


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create")
    create.add_argument("value", metavar="LABEL")
    create.add_argument("--owner", action="store_true")
    commands.add_parser("list")
    commands.add_parser("revoke").add_argument("value", metavar="KEY_ID")
    commands.add_parser("recover").add_argument("--verified-idle", action="store_true", required=True)
    args = parser.parse_args()
    try:
        if args.action == "recover":
            with lock(STATE, "instance"):
                (STATE / "inflight").unlink()
                sync_dir(STATE)
                print("Operator recovery acknowledged.")
        else:
            print(json.dumps(manage(STATE, args.action, getattr(args, "value", ""),
                                    getattr(args, "owner", False)), indent=2))
    except (OSError, ValueError):
        raise SystemExit("Operation failed. Check private state, locks, label, ID and registry capacity.") from None


if __name__ == "__main__":
    main()
