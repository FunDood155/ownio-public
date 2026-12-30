"""Deterministic bounded-stream and adaptive sampling regressions for 018."""
import asyncio
from types import SimpleNamespace

import pytest

from central.managed import live
from gateway.keys import Fault
from connector import telemetry


class Request:
    async def is_disconnected(self):
        return False


@pytest.mark.asyncio
async def test_bounded_subscriptions_and_projection_replacement(monkeypatch):
    state = {"account": "own", "fleet": [{"id": "owned"}], "audit": []}
    async def projection(*_):
        return state.copy()
    monkeypatch.setattr(live, "projection", projection)
    monkeypatch.setattr(live, "POLL", 0)
    streams = live.Streams()
    hub = SimpleNamespace(closing=False)
    responses = [await streams.response(hub, "synthetic", Request()) for _ in range(live.LIMIT)]
    assert streams.active == live.LIMIT
    with pytest.raises(Fault) as caught:
        await streams.response(hub, "synthetic", Request())
    assert caught.value.status == 429
    iterator = responses[0].body_iterator
    first = await anext(iterator)
    assert "event: snapshot" in first and "owned" in first
    # Slow/unread consumer accumulates no event list; only a new full field
    # replacement is sampled when resumed, never a replay of revoked entries.
    state["fleet"] = [{"id": "temporary"}]
    state["fleet"] = []
    state["audit"] = None
    second = await anext(iterator)
    assert second == 'event: update\ndata: {"fleet":[],"audit":null}\n\n'
    await iterator.aclose()
    for response in responses[1:]:
        await response.background()
    assert streams.active == 0
    with pytest.raises(Fault) as caught:
        live.encode({"oversized":"x" * live.MAX_SNAPSHOT})
    assert caught.value.status == 503


def test_sampler_interval_switch_is_independent_of_transport(monkeypatch,tmp_path):
    # A virtual monotonic clock and deterministic wait prove that the active
    # transition interrupts an idle interval and backoff resumes at 15s.
    fake_time = 0.0
    samples = []
    active = False
    def clock():
        return fake_time
    def sample(path, first):
        samples.append(round(fake_time,2))
        return None
    class Stop:
        def is_set(self):
            return fake_time >= 20
        def wait(self, seconds):
            nonlocal fake_time, active
            fake_time += seconds
            active = 1 <= fake_time < 5
        def set(self):
            pass
    monkeypatch.setattr(telemetry,"monotonic",clock)
    monkeypatch.setattr(telemetry,"sample",sample)
    sampler = telemetry.Sampler(tmp_path, interval=lambda: 2 if active else 15)
    sampler.stop = Stop()
    sampler._work()
    assert samples == [0.0,2.0,4.0,19.0]
