"""Local-only management contract. Network authentication/DB coordination belong to 018."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

from gateway.state import atomic, ensure_root, lock, read_private

DEADLINES = {
    "runtime.start": 45,
    "runtime.stop": 45,
    "runtime.restart": 90,
    "model.load": 120,
    "model.unload": 60,
    "model.download": 3600,
    "model.delete": 30,
    "inference.cancel": 30,
}
FAILURES = frozenset(
    (
        "offline",
        "deadline",
        "fenced",
        "not_authorized",
        "not_ready",
        "busy",
        "invalid_target",
        "runtime_error",
        "cancelled",
        "unknown_outcome",
        "verification_failed",
        "policy_denied",
    )
)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
TAG = re.compile(
    r"(?:[a-z0-9][a-z0-9_-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,127}:[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
)
MAX_RECORDS = 1024


class Denied(Exception):
    def __init__(self, code):
        super().__init__(code if code in FAILURES else "runtime_error")
        self.code = str(self)


def require(condition, code="invalid_target"):
    if not condition:
        raise Denied(code)


def uuid_text(value):
    require(isinstance(value, str) and len(value) == 36)
    try:
        require(str(UUID(value)) == value)
    except ValueError:
        raise Denied("invalid_target") from None
    return value


def digest(value):
    require(isinstance(value, str) and DIGEST.fullmatch(value))
    return value


def tag(value):
    require(
        isinstance(value, str)
        and TAG.fullmatch(value)
        and ".." not in value
        and not value.startswith("library/")
    )
    return value


def decode(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "not_ready")
            result[key] = value
        return result

    return json.loads(
        data,
        object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(Denied("not_ready")),
    )


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def proof(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def scalar_time(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value < 10**11


@dataclass(frozen=True)
class Fence:
    server: str
    account: str
    machine: str
    session: str
    generation: int
    epoch: int

    def __post_init__(self):
        for value in (self.server, self.account, self.machine):
            uuid_text(value)
        require(
            isinstance(self.session, str) and re.fullmatch("[0-9a-f]{32}", self.session)
        )
        require(
            all(type(x) is int and 0 < x < 2**63 for x in (self.generation, self.epoch))
        )


@dataclass(frozen=True)
class Operation:
    id: str
    fence: Fence
    operation: str
    submitted: float
    expires: float
    deadline: float
    configuration: str | None = None
    job: str | None = None
    runtime_tag: str | None = None
    artifact_digest: str | None = None
    confirmed: bool = False
    # Approved upper bound from trusted catalog/preflight, not a measurement.
    expected_bytes: int | None = None

    def __post_init__(self):
        uuid_text(self.id)
        require(isinstance(self.fence, Fence) and self.operation in DEADLINES)
        require(
            all(scalar_time(x) for x in (self.submitted, self.expires, self.deadline))
        )
        require(
            0 < self.expires - self.submitted <= 30
            and 0 < self.deadline - self.expires <= DEADLINES[self.operation]
        )
        require(type(self.confirmed) is bool)
        if self.operation.startswith("model."):
            tag(self.runtime_tag)
            require(self.job is None)
            if self.configuration is not None:
                uuid_text(self.configuration)
            if self.operation != "model.download":
                require(self.configuration is not None and self.expected_bytes is None)
                digest(self.artifact_digest)
            elif self.artifact_digest is not None:
                digest(self.artifact_digest)
            if self.operation == "model.download":
                require(
                    self.confirmed
                    and type(self.expected_bytes) is int
                    and 0 < self.expected_bytes < 2**50,
                    "policy_denied",
                )
            if self.operation == "model.delete":
                require(self.confirmed, "policy_denied")
        else:
            require(
                all(
                    x is None
                    for x in (
                        self.configuration,
                        self.runtime_tag,
                        self.artifact_digest,
                        self.expected_bytes,
                    )
                )
            )
            if self.operation == "inference.cancel":
                uuid_text(self.job)
            else:
                require(self.job is None)

    @classmethod
    def parse(cls, raw):
        require(isinstance(raw, dict) and len(raw) <= 13)
        try:
            return cls(**{**raw, "fence": Fence(**raw["fence"])})
        except (TypeError, KeyError, ValueError):
            raise Denied("invalid_target") from None


@dataclass(frozen=True)
class Result:
    id: str
    state: str
    failure: str | None = None
    evidence: str | None = None
    observed_digest: str | None = None

    def db_step(self, database_state):
        # Uncertain is a fence, NEVER an inferred successful terminal step.
        require(
            self.state in ("succeeded", "failed", "cancelled", "uncertain"), "not_ready"
        )
        if self.state == "uncertain":
            require(
                database_state in ("submitted", "acknowledged", "executing"), "fenced"
            )
        elif self.state == "succeeded":
            require(database_state == "executing", "fenced")
        else:
            require(database_state in ("executing", "uncertain"), "fenced")
        return dict(
            step=self.state,
            evidence=self.evidence,
            failure=self.failure,
            observed_digest=self.observed_digest,
        )


class Authority(Protocol):
    """Trusted in-process adapter, not data from an envelope or remote payload.

    018 must bind current authenticated machine/session/account, generation/epoch,
    restrictions, configuration/artifact policy, and successful DB execute claim.
    Every check must be fresh; a timeout/exception denies. No default allow.
    """

    async def authorize(self, op: Operation) -> bool: ...
    async def claim(self, op: Operation) -> bool: ...


class Journal:
    """Protected replay ledger. Never evict IDs automatically: fail closed at cap.

    A claim survives process death. On restart any claimed/started row becomes
    uncertain, including the window before first side effect. No automatic replay.
    """

    def __init__(self, root: Path):
        self.root = root
        ensure_root(root)
        self.path = root / "management.json"

    def _read(self):
        if not os.path.lexists(self.path):
            return {}
        rows = decode(read_private(self.path, 2 * 1024 * 1024))
        require(isinstance(rows, dict) and len(rows) <= MAX_RECORDS, "not_ready")
        for key, row in rows.items():
            uuid_text(key)
            require(
                isinstance(row, dict) and set(row) == {"payload", "routine", "result"},
                "not_ready",
            )
            require(
                isinstance(row["payload"], str)
                and re.fullmatch("[0-9a-f]{64}", row["payload"])
            )
            require(type(row["routine"]) is bool and isinstance(row["result"], dict))
            r = Result(**row["result"])
            require(
                r.id == key
                and r.state
                in (
                    "claimed",
                    "executing",
                    "succeeded",
                    "failed",
                    "cancelled",
                    "uncertain",
                )
            )
            if r.state in ("claimed", "executing"):
                require(r.failure is r.evidence is r.observed_digest is None)
            elif r.state == "uncertain":
                require(
                    r.failure == "unknown_outcome"
                    and r.evidence is r.observed_digest is None
                )
            else:
                require(
                    isinstance(r.evidence, str)
                    and re.fullmatch("[0-9a-f]{64}", r.evidence)
                )
                require(
                    (r.state == "succeeded" and r.failure is None)
                    or (r.state != "succeeded" and r.failure in FAILURES)
                )
                if r.observed_digest is not None:
                    require(r.state == "succeeded")
                    digest(r.observed_digest)
        return rows

    def _write(self, rows):
        atomic(self.path, canonical(rows))

    def recover(self):
        # Only call while holding the Connector/runtime instance lease.
        with lock(self.root, "management.lock", wait=True):
            rows = self._read()
            dirty = False
            for key, row in rows.items():
                if row["result"]["state"] in ("claimed", "executing"):
                    row["result"] = asdict(Result(key, "uncertain", "unknown_outcome"))
                    dirty = True
            if dirty:
                self._write(rows)

    def claim(self, op):
        fingerprint = proof(asdict(op))
        routine = op.operation != "inference.cancel"
        with lock(self.root, "management.lock", wait=True):
            rows = self._read()
            if op.id in rows:
                row = rows[op.id]
                require(row["payload"] == fingerprint, "invalid_target")
                return Result(**row["result"]), False
            require(len(rows) < MAX_RECORDS, "not_ready")
            require(
                not any(
                    row["routine"]
                    and row["result"]["state"] in ("claimed", "executing", "uncertain")
                    for row in rows.values()
                )
                or not routine,
                "busy",
            )
            result = Result(op.id, "claimed")
            rows[op.id] = dict(
                payload=fingerprint, routine=routine, result=asdict(result)
            )
            self._write(rows)
            return result, True

    def change(self, result, expected):
        with lock(self.root, "management.lock", wait=True):
            rows = self._read()
            row = rows[result.id]
            require(row["result"]["state"] == expected, "fenced")
            row["result"] = asdict(result)
            self._write(rows)

    def lookup(self, op):
        with lock(self.root, "management.lock", wait=True):
            row = self._read().get(op.id)
            if row:
                require(row["payload"] == proof(asdict(op)))
                return Result(**row["result"])
        return None

    def fenced(self):
        with lock(self.root, "management.lock", wait=True):
            return any(
                r["routine"]
                and r["result"]["state"] in ("claimed", "executing", "uncertain")
                for r in self._read().values()
            )

    def _reconcile(self, op, *, evidence):
        """Explicit trusted coordinator reconciliation, only to failed/cancelled.

        Evidence must be actual adapter observation and current authority. Caller
        must separately reconcile DB. No arbitrary local CLI reset.
        """
        require(
            isinstance(evidence, dict) and evidence.get("idle") is True, "not_ready"
        )
        require(self.lookup(op).state == "uncertain", "fenced")
        result = Result(op.id, "failed", "verification_failed", proof(evidence))
        self.change(result, "uncertain")
        return result


class Executor:
    def __init__(
        self,
        journal,
        adapter,
        authority=None,
        *,
        clock=time.time,
        monotonic=time.monotonic,
    ):
        self.journal, self.adapter, self.authority = journal, adapter, authority
        self.clock, self.monotonic = clock, monotonic

    async def check(self, op, until, *, initial=False):
        require(
            self.clock() < op.deadline
            and self.monotonic() < until
            and (not initial or op.submitted <= self.clock() < op.expires),
            "deadline",
        )
        require(self.authority is not None, "not_authorized")
        async with asyncio.timeout(5):
            require(await self.authority.authorize(op) is True, "fenced")
        self.adapter.check_consent(op.operation)

    async def execute(self, op):
        require(isinstance(op, Operation))
        # Check authority even for duplicates: do not disclose previous results
        # to a stale session. Expired duplicates may be recovered by coordinator.
        require(self.authority is not None, "not_authorized")
        async with asyncio.timeout(5):
            require(await self.authority.authorize(op) is True, "fenced")
        prior = self.journal.lookup(op)
        if prior:
            return prior
        until = self.monotonic() + max(
            0, min(DEADLINES[op.operation] + 30, op.deadline - self.clock())
        )
        await self.check(op, until, initial=True)
        prior, fresh = self.journal.claim(op)
        if not fresh:
            return prior
        state = "claimed"
        effect = False

        async def recheck():
            await self.check(op, until)
            self.adapter.check_consent(op.operation)

        async def before_effect():
            nonlocal effect
            await recheck()
            effect = True

        try:
            async with asyncio.timeout_at(
                asyncio.get_running_loop().time() + max(0, until - self.monotonic())
            ):
                async with asyncio.timeout(5):
                    require(await self.authority.claim(op) is True, "fenced")
                await self.check(op, until, initial=True)
                self.journal.change(Result(op.id, "executing"), "claimed")
                state = "executing"
                evidence = await self.adapter.perform(op, before_effect, recheck)
                await recheck()
                require(
                    isinstance(evidence, dict) and evidence.get("verified") is True,
                    "verification_failed",
                )
                observed = evidence.get("observed_digest")
                if op.operation == "model.download":
                    digest(observed)
                    require(
                        op.artifact_digest in (None, observed), "verification_failed"
                    )
                else:
                    require(observed is None, "verification_failed")
                result = Result(
                    op.id,
                    "succeeded",
                    evidence=proof(evidence),
                    observed_digest=observed,
                )
        except BaseException as exc:
            # Once a side effect might have occurred, neither exceptions nor
            # cancellation prove terminal failure. Keep the fence.
            if effect or isinstance(exc, (asyncio.CancelledError, TimeoutError)):
                result = Result(op.id, "uncertain", "unknown_outcome")
            else:
                failure = exc.code if isinstance(exc, Denied) else "runtime_error"
                result = Result(
                    op.id,
                    "failed",
                    failure,
                    proof({"failure": failure, "effect": False}),
                )
            self.journal.change(result, state)
            if not isinstance(exc, Exception):
                raise
            return result
        self.journal.change(result, state)
        return result

    async def reconcile(self, op):
        require(self.authority is not None, "not_authorized")
        async with asyncio.timeout(5):
            require(await self.authority.authorize(op) is True, "fenced")
        evidence = await self.adapter.reconciliation_evidence(op)
        async with asyncio.timeout(5):
            require(await self.authority.authorize(op) is True, "fenced")
        return self.journal._reconcile(op, evidence=evidence)
