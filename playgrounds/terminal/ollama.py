"""Bounded transport for Ollama's local native API."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from typing import Any

import httpx

ORIGIN = "http://127.0.0.1:11434"
TOTAL_SECONDS = 180
JSON_LIMIT = 8 * 1024 * 1024
STREAM_LIMIT = 2 * 1024 * 1024
LINE_LIMIT = 256 * 1024
JsonObject = dict[str, Any]


class OllamaError(Exception):
    """Safe terminal message with an indication of delivery uncertainty."""

    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message)
        self.uncertain = uncertain


def parse_object(data: bytes) -> JsonObject:
    try:
        value = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise OllamaError("Ollama returned malformed JSON.", uncertain=True) from None
    if not isinstance(value, dict):
        raise OllamaError("Ollama returned an unexpected JSON value.", uncertain=True)
    return value


def server_error(detail: object, status: int | None = None) -> OllamaError:
    """Classify server text without copying it into output."""
    description = detail.lower() if isinstance(detail, str) else ""
    prefix = f"Ollama HTTP {status}" if status is not None else "Ollama error"
    if "memory" in description or "allocation" in description:
        hint = "insufficient memory or allocation failure. Try a smaller resident workload."
    elif status in (429, 503) or any(
        word in description for word in ("overloaded", "queue full", "busy")
    ):
        hint = "the runtime is busy or unavailable. Check Ollama before trying again."
    elif status == 404 or ("model" in description and "not found" in description):
        hint = "model or endpoint unavailable. Refresh the installed model list."
    elif any(word in description for word in ("think", "unsupported", "does not support")):
        hint = "the model or runtime rejected a setting. Check /settings and model support."
    elif "context" in description:
        hint = "context rejected. Shorten the prompt or use /clear."
    else:
        hint = "request rejected. Check the local Ollama runtime and model."
    return OllamaError(f"{prefix} — {hint}", uncertain=status is not None and status >= 500)


class OllamaClient:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        total_seconds: float = TOTAL_SECONDS,
    ):
        self._transport = transport
        self._total_seconds = total_seconds

    @asynccontextmanager
    async def _request(
        self, method: str, path: str, payload: JsonObject | None = None
    ) -> AsyncIterator[httpx.Response]:
        try:
            deadline = self._total_seconds
            if path not in ("/api/generate", "/api/chat"):
                deadline = min(deadline, 10)
            async with asyncio.timeout(deadline):
                async with httpx.AsyncClient(
                    base_url=ORIGIN,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(connect=5, read=60, write=10, pool=5),
                    transport=self._transport,
                ) as client:
                    async with client.stream(method, path, json=payload) as response:
                        if not response.is_success:
                            try:
                                error = await self._body(response, LINE_LIMIT)
                                detail = parse_object(error).get("error")
                            except OllamaError:
                                detail = None
                            raise server_error(detail, response.status_code)
                        yield response
        except (TimeoutError, httpx.TimeoutException) as error:
            raise OllamaError(
                "Ollama request timed out.",
                uncertain=not isinstance(error, (httpx.ConnectTimeout, httpx.PoolTimeout)),
            ) from None
        except httpx.ConnectError:
            raise OllamaError("Ollama is offline or unreachable at 127.0.0.1:11434.") from None
        except httpx.RequestError:
            raise OllamaError("The connection to Ollama failed mid-request.", uncertain=True) from None

    @staticmethod
    async def _body(response: httpx.Response, limit: int) -> bytes:
        body = bytearray()
        async for piece in response.aiter_bytes():
            body.extend(piece)
            if len(body) > limit:
                raise OllamaError("Ollama's response exceeded the size limit.", uncertain=True)
        return bytes(body)

    async def _json(
        self, method: str, path: str, payload: JsonObject | None = None
    ) -> JsonObject:
        async with self._request(method, path, payload) as response:
            data = parse_object(await self._body(response, JSON_LIMIT))
            if "error" in data:
                raise server_error(data["error"])
            return data

    async def version(self) -> str:
        version = (await self._json("GET", "/api/version")).get("version")
        if not isinstance(version, str) or not version.strip():
            raise OllamaError("Ollama did not provide a runtime version.")
        return version

    async def models(self, *, resident: bool = False) -> list[JsonObject]:
        path = "/api/ps" if resident else "/api/tags"
        models = (await self._json("GET", path)).get("models")
        if models is None:
            raise OllamaError("Ollama did not provide a model list.")
        if not isinstance(models, list) or not all(isinstance(item, dict) for item in models):
            raise OllamaError("Ollama returned a malformed model list.")
        return models

    async def show(self, model: str) -> JsonObject:
        return await self._json("POST", "/api/show", {"model": model})

    async def residency(self, payload: JsonObject) -> None:
        data = await self._json("POST", "/api/generate", payload)
        if data.get("done") is not True:
            raise OllamaError("Ollama did not confirm the model operation.", uncertain=True)

    @asynccontextmanager
    async def chat(self, payload: JsonObject) -> AsyncIterator[AsyncIterator[JsonObject]]:
        # Keep the stream and its iterator inside the deadline until the caller sees done.
        async with self._request("POST", "/api/chat", payload) as response:
            async with aclosing(self._events(response)) as events:
                yield events

    @staticmethod
    async def _events(response: httpx.Response) -> AsyncIterator[JsonObject]:
        pending = b""
        received = 0
        async for piece in response.aiter_bytes():
            received += len(piece)
            if received > STREAM_LIMIT:
                raise OllamaError("Ollama's stream exceeded the size limit.", uncertain=True)
            *lines, pending = (pending + piece).split(b"\n")
            if len(pending) > LINE_LIMIT:
                raise OllamaError("An Ollama stream line exceeded the size limit.", uncertain=True)
            for line in lines:
                if len(line) > LINE_LIMIT:
                    raise OllamaError("An Ollama stream line exceeded the size limit.", uncertain=True)
                if line.strip():
                    event = parse_object(line)
                    if "error" in event:
                        raise server_error(event["error"])
                    yield event
        if pending.strip():
            event = parse_object(pending)
            if "error" in event:
                raise server_error(event["error"])
            yield event
