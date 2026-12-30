"""Per-identity durable reservations, with conservative Phase 03 migration."""
import os
import re
from itertools import islice
from gateway.keys import lock, read_keys, Fault
from gateway.state import read_private, atomic, sync_dir

ID_PATTERN = re.compile(r"[0-9a-f]{32}")
PREFIX = "remote-inflight-"


class Recovery:
    def __init__(self, root, legacy=False):
        self.root, self.legacy = root, legacy
        self.global_marker = root / "remote-inflight"
        self.global_block = False
        self.blocked = set()

    def path(self, server_id):
        if not ID_PATTERN.fullmatch(server_id):
            raise ValueError("Invalid server identity")
        return self.global_marker if self.legacy else self.root / (PREFIX + server_id)

    @staticmethod
    def validate(path):
        value = read_private(path, 32).decode("ascii")
        if not ID_PATTERN.fullmatch(value):
            raise ValueError("Invalid recovery marker")
        return value

    def load(self):
        self.blocked.clear()
        self.global_block = os.path.lexists(self.global_marker)
        if self.global_block:
            job = self.validate(self.global_marker)
        # A legacy helper cannot safely ignore new per-server reservations.
        paths = list(islice(self.root.glob(PREFIX + "*"), 65))
        if len(paths) > 64:
            raise ValueError("Too many recovery markers")
        if not paths and not self.global_block:
            return
        with lock(self.root, "keys.lock", exclusive=False):
            keys = read_keys(self.root, "server")
        ids = {k.id for k in keys}
        for path in paths:
            server_id = path.name[len(PREFIX):]
            if server_id not in ids:
                raise ValueError("Unknown recovery identity")
            self.validate(path)
            self.blocked.add(server_id)
        if self.legacy and paths:
            self.global_block = True
        elif self.global_block and not self.legacy and len(ids) == 1:
            # Persist identity-bound copy first; interruption leaves a global lockout.
            server_id = next(iter(ids))
            target = self.path(server_id)
            if os.path.lexists(target) and self.validate(target) != job:
                return
            atomic(target, job.encode())
            self.blocked.add(server_id)
            self.global_marker.unlink()
            sync_dir(self.root)
            self.global_block = False

    def quarantined(self, server_id):
        return self.global_block or server_id in self.blocked

    def reserve(self, server_id, job):
        if self.quarantined(server_id):
            raise Fault(503, "recovery_required")
        path = self.path(server_id)
        if os.path.lexists(path):
            self.blocked.add(server_id)
            raise Fault(503, "recovery_required")
        try:
            atomic(path, job.encode())
        except OSError:
            # A failure before the job is sent still fails closed for this process.
            self.blocked.add(server_id)
            raise Fault(503, "state_unavailable") from None

    def clear(self, server_id, job):
        path = self.path(server_id)
        try:
            if self.validate(path) != job:
                raise ValueError("Wrong recovery job")
            path.unlink()
            sync_dir(self.root)
        except (OSError, ValueError):
            self.blocked.add(server_id)
            raise Fault(503, "state_unavailable") from None
        self.blocked.discard(server_id)

    def quarantine(self, server_id):
        self.blocked.add(server_id)


def recover(root, server_id=None):
    """Caller owns the Central instance lock and has verified physical cessation."""
    if server_id is None:
        path = root / "remote-inflight"
    else:
        with lock(root, "keys.lock", exclusive=False):
            if server_id not in {k.id for k in read_keys(root, "server")}:
                raise ValueError("Unknown server")
        path = Recovery(root).path(server_id)
    Recovery.validate(path)
    path.unlink()
    sync_dir(root)
