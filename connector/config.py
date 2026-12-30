"""Private endpoint and enrollment storage; token is never a CLI argument."""
import getpass
import hmac
import json
import os
import warnings
from pathlib import Path

from central.config import CONNECTOR_ROOT, client_tls, endpoint, fingerprint
from gateway.keys import credential
from gateway.state import atomic, lock, read_private
from gateway.schemas import MODELS


def verified_trust(url, ca_path, expected, *, remote=False, tailnet=False):
    endpoint(url, remote=remote, tailnet=tailnet)
    with Path(ca_path).open("rb") as stream:
        pem = stream.read(16385)
    if len(pem) > 16384 or not hmac.compare_digest(fingerprint(pem), expected.lower()):
        raise ValueError("CA fingerprint mismatch")
    client_tls(pem)
    return pem


def enroll(root, url, ca_path, expected, token, replace=False, approved=None, *, remote=False, tailnet=False):
    pem = verified_trust(url, ca_path, expected, remote=remote, tailnet=tailnet)
    credential("Bearer " + token, "server")
    with lock(root, "instance"):
        path = root / "enrollment.json"
        if os.path.lexists(path) and not replace:
            raise ValueError("Existing enrollment")
        data = {"endpoint": url, "ca": pem.decode("ascii"), "token": token}
        if remote:
            data["remote"] = True
        if tailnet:
            data["tailnet"] = True
        if approved is not None:
            if len(approved) > 20 or len(approved) != len(set(approved)) or any(m not in MODELS for m in approved):
                raise ValueError("Invalid local model policy")
            data["models"] = approved
        atomic(path, json.dumps(data).encode())


def load(root):
    data = json.loads(read_private(root / "enrollment.json", 32768))
    if (not isinstance(data, dict) or not {"endpoint", "ca", "token"} <= set(data)
            or set(data) - {"endpoint", "ca", "token", "models", "remote", "tailnet"}
            or ("remote" in data and data["remote"] is not True)
            or ("tailnet" in data and data["tailnet"] is not True)
            or ("remote" in data and "tailnet" in data)):
        raise ValueError("Invalid private enrollment")
    credential("Bearer " + data["token"], "server")
    return endpoint(data["endpoint"], remote=data.get("remote", False), tailnet=data.get("tailnet", False)), client_tls(data["ca"].encode("ascii")), data["token"]


def hidden_token():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Server enrollment token: ")


def approved_models(root):
    data = json.loads(read_private(root / "enrollment.json", 32768))
    models = data.get("models", list(MODELS))
    if (not isinstance(models, list) or len(models) > 20 or
            any(not isinstance(m, str) or m not in MODELS for m in models)
            or len(models) != len(set(models))):
        raise ValueError("Invalid local model policy")
    return models


def set_models(root, models):
    if len(models) > 20 or len(models) != len(set(models)) or any(m not in MODELS for m in models):
        raise ValueError("Invalid local model policy")
    with lock(root, "instance"):
        load(root)  # Verify existing private enrollment before changing policy.
        path = root / "enrollment.json"
        data = json.loads(read_private(path, 32768))
        data["models"] = models
        atomic(path, json.dumps(data).encode())



def retarget(root, url, ca_path, expected, *, remote=False, tailnet=False):
    """Stopped-only trust change, retaining the existing credential and policy."""
    pem = verified_trust(url, ca_path, expected, remote=remote, tailnet=tailnet)
    with lock(root, "instance"):
        load(root)
        approved_models(root)
        path = root / "enrollment.json"
        data = json.loads(read_private(path, 32768))
        data.update(endpoint=url, ca=pem.decode("ascii"))
        data.pop("remote", None)
        data.pop("tailnet", None)
        if remote:
            data["remote"] = True
        if tailnet:
            data["tailnet"] = True
        atomic(path, json.dumps(data).encode())
