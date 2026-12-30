"""Independent local opt-in, restrictions and protected service configuration."""

from __future__ import annotations
import json
import os
import re
from pathlib import Path
from gateway.state import atomic, ensure_root, lock, private, read_private
from .management import canonical, require, uuid_text, decode


def absolute(value, *, directory=False):
    p = Path(value)
    require(
        p.is_absolute()
        and p.resolve(strict=True) == p
        and (p.is_dir() if directory else p.is_file()),
        "invalid_target",
    )
    if os.name == "nt":
        from gateway.windows_state import check_path

        check_path(p)
    else:
        stat = p.stat()
        require(
            (
                stat.st_uid == os.getuid()
                if directory
                else stat.st_uid in (0, os.getuid())
            ),
            "fenced",
        )
        require(not stat.st_mode & 0o022, "fenced")
    return p


class LocalState:
    def __init__(self, root):
        self.root = Path(root)
        require(self.root.is_absolute() and self.root.resolve() == self.root, "fenced")
        ensure_root(self.root)

    def read(self):
        path = self.root / "local-management.json"
        if not os.path.lexists(path):
            return dict(
                consent=False,
                startup=False,
                emergency=False,
                stopped=True,
                service_stop=True,
                executable=None,
                model_dir=None,
                namespaces=[],
                emergency_id=None,
            )
        d = decode(read_private(path, 16384))
        require(
            isinstance(d, dict)
            and set(d)
            == {
                "consent",
                "startup",
                "emergency",
                "stopped",
                "service_stop",
                "executable",
                "model_dir",
                "namespaces",
                "emergency_id",
            },
            "not_ready",
        )
        require(
            all(
                type(d[k]) is bool
                for k in ("consent", "startup", "emergency", "stopped", "service_stop")
            )
        )
        if d["emergency_id"] is not None:
            uuid_text(d["emergency_id"])
        require(d["executable"] is None or isinstance(d["executable"], str))
        require(d["model_dir"] is None or isinstance(d["model_dir"], str))
        require(
            isinstance(d["namespaces"], list)
            and len(d["namespaces"]) <= 32
            and all(
                isinstance(x, str) and re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", x)
                for x in d["namespaces"]
            )
        )
        return d

    def change(self, **changes):
        with lock(self.root, "local-management.lock", wait=True):
            d = self.read()
            require(set(changes) <= set(d))
            d.update(changes)
            atomic(self.root / "local-management.json", canonical(d))
            return d

    def configure(self, executable, model_dir, namespaces):
        exe = absolute(executable)
        models = absolute(model_dir, directory=True)
        require(
            exe.name.lower() in ("ollama", "ollama.exe") and os.access(exe, os.X_OK)
        )
        require(
            len(namespaces) <= 32
            and all(re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", n) for n in namespaces)
        )
        return self.change(
            executable=str(exe),
            model_dir=str(models),
            namespaces=sorted(set(namespaces)),
            consent=True,
            stopped=True,
        )

    def check(self, command):
        p = self.read()
        require(
            p["consent"]
            or command == "runtime.stop"
            and p["executable"] is not None
            or command == "inference.cancel",
            "policy_denied",
        )
        if command not in ("runtime.stop", "inference.cancel"):
            require(not p["emergency"], "policy_denied")
            emergency = self.root / "emergency-stop.json"
            if os.path.lexists(emergency):
                row = decode(read_private(emergency, 4096))
                require(row["state"] not in ("claimed", "uncertain"), "not_ready")
        if command.startswith("model."):
            require(not p["stopped"], "policy_denied")
        return p
