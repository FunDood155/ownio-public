"""Pure deterministic policy selection and assignment accounting."""

from dataclasses import dataclass
from central.managed.routing import pick, assigned


@dataclass(eq=False)
class Job:
    priority: bool
    start: float


@dataclass(eq=False)
class Machine:
    shared: bool = True


def test_contested_fleet_streak():
    a, b, private = Machine(), Machine(), Machine(False)
    ordinary, second, incompatible = Job(False, 1), Job(False, 2), Job(False, 0)
    owner, personal, local = Job(True, 3), Job(True, 4), Job(True, 5)
    streak = 0
    for job, slot in [(owner, a), (personal, b), (local, private), (owner, b), (personal, a)]:
        options = {incompatible: [], ordinary: [a, b], second: [b, a], job: [slot]}
        chosen, peer, contested = pick(options, options, streak, 6)
        assert peer == slot and chosen is (ordinary if streak == 3 else job)
        # A poll, failed reservation or rejected SQL dispatch never commits.
        assert pick(options, options, streak, 6) == (chosen, peer, contested)
        streak = assigned(streak, peer, contested)
    assert streak == 0


def test_simultaneous_slots_aging_revocation_and_no_competition():
    a, b = Machine(), Machine()
    ordinary, owner, personal = Job(False, 0), Job(True, 1), Job(True, 2)
    options = {ordinary: [a, b], owner: [b, a], personal: [a]}
    first, slot, contested = pick(options, options, 2, 3)
    assert (first, slot, contested) == (owner, b, True)
    remaining = {ordinary: [a], personal: [a]}
    assert pick(remaining, remaining, assigned(2, b, True), 3) == (ordinary, a, False)
    assert pick(remaining, remaining, 0, 31) == (ordinary, a, False)
    remaining[ordinary] = []
    assert pick(remaining, remaining, 3, 31) == (personal, a, False)
    assert assigned(3, a, False) == 0
    remaining[personal] = []
    assert pick(remaining, remaining, 0, 31) is None


def test_changed_resident_digest_never_reaches_chat(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock
    import pytest
    from gateway.inference import Runtime
    from gateway.keys import Fault
    from gateway.schemas import Chat, MODELS

    model = next(iter(MODELS))
    runtime = Runtime(None, tmp_path)
    runtime.eligible = AsyncMock()
    runtime.switch = AsyncMock()
    runtime.resident = AsyncMock(return_value=None)
    runtime.metadata = AsyncMock(
        side_effect=[
            {"thinking": {"values": [False]}},
            {"models": [{"name": MODELS[model], "digest": "b" * 64}]},
        ]
    )
    request = Chat(model=model, messages=[{"role": "user", "content": "synthetic"}])
    record = {"id": "a" * 32, "artifact_digest": "sha256:" + "a" * 64}
    with pytest.raises(Fault) as error:
        asyncio.run(runtime.run(request, record, None, lambda: None))
    assert error.value.code == "model_unavailable"
    assert not runtime.marker.exists()
