import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import httpx
import httpx2
import openai
import pytest

from gateway.keys import manage, read_keys
from gateway.main import create_app
from gateway.metrics import Metrics
from gateway.schemas import MODELS

pytestmark = pytest.mark.asyncio
MODEL = "qwen3.5-2b"
TAG = MODELS[MODEL]
BODY = dict(model=MODEL, messages=[dict(role="user", content="private prompt")])
URL = "/v1/chat/completions"


class Fake:
    def __init__(self):
        self.tags = [{"name": name} for name in MODELS.values()]
        self.loaded = None
        self.calls = []
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.resume.set()
        self.fail = ""
        self.ending = dict(done=True, done_reason="stop", eval_count=3, prompt_eval_count=2,
                           eval_duration=1000000000)

    async def __call__(self, request):
        assert request.url.host == "127.0.0.1" and request.url.port == 11434
        path = request.url.path
        data = json.loads(request.content or b"{}")
        self.calls.append((path, data))
        if self.fail == path:
            return httpx.Response(500, text="PRIVATE body")
        if path == "/api/version":
            return httpx.Response(200, json={"version": "1.0"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": self.tags})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": self.loaded}] if self.loaded else []})
        if path == "/api/show":
            return httpx.Response(200, json={"thinking": {"values": [False, True]}})
        if path == "/api/generate":
            if self.fail != "stuck":
                self.loaded = data["model"] if data["keep_alive"] else None
            return httpx.Response(200, json={"done": True})
        assert path == "/api/chat"
        self.started.set()
        await self.resume.wait()
        first = dict(done=False, message=dict(role="assistant", thinking="private thought",
                                              content="private answer"))
        tail = json.dumps(self.ending) if self.ending else self.fail
        return httpx.Response(200, content=(json.dumps(first) + "\n" + tail).encode())


def headers(key):
    return {"Authorization": "Bearer " + key["secret"]}


@asynccontextmanager
async def running(root, fake, **limits):
    app = create_app(root, httpx.MockTransport(fake), **limits)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://127.0.0.1") as client:
            yield app, client


@pytest.fixture
def keys(tmp_path):
    return [manage(tmp_path, "create", f"client {i}", i == 0) for i in range(5)]


async def test_registry(tmp_path, keys):
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda key: manage(tmp_path, "revoke", key["id"]), keys))
    assert all(k.revoked for k in read_keys(tmp_path))
    assert (tmp_path / "keys.json").stat().st_mode & 0o777 == 0o600
    assert keys[0]["secret"] not in (tmp_path / "keys.json").read_text()
    assert "verifier" not in str(manage(tmp_path, "list"))
    with pytest.raises(ValueError):
        manage(tmp_path, "create", "x" * 49)


async def test_auth_health_and_docs(tmp_path, keys):
    fake = Fake()
    async with running(tmp_path, fake) as (app, client):
        assert (await client.get("/health")).json() == dict(alive=True, ready=True, reachable=True, recovery=False)
        assert (await client.get("/docs")).status_code == 200
        assert (await client.get("/assets/swagger-ui-bundle.js")).is_success
        assert (await client.get("/v1/status", headers=headers(keys[1]))).status_code == 403
        assert (await client.get("/v1/status", headers=headers(keys[0]))).is_success
        for invalid in ({}, {"Authorization": "Bearer invalid"}):
            assert (await client.get("/v1/models", headers=invalid)).status_code == 401
        manage(tmp_path, "revoke", keys[1]["id"])
        assert (await client.post(URL, headers=headers(keys[1]), json=BODY)).status_code == 401
        with pytest.raises(BlockingIOError):
            async with running(tmp_path, fake):
                pytest.fail("Second instance")
        for value in ("{}", None):
            path = tmp_path / "keys.json"
            if value:
                path.write_text(value)
            else:
                path.unlink()
            assert (await client.get("/v1/models", headers=headers(keys[0]))).status_code == 503
            assert not (await client.get("/health")).json()["ready"]


