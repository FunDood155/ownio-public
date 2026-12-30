"""Independent local emergency inhibition and one safe managed-stop attempt.

A local emergency is not a platform emergency or an inferred idle result.
An interrupted inference or uncertain runtime operation keeps its own fence.
"""

import asyncio
import json
import os
from uuid import uuid4

from gateway.state import atomic, lock, read_private
from .management import canonical, proof, require, uuid_text, decode


class Emergency:
    def __init__(self, state, adapter):
        self.state, self.adapter = state, adapter
        self.path = state.root / "emergency-stop.json"

    def read(self):
        if not os.path.lexists(self.path):
            return None
        row = decode(read_private(self.path, 4096))
        require(isinstance(row, dict) and set(row) == {"id", "state", "evidence"})
        uuid_text(row["id"])
        require(
            row["state"] in ("claimed", "stopped", "uncertain", "external", "blocked")
        )
        require(
            row["evidence"] is None
            or isinstance(row["evidence"], str)
            and len(row["evidence"]) == 64
        )
        return row

    def save(self, row):
        atomic(self.path, canonical(row))
        return row

    def recover(self):
        with lock(self.state.root, "emergency.lock", wait=True):
            row = self.read()
            if row and row["state"] == "claimed":
                row["state"] = "uncertain"
                self.save(row)

    async def stop_if_safe(self):
        pref = self.state.read()
        if not pref["emergency"]:
            return self.read()
        # Emergency local consent is explicit; never expose external controls.
        identity = pref["emergency_id"]
        if identity is None:
            return None
        if not self.adapter.gate.idle() or self.adapter.gate.routine:
            return None
        with lock(self.state.root, "emergency.lock", wait=True):
            row = self.read()
            if row and (
                row["id"] == identity or row["state"] in ("claimed", "uncertain")
            ):
                return row
            status = self.adapter.supervisor.observe()
            if status in ("external", "conflict", "uncertain"):
                return self.save(dict(id=identity, state="external", evidence=None))
            if status == "starting":
                return None
            if status in ("stopped", "crashed"):
                return self.save(
                    dict(
                        id=identity,
                        state="stopped",
                        evidence=proof({"runtime": status}),
                    )
                )
            row = dict(id=identity, state="claimed", evidence=None)
            self.save(row)
        self.adapter.gate.routine = True

        async def recheck():
            p = self.state.read()
            require(
                p["emergency"]
                and p["emergency_id"] == identity
                and self.adapter.gate.idle(),
                "fenced",
            )

        try:
            async with asyncio.timeout(45):
                observed = await self.adapter.supervisor.stop(
                    self.adapter.runtime, recheck, recheck
                )
                await recheck()
                row.update(state="stopped", evidence=proof(observed))
        except BaseException as exc:
            row["state"] = "uncertain"
            if not isinstance(exc, Exception):
                self.save(row)
                raise
        finally:
            self.adapter.gate.routine = False
        return self.save(row)
