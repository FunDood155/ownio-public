"""Fixed-origin Ollama adapter. Only the scheduler may call run()."""

import asyncio
import json
import os
from time import monotonic, time

from playgrounds.terminal.ollama import JSON_LIMIT, OllamaClient, parse_object
from playgrounds.terminal.session import Model, Stats, remote_model

from .keys import Fault, atomic, sync_dir
from .schemas import MODELS


class Runtime:
    def __init__(self, client, root, approved=None):
        self.client = client
        self.marker = root / "inflight"
        self.recovery = os.path.lexists(self.marker)
        self.managed = None
        self.tags = MODELS
        self.approved = frozenset(MODELS if approved is None else approved)

    async def metadata(self, path, payload=None):
        async with asyncio.timeout(8):
            method = "POST" if payload else "GET"
            async with self.client.stream(method, path, json=payload) as response:
                response.raise_for_status()
                data = parse_object(await OllamaClient._body(response, JSON_LIMIT))
                if "error" in data:
                    raise Fault(503, "runtime_error")
                return data

    async def models(self, path):
        rows = (await self.metadata(path)).get("models")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise Fault(503, "invalid_catalog")
        if len(rows) > 256:
            raise Fault(503, "inventory_limit")
        models = [Model.from_api(row) for row in rows]
        if len({m.name for m in models}) != len(models):
            raise Fault(503, "ambiguous_catalog")
        return models

    async def catalog(self, *, approved_only=True):
        local = {m.name for m in await self.models("/api/tags") if not m.remote}
        return [name for name, tag in self.tags.items() if tag in local and (not approved_only or name in self.approved)]

    async def resident(self):
        models = await self.models("/api/ps")
        if not models:
            self.managed = None
            return None
        if len(models) != 1 or models[0].remote:
            raise Fault(503, "external_residency")
        return models[0].name

    async def eligible(self, model):
        if model not in await self.catalog():
            raise Fault(503, "model_unavailable")

    async def switch(self, tag):
        current = await self.resident()
        if current and current != self.managed:
            raise Fault(503, "external_residency")
        if current == tag:
            return
        if current:
            await self.transition(current, False)
        await self.transition(tag, True)

    async def transition(self, tag, load):
        payload = {"model": tag, "stream": False, "keep_alive": "5m" if load else 0}
        if load:
            payload["options"] = {"num_ctx": 4096}
        async with self.client.stream("POST", "/api/generate", json=payload) as response:
            response.raise_for_status()
            data = parse_object(await OllamaClient._body(response, 65536))
            if (data.get("done") is not True or "error" in data or remote_model(data)
                    or data.get("model", tag) != tag):
                raise Fault(503, "transition_failed")
        expected = tag if load else None
        for _ in range(6):
            if await self.resident() == expected:
                self.managed = expected
                return
            await asyncio.sleep(0.2)
        raise Fault(503, "residency_unverified")

    async def run(self, chat, record, reply, recheck):
        await self.eligible(chat.model)
        tag = self.tags[chat.model]
        info = await self.metadata("/api/show", {"model": tag})
        if remote_model(info):
            raise Fault(503, "remote_model")
        thinking = info.get("thinking", {})
        if not isinstance(thinking, dict) or not isinstance(info.get("capabilities", []), list):
            raise Fault(503, "invalid_metadata")
        values = thinking.get("values")
        if values is None:
            if "thinking" not in info.get("capabilities", []):
                raise Fault(400, "thinking_unsupported")
        elif not isinstance(values, list) or not any(value is chat.think for value in values):
            raise Fault(400, "thinking_unsupported")
        current = await self.resident()
        if current and current != self.managed:
            raise Fault(503, "external_residency")
        recheck()
        # A crash anywhere after this durable write must require operator review.
        try:
            atomic(self.marker, record["id"].encode())
        except OSError:
            self.recovery = True
            raise Fault(503, "state_unavailable") from None
        safe = False
        try:
            start = monotonic()
            await self.switch(tag)
            record["prepare_s"] = monotonic() - start
            safe = True
            if "artifact_digest" in record:
                # A resident tag can outlive a change to the installed artifact.
                loaded = (await self.metadata("/api/ps")).get("models")
                if (not isinstance(loaded, list) or len(loaded) != 1
                        or not isinstance(loaded[0], dict) or Model.from_api(loaded[0]).remote
                        or Model.from_api(loaded[0]).name != tag
                        or loaded[0].get("digest") not in (record["artifact_digest"], record["artifact_digest"][7:])):
                    raise Fault(503, "model_unavailable")
            recheck()
            payload = {
                "model": tag, "messages": [m.model_dump() for m in chat.messages],
                "stream": True, "think": chat.think, "keep_alive": "5m",
                "options": {"num_predict": chat.max_tokens, "num_ctx": 4096,
                            "temperature": chat.temperature},
            }
            safe = False
            start = monotonic()
            async with self.client.stream("POST", "/api/chat", json=payload) as response:
                response.raise_for_status()
                async for event in OllamaClient._events(response):
                    message = event.get("message", {})
                    if (remote_model(event) or event.get("model", tag) != tag
                            or type(event.get("done")) is not bool or not isinstance(message, dict)
                            or message.get("role", "assistant") != "assistant"
                            or (not event["done"] and "message" not in event)):
                        raise Fault(503, "invalid_event")
                    for field in ("thinking", "content"):
                        piece = message.get(field, "")
                        if not isinstance(piece, str):
                            raise Fault(503, "invalid_text")
                        if piece and (field == "content" or chat.think):
                            if field == "content":
                                record.setdefault("first_content_s", monotonic() - start)
                            await reply.text(field, piece)
                    if event["done"]:
                        safe = True
                        elapsed = monotonic() - start
                        stats = Stats.from_done(chat.model, event, elapsed, None)
                        record.update(inference_s=elapsed, load_ns=stats.load_ns,
                                      prompt_tokens=stats.input_tokens, completion_tokens=stats.output_tokens,
                                      input_tps=stats.rate(stats.input_tokens, stats.prompt_ns),
                                      output_tps=stats.rate(stats.output_tokens, stats.generation_ns))
                        if not stats.reason:
                            raise Fault(503, "unknown_finish")
                        await reply.finish(stats)
                        return
                raise Fault(503, "truncated_stream")
        finally:
            self.recovery = True
            if safe:
                try:
                    self.marker.unlink()
                    sync_dir(self.marker.parent)
                except OSError:
                    # Delivery may already be complete. Preserve the fail-closed state.
                    pass
                else:
                    self.recovery = False