async def test_catalog(tmp_path, keys):
    fake = Fake()
    fake.tags = [{"name": TAG, "remote_host": "invalid"}, {"name": "other"}]
    async with running(tmp_path, fake) as (_, client):
        client.headers.update(headers(keys[0]))
        assert (await client.get("/v1/models")).json()["data"] == []
        assert (await client.post(URL, json=BODY)).status_code == 503
        assert (await client.post(URL, json=dict(BODY, model=TAG))).status_code == 404
        fake.fail = "/api/tags"
        response = await client.get("/v1/models")
        assert response.status_code == 503 and "PRIVATE" not in response.text
        assert not fake.started.is_set()


@pytest.mark.parametrize("bad", [
    dict(max_tokens=True), dict(max_tokens=1025), dict(temperature=True), dict(temperature=-1),
    dict(think=1), dict(tools=[]), dict(stream_options={"include_usage": True}),
    dict(messages=[]), dict(messages=[dict(role="user", content=[])]),
    dict(messages=[dict(role="user", content="é" * 2049)]),
    dict(messages=[dict(role="user", content="x" * 3400)]),
    dict(messages=BODY["messages"] * 21), dict(messages=[dict(role="tool", content="x")]),
])
async def test_invalid(tmp_path, keys, bad):
    async with running(tmp_path, Fake()) as (_, client):
        result = await client.post(URL, json=dict(BODY, **bad), headers=headers(keys[1]))
        assert result.status_code == 400 and "private" not in result.text


async def test_chunked_and_nan(tmp_path, keys):
    async def chunks():
        yield b" " * 32000
        yield b" " * 769

    async with running(tmp_path, Fake()) as (_, client):
        client.headers.update(headers(keys[0]))
        assert (await client.post(URL, content=chunks())).status_code == 413
        assert (await client.post(URL, content=json.dumps(dict(BODY, temperature=float("nan"))))).status_code == 400


async def test_real_sdk(tmp_path, keys):
    fake = Fake()
    async with running(tmp_path, fake) as (app, client):
        transport = httpx2.ASGITransport(app=app)
        async with openai.AsyncOpenAI(api_key=keys[0]["secret"], base_url="http://127.0.0.1/v1",
                                      max_retries=0, http_client=httpx2.AsyncClient(
                                          transport=transport, trust_env=False)) as sdk:
            assert [m.id for m in (await sdk.models.list()).data] == list(MODELS)
            result = await sdk.chat.completions.create(**BODY)
            assert result.usage.total_tokens == 5
            assert result.choices[0].message.content == "private answer"
            assert "private thought" not in result.model_dump_json()
            stream = await sdk.chat.completions.create(**BODY, stream=True, extra_body={"think": True},
                                                       stream_options={"include_usage": True})
            chunks = [chunk async for chunk in stream]
            assert len({chunk.id for chunk in chunks}) == 1
            assert chunks[0].choices[0].delta.role == "assistant"
            assert chunks[1].choices[0].delta.reasoning_content == "private thought"
            assert chunks[2].choices[0].delta.content == "private answer"
            assert chunks[-1].usage.total_tokens == 5
            fake.ending = None
            stream = await sdk.chat.completions.create(**BODY, stream=True)
            with pytest.raises(openai.APIError):
                async for _ in stream:
                    pass
        status = (await client.get("/v1/status", headers=headers(keys[0]))).text
        logs = (tmp_path / "requests-0.jsonl").read_text()
        for secret in ("private prompt", "private thought", "private answer", keys[0]["secret"]):
            assert secret not in status + logs
        assert app.state.metrics.total["completed"] == 2


