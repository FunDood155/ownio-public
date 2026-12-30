"""Durable one-attempt recovery and explicit coordinator boundary for 018."""

from __future__ import annotations
import asyncio
import json
import os
import time
from dataclasses import asdict
from uuid import uuid4
from typing import Protocol

from gateway.state import atomic, lock, read_private
from .management import Fence, canonical, proof, require, uuid_text, scalar_time, decode

SUPPRESSIONS = {
    "opt_out",
    "intentional_shutdown",
    "emergency_stop",
    "revoked",
    "authorized_suppression",
}


class RecoveryAuthority(Protocol):
    """Trusted 018 coordinator: its claim/validate/resolve must confirm real
    current worker transitions and actual ready evidence, not parsing alone."""

    async def detect(self, incident: dict) -> bool: ...
    async def authorize(self, incident: dict, fence: Fence) -> bool: ...
    async def claim(self, incident: dict, fence: Fence) -> bool: ...
    async def validate(self, incident: dict, fence: Fence) -> bool: ...
    async def failure(self, incident: dict, fence: Fence) -> bool: ...
    async def resolve(
        self, incident: dict, fence: Fence, evidence: str, manual: bool
    ) -> bool: ...


class Recovery:
    """One incident per process creation identity. No autorun without current DB claim.

    An automatic recovery within this local management history disables further
    automatic cycling until a separately authorized manual resolution. An open
    incident is never erased by reconnect/restart/dismissal.
    """

    def __init__(
        self,
        state,
        supervisor,
        runtime,
        gate,
        authority=None,
        *,
        clock=time.time,
        monotonic=time.monotonic,
    ):
        self.state, self.supervisor, self.runtime, self.gate = (
            state,
            supervisor,
            runtime,
            gate,
        )
        self.authority, self.clock, self.monotonic = authority, clock, monotonic
        self.path = state.root / "runtime-incident.json"
        self.observed_at = monotonic()

    def read(self):
        if not os.path.lexists(self.path):
            return None
        d = decode(read_private(self.path, 32768))
        require(
            isinstance(d, dict)
            and set(d)
            == {
                "id",
                "fence",
                "process",
                "detected",
                "not_before",
                "state",
                "suppression",
                "attempted",
                "outcome",
                "evidence",
                "cycles",
            }
        )
        uuid_text(d["id"])
        require(d["fence"] is None or Fence(**d["fence"]))
        require(
            isinstance(d["process"], str)
            and len(d["process"]) == 64
            and scalar_time(d["detected"])
            and d["not_before"] == d["detected"] + 5
        )
        require(
            d["state"]
            in (
                "waiting",
                "suppressed",
                "attempting",
                "validating",
                "critical",
                "resolved",
            )
        )
        require(d["suppression"] is None or d["suppression"] in SUPPRESSIONS)
        require(
            type(d["attempted"]) is bool
            and type(d["cycles"]) is int
            and 0 <= d["cycles"] <= 1
        )
        require(
            d["outcome"]
            in (
                None,
                "suppressed",
                "uncertain",
                "restart_failed",
                "readiness_failed",
                "automatic_recovered",
                "manual_recovered",
                "retired",
            )
        )
        require(
            d["evidence"] is None
            or isinstance(d["evidence"], str)
            and len(d["evidence"]) == 64
        )
        require(d["state"] not in ("attempting", "validating") or d["attempted"])
        return d

    def save(self, data):
        atomic(self.path, canonical(data))
        self.gate.recovery_block = data["state"] != "resolved"
        return data

    def recover(self):
        with lock(self.state.root, "recovery.lock", wait=True):
            r = self.read()
            if r:
                if r["state"] == "attempting":
                    r.update(state="critical", outcome="uncertain")
                    self.save(r)
                self.gate.recovery_block = r["state"] != "resolved"
            self.observed_at = self.monotonic()
            return r

    def suppression(self):
        p = self.state.read()
        if not p["consent"]:
            return "opt_out"
        if p["stopped"] or p["service_stop"]:
            return "intentional_shutdown"
        if p["emergency"]:
            return "emergency_stop"
        return None

    async def detect(self, fence=None):
        # Only a real previously recorded owned process disappearance counts.
        if self.supervisor.observe() != "crashed":
            return self.read()
        ident = self.supervisor.record()["identity"]
        require(ident is not None, "not_ready")
        fingerprint = proof(ident)
        with lock(self.state.root, "recovery.lock", wait=True):
            previous = self.read()
            if previous and (
                previous["process"] == fingerprint or previous["state"] != "resolved"
            ):
                self.gate.recovery_block = previous["state"] != "resolved"
                return previous
            suppression = self.suppression()
            cycles = previous["cycles"] if previous else 0
            if cycles:
                suppression = suppression or "authorized_suppression"
            # Unbound local observation is waiting/deferred, not a DB incident.
            r = dict(
                id=str(uuid4()),
                fence=asdict(fence) if fence else None,
                process=fingerprint,
                detected=self.clock(),
                not_before=0,
                state="suppressed" if suppression else "waiting",
                suppression=suppression,
                attempted=False,
                outcome="suppressed" if suppression else None,
                evidence=None,
                cycles=cycles,
            )
            r["not_before"] = r["detected"] + 5
            self.save(r)
            self.observed_at = self.monotonic()
        if self.authority is not None and fence is not None:
            # 018 maps this to v3_recovery_detect; DB has independent +5 timing.
            await self.authority.detect(r.copy())
        return r

    async def bind(self, fence: Fence):
        """Adopt an existing *unattempted* local observation under current
        authenticated authority. Never allocate a new incident on reconnect.
        The coordinator must idempotently confirm v3_recovery_detect with the
        same ID and honor its own DB restart_not_before timestamp.
        """
        from .policy import hardware

        require(
            self.authority is not None and fence.machine == hardware(self.state.root),
            "fenced",
        )
        r = self.read()
        require(
            r is not None
            and r["state"] in ("waiting", "suppressed")
            and not r["attempted"],
            "not_ready",
        )
        previous = Fence(**r["fence"]) if r["fence"] else None
        require(previous is None or (
            previous.server, previous.account, previous.machine, previous.generation, previous.epoch
        ) == (fence.server, fence.account, fence.machine, fence.generation, fence.epoch), "fenced")
        candidate = {**r, "fence": asdict(fence)}
        async with asyncio.timeout(5):
            require(
                await self.authority.authorize(candidate.copy(), fence) is True,
                "fenced",
            )
        with lock(self.state.root, "recovery.lock", wait=True):
            require(self.read() == r, "fenced")
            self.save(candidate)
        async with asyncio.timeout(5):
            require(await self.authority.detect(candidate.copy()) is True, "fenced")
        return candidate

    async def attempt(self, fence):
        r = self.read()
        if r is None or r["state"] != "waiting" or r["attempted"]:
            return r
        if self.clock() < r["not_before"] or self.monotonic() - self.observed_at < 5:
            return r
        reason = self.suppression()
        if reason:
            with lock(self.state.root, "recovery.lock", wait=True):
                r = self.read()
                if r["state"] == "waiting":
                    r.update(
                        state="suppressed", suppression=reason, outcome="suppressed"
                    )
                    self.save(r)
            return r
        if (
            self.authority is None
            or not isinstance(fence, Fence)
            or r["fence"] != asdict(fence)
            or not self.gate.idle()
            or self.gate.routine
            or self.gate.journal.fenced()
            or self.supervisor.observe() != "crashed"
        ):
            return r  # no fresh authority or unsafe work; fence stays intact
        async with asyncio.timeout(5):
            if await self.authority.authorize(r.copy(), fence) is not True:
                return r
            if await self.authority.claim(r.copy(), fence) is not True:
                return r
        with lock(self.state.root, "recovery.lock", wait=True):
            r = self.read()
            if r["state"] != "waiting" or r["attempted"]:
                return r
            r.update(state="attempting", attempted=True, cycles=1)
            self.save(r)  # durable before process launch
        self.gate.routine = True

        async def recheck():
            require(
                self.suppression() is None
                and self.gate.idle()
                and not self.gate.journal.fenced(),
                "fenced",
            )
            async with asyncio.timeout(5):
                require(
                    await self.authority.authorize(r.copy(), fence) is True, "fenced"
                )

        try:
            async with asyncio.timeout(45):
                await recheck()
                result = await self.supervisor.start(self.runtime, recheck, recheck)
                await recheck()
                require(
                    result.get("verified") is True and result.get("idle") is True,
                    "verification_failed",
                )
                r.update(state="validating", evidence=proof(result))
                self.save(r)
                # A validated local restart alone is not DB ready or resolved.
                # The coordinator must establish actual policy/ready lease first.
                require(
                    await self.authority.validate(r.copy(), fence) is True,
                    "verification_failed",
                )
        except BaseException as exc:
            r.update(
                state="critical",
                outcome=(
                    "uncertain"
                    if isinstance(exc, (TimeoutError, asyncio.CancelledError))
                    else (
                        "readiness_failed"
                        if r["state"] == "validating"
                        or getattr(exc, "code", None) == "verification_failed"
                        else "restart_failed"
                    )
                ),
            )
            self.save(r)
            if not isinstance(exc, Exception):
                raise
            try:
                async with asyncio.timeout(5):
                    await self.authority.failure(r.copy(), fence)
            except Exception:
                pass
        finally:
            self.gate.routine = False
        return r

    async def resolve(self, fence, *, manual=False):
        """Coordinator must freshly validate readiness and actual DB resolution."""
        r = self.read()
        require(
            r is not None and r["state"] != "resolved" and self.authority is not None,
            "not_ready",
        )
        require(manual or r["state"] == "validating", "fenced")
        require(
            self.suppression() is None
            and self.gate.idle()
            and not self.gate.journal.fenced(),
            "not_ready",
        )
        observed = await self.supervisor.verify(self.runtime)
        evidence = proof(observed)
        async with asyncio.timeout(5):
            require(await self.authority.authorize(r.copy(), fence) is True, "fenced")
            require(
                await self.authority.resolve(r.copy(), fence, evidence, manual) is True,
                "fenced",
            )
        r.update(
            state="resolved",
            outcome="manual_recovered" if manual else "automatic_recovered",
            evidence=evidence,
            cycles=0 if manual else r["cycles"],
        )
        return self.save(r)