def sse(data):
    return ("data: " + json.dumps(data, separators=(",", ":")) + "\n\n").encode()


class Completion:
    def __init__(self, chat, request_id, emit):
        self.chat = chat
        self.emit = emit
        self.base = dict(id="chatcmpl-" + request_id, model=chat.model, created=int(time()))
        self.started = False
        self.parts = {"content": []}
        self.size = 0

    async def chunk(self, delta, reason=None):
        choice = dict(index=0, delta=delta, finish_reason=reason)
        await self.emit(sse(dict(self.base, object="chat.completion.chunk", choices=[choice])))

    async def text(self, field, piece):
        self.size += len(piece.encode())
        if self.size > 256 * 1024:
            raise Fault(503, "output_limit")
        name = "content" if field == "content" else "reasoning_content"
        if self.chat.stream:
            if not self.started:
                await self.chunk({"role": "assistant"})
                self.started = True
            await self.chunk({name: piece})
        else:
            self.parts.setdefault(name, []).append(piece)

    async def finish(self, stats):
        usage = None
        if stats.input_tokens is not None and stats.output_tokens is not None:
            usage = dict(prompt_tokens=stats.input_tokens, completion_tokens=stats.output_tokens,
                         total_tokens=stats.input_tokens + stats.output_tokens)
        if self.chat.stream:
            if not self.started:
                await self.chunk({"role": "assistant"})
            await self.chunk({}, stats.reason)
            if self.chat.stream_options and self.chat.stream_options.include_usage:
                await self.emit(sse(dict(self.base, object="chat.completion.chunk", choices=[], usage=usage)))
            await self.emit(b"data: [DONE]\n\n", final=True)
        else:
            message = {name: "".join(parts) for name, parts in self.parts.items()}
            message["role"] = "assistant"
            choice = dict(index=0, message=message, finish_reason=stats.reason)
            await self.emit(dict(self.base, object="chat.completion", choices=[choice], usage=usage), final=True)