async def test_switch_and_finish(tmp_path, keys):
    fake = Fake()
    fake.ending = dict(done=True, done_reason="length")
    async with running(tmp_path, fake) as (_, client):
        client.headers.update(headers(keys[0]))
        for model in [MODEL, MODEL, "qwen3.5-4b"]:
            result = await client.post(URL, json=dict(BODY, model=model, stream=True))
            assert result.text.endswith("data: [DONE]\n\n")
            assert '"finish_reason":"length"' in result.text
        actions = [data["keep_alive"] for path, data in fake.calls if path == "/api/generate"]
        assert actions == ["5m", 0, "5m"]
        assert (await client.post(URL, json=BODY)).json()["usage"] is None
        fake.fail = "stuck"
        result = await client.post(URL, json=dict(BODY, model="qwen3.5-4b"))
        assert result.status_code == 503 and fake.loaded == TAG


async def test_external_resident(tmp_path, keys):
    fake = Fake()
    fake.loaded = TAG
    async with running(tmp_path, fake) as (_, client):
        assert (await client.post(URL, json=BODY, headers=headers(keys[0]))).status_code == 503
        assert all(path != "/api/generate" for path, _ in fake.calls)


@pytest.mark.parametrize("tail", ["", "bad-json", '{"error":"PRIVATE body"}'])
async def test_partial_recovery(tmp_path, keys, tail):
    fake = Fake()
    fake.ending = None
    fake.fail = tail
    async with running(tmp_path, fake) as (_, client):
        result = await client.post(URL, json=dict(BODY, stream=True), headers=headers(keys[0]))
        assert '"error"' in result.text and "[DONE]" not in result.text and "PRIVATE" not in result.text
    async with running(tmp_path, fake) as (_, client):
        assert (await client.get("/health")).json()["recovery"]
        assert (await client.post(URL, json=BODY, headers=headers(keys[0]))).status_code == 503
        assert len([1 for path, _ in fake.calls if path == "/api/chat"]) == 1


async def submit(client, key, value):
    return await client.post(URL, headers=headers(key), json=dict(BODY, max_tokens=value))


async def test_fifo_and_revoke(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    async with running(tmp_path, fake) as (app, client):
        tasks = [asyncio.create_task(submit(client, keys[0], 1))]
        await asyncio.wait_for(fake.started.wait(), 2)
        for index in range(1, 4):
            tasks.append(asyncio.create_task(submit(client, keys[index], index + 1)))
            await asyncio.sleep(0.01)
        assert (await submit(client, keys[0], 10)).status_code == 429
        assert (await submit(client, keys[2], 10)).status_code == 429
        assert (await submit(client, keys[4], 10)).status_code == 503
        manage(tmp_path, "revoke", keys[2]["id"])
        fake.resume.set()
        assert [r.status_code for r in await asyncio.gather(*tasks)] == [200, 200, 401, 200]
        assert [d["options"]["num_predict"] for path, d in fake.calls if path == "/api/chat"] == [1, 2, 4]
        assert not app.state.scheduler.pending


async def test_timeouts(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    async with running(tmp_path, fake, wait=0.04, deadline=0.25) as (app, client):
        first = asyncio.create_task(submit(client, keys[0], 1))
        await asyncio.wait_for(fake.started.wait(), 2)
        assert (await submit(client, keys[1], 2)).status_code == 504
        assert (await first).status_code == 504
        assert app.state.runtime.recovery
        assert not app.state.scheduler.pending


async def test_disconnect(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    async with running(tmp_path, fake) as (app, client):
        async def direct(key, signal):
            scope = dict(type="http", method="POST", path=URL, query_string=b"",
                         headers=[(b"authorization", headers(key)["Authorization"].encode())])
            events = asyncio.Queue()
            events.put_nowait(dict(type="http.request", body=json.dumps(BODY).encode()))
            signal.append(events)
            async def send(event):
                pytest.fail("Response after disconnect")
            await app(scope, events.get, send)

        signals = []
        first = asyncio.create_task(direct(keys[0], signals))
        await asyncio.wait_for(fake.started.wait(), 2)
        second = asyncio.create_task(direct(keys[1], signals))
        await asyncio.sleep(0.02)
        signals[1].put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(second, 1)
        assert len(app.state.scheduler.pending) == 1
        signals[0].put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(first, 1)
        assert app.state.runtime.recovery
        assert not app.state.scheduler.pending


async def test_rotation(tmp_path):
    metrics = Metrics(tmp_path, 200)
    for i in range(100):
        metrics.record(dict(id=str(i), outcome="rejected"))
    paths = list(tmp_path.glob("*.jsonl"))
    assert len(paths) == 5
    assert all(p.stat().st_size <= 200 and p.stat().st_mode & 0o777 == 0o600 for p in paths)


async def test_active_revoke_and_log_failure(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    async with running(tmp_path, fake) as (app, client):
        first = asyncio.create_task(submit(client, keys[1], 1))
        await asyncio.wait_for(fake.started.wait(), 2)
        manage(tmp_path, "revoke", keys[1]["id"])
        app.state.metrics.limit = 1
        fake.resume.set()
        assert (await first).status_code == 200
        assert (await submit(client, keys[1], 2)).status_code == 401
        assert app.state.metrics.log_failures == 2
        assert not app.state.runtime.recovery


async def test_shutdown_and_queued_failure(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    async with running(tmp_path, fake) as (app, client):
        active = asyncio.create_task(submit(client, keys[0], 1))
        await asyncio.wait_for(fake.started.wait(), 2)
        queued = asyncio.create_task(submit(client, keys[1], 2))
        await asyncio.sleep(0.02)
        await app.state.scheduler.shutdown()
        assert active.cancelled()
        assert (await queued).status_code == 503
        assert (tmp_path / "inflight").exists()
        assert not app.state.scheduler.pending


async def test_recheck_at_dispatch(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    async with running(tmp_path, fake) as (app, client):
        active = asyncio.create_task(submit(client, keys[0], 1))
        await asyncio.wait_for(fake.started.wait(), 2)
        queued = asyncio.create_task(submit(client, keys[1], 2))
        await asyncio.sleep(0.02)
        fake.tags = []
        fake.resume.set()
        assert (await active).is_success
        assert (await queued).status_code == 503
        assert not app.state.runtime.recovery


async def test_unknown_finish_and_offline(tmp_path, keys):
    fake = Fake()
    fake.ending = {"done": True}
    async with running(tmp_path, fake) as (app, client):
        assert (await submit(client, keys[0], 1)).status_code == 503
        assert not app.state.runtime.recovery
        fake.fail = "/api/version"
        assert (await client.get("/health")).json()["reachable"] is False


async def test_simultaneous_duplicate_and_recovery_reject_waiter(tmp_path, keys):
    fake = Fake()
    fake.resume.clear()
    fake.ending = None
    async with running(tmp_path, fake) as (app, client):
        racers = [asyncio.create_task(submit(client, keys[0], i)) for i in (1, 2)]
        await asyncio.wait_for(fake.started.wait(), 2)
        queued = asyncio.create_task(submit(client, keys[1], 3))
        await asyncio.sleep(0.02)
        fake.resume.set()
        results = await asyncio.gather(*racers, queued)
        assert sorted(r.status_code for r in results) == [429, 503, 503]
        assert app.state.runtime.recovery
        assert not app.state.scheduler.pending
        assert sum(path == "/api/chat" for path, _ in fake.calls) == 1


async def test_bounded_stream_delivery(tmp_path, keys):
    fake = Fake()
    async with running(tmp_path, fake, deadline=0.1) as (app, client):
        scope = dict(type="http", method="POST", path=URL, query_string=b"",
                     headers=[(b"authorization", headers(keys[0])["Authorization"].encode())])
        incoming = asyncio.Queue()
        incoming.put_nowait(dict(type="http.request", body=json.dumps(dict(BODY, stream=True)).encode()))
        sent = []

        async def slow_send(event):
            sent.append(event)
            if len(sent) == 2:
                assert app.state.scheduler.active
                await asyncio.sleep(2)

        await asyncio.wait_for(app(scope, incoming.get, slow_send), 1)
        assert b"timeout" in sent[-1]["body"]
        assert app.state.runtime.recovery
        assert not app.state.scheduler.pending
