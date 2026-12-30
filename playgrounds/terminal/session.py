"""Model lifecycle, in-memory chat history and inference limits."""

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Iterator, Literal

from .ollama import JsonObject, OllamaClient, OllamaError

SUGGESTED_MODEL = "qwen3.5:4b-q4_K_M"
CONTEXT = 4096
PROMPT_BYTES = 4096
HISTORY_BYTES = 8192
MAX_MESSAGES = 20
TEMPLATE_RESERVE = 256
MESSAGE_RESERVE = 32
KeepAlive = Literal[0, "1m", "5m"]
Message = dict[str, str]
OnText = Callable[[str, str], None]


class PlaygroundError(Exception):
    """A user-facing session or settings error."""


def nonnegative_int(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def remote_model(data: JsonObject) -> bool:
    return bool(data.get("remote_host") or data.get("remote_model"))


@dataclass(frozen=True)
class Model:
    name: str
    size: int | None
    context: int | None
    expires_at: str | None
    remote: bool

    @classmethod
    def from_api(cls, data: JsonObject) -> "Model":
        name = data.get("name") or data.get("model")
        if not isinstance(name, str) or not name or not name.isprintable() or any(
            char.isspace() for char in name
        ):
            raise OllamaError("Ollama returned a malformed model name.")
        expiry = data.get("expires_at")
        tag = name.rsplit(":", 1)[-1].lower()
        return cls(
            name=name,
            size=nonnegative_int(data.get("size")),
            context=nonnegative_int(data.get("context_length")),
            expires_at=expiry if isinstance(expiry, str) else None,
            remote=remote_model(data) or tag == "cloud" or tag.endswith("-cloud"),
        )


@dataclass
class Settings:
    thinking: bool = False
    output: int = 512
    keep_alive: KeepAlive = "5m"

    def apply(self, name: str, value: str) -> None:
        if name == "think" and value in ("on", "off"):
            self.thinking = value == "on"
        elif name == "output" and value.isascii() and value.isdecimal() and len(value) <= 4:
            amount = int(value)
            if not 1 <= amount <= 1024:
                raise PlaygroundError("Output must be between 1 and 1024 tokens.")
            self.output = amount
        elif name == "keep-alive" and value in ("0", "1m", "5m"):
            self.keep_alive = {"0": 0, "1m": "1m", "5m": "5m"}[value]
        else:
            raise PlaygroundError("Use think on|off, output 1–1024, or keep-alive 0|1m|5m.")

    def options(self) -> dict[str, int]:
        return {"num_ctx": CONTEXT, "num_predict": self.output}


@dataclass(frozen=True)
class Stats:
    model: str
    wall_seconds: float
    first_content_seconds: float | None
    total_ns: int | None
    load_ns: int | None
    input_tokens: int | None
    output_tokens: int | None
    prompt_ns: int | None
    generation_ns: int | None
    reason: str | None

    @classmethod
    def from_done(
        cls, model: str, data: JsonObject, wall: float, first: float | None
    ) -> "Stats":
        reason = data.get("done_reason")
        return cls(
            model, wall, first,
            nonnegative_int(data.get("total_duration")),
            nonnegative_int(data.get("load_duration")),
            nonnegative_int(data.get("prompt_eval_count")),
            nonnegative_int(data.get("eval_count")),
            nonnegative_int(data.get("prompt_eval_duration")),
            nonnegative_int(data.get("eval_duration")),
            reason if reason in ("stop", "length") else None,
        )

    @staticmethod
    def rate(count: int | None, duration_ns: int | None) -> float | None:
        if count is None or not duration_ns:
            return None
        return count / (duration_ns / 1e9)


@dataclass
class Session:
    client: OllamaClient
    settings: Settings = field(default_factory=Settings)
    version: str | None = field(default=None, init=False)
    installed: list[Model] | None = field(default=None, init=False)
    selected: str | None = field(default=None, init=False)
    history: list[Message] = field(default_factory=list, init=False)
    stats: Stats | None = field(default=None, init=False)
    uncertain: bool = field(default=False, init=False)
    used_model: str | None = field(default=None, init=False)
    started_model: str | None = field(default=None, init=False)

    async def refresh(self) -> None:
        self.version = None
        self.installed = None
        self.version = await self.client.version()
        await self._catalog()
        if self.selected is None:
            for model in self.installed or []:
                if model.name == SUGGESTED_MODEL and not model.remote:
                    self.selected = model.name
                    break

    async def _catalog(self) -> list[Model]:
        self.installed = None
        models = [Model.from_api(data) for data in await self.client.models()]
        self.installed = models
        return models

    async def residents(self) -> list[Model]:
        return [Model.from_api(data) for data in await self.client.models(resident=True)]

    def clear(self) -> None:
        self.history.clear()

    def _require_ready(self) -> None:
        if self.uncertain:
            raise PlaygroundError(
                "Ollama may still be working. Use /status to inspect residency, then exit. "
                "Confirm pending work has settled before opening a new session."
            )
        if self.version is None:
            raise PlaygroundError("Try /refresh to connect to Ollama first.")

    async def _installed_model(self, name: str | None) -> Model:
        if name is None:
            raise PlaygroundError("Choose an installed model with /models first.")
        for model in await self._catalog():
            if model.name == name:
                if model.remote:
                    raise PlaygroundError("Cloud model entries cannot be used in the playground.")
                return model
        raise PlaygroundError("This model is no longer installed. Use /models to choose another.")

    async def _inspect_model(self, model: Model) -> JsonObject:
        details = await self.client.show(model.name)
        if remote_model(details):
            raise PlaygroundError("Cloud model entries cannot be used in the playground.")
        return details

    async def _available_residency(self, name: str) -> list[Model]:
        resident = await self.residents()
        others = [model.name for model in resident if model.name != name]
        if others:
            raise PlaygroundError(
                "Other models are resident (" + ", ".join(others) + "). "
                "Wait for expiry or explicitly select a model with /unload. "
                "Coordinate with any other Ollama clients."
            )
        return resident

    @contextmanager
    def _mutation(self) -> Iterator[None]:
        try:
            yield
        except asyncio.CancelledError:
            self.uncertain = True
            raise
        except OllamaError as error:
            self.uncertain = error.uncertain
            raise

    async def switch(self, name: str) -> str | None:
        self._require_ready()
        if name == self.selected:
            return None
        target = await self._installed_model(name)
        await self._inspect_model(target)
        unloaded = None
        if self.used_model is not None and self.used_model != name:
            previous = self.used_model
            if await self.unload(previous):
                unloaded = previous
        self.selected = name
        self.clear()
        return unloaded

    async def _verify_residency(self, name: str, loaded: bool) -> None:
        # Ollama may complete an unload asynchronously. Poll only the read-only list.
        try:
            async with asyncio.timeout(8):
                for attempt in range(5):
                    residents = await self.residents()
                    if any(model.name == name for model in residents) == loaded:
                        return
                    if attempt < 4:
                        await asyncio.sleep(0.2)
        except (OllamaError, TimeoutError):
            raise OllamaError("Could not verify model residency with /api/ps.", uncertain=True) from None
        state = "load" if loaded else "unload"
        raise OllamaError(f"Could not verify the {state} with /api/ps.", uncertain=True)

    def _mark_used(self, name: str, *, was_resident: bool) -> None:
        self.used_model = name
        if not was_resident:
            self.started_model = name

    async def load(self) -> Model:
        self._require_ready()
        if self.settings.keep_alive == 0:
            raise PlaygroundError("Set keep-alive to 1m or 5m before using /load.")
        model = await self._installed_model(self.selected)
        await self._inspect_model(model)
        residents = await self._available_residency(model.name)
        with self._mutation():
            await self.client.residency({
                "model": model.name,
                "stream": False,
                "keep_alive": self.settings.keep_alive,
                "options": {"num_ctx": CONTEXT},
            })
            await self._verify_residency(model.name, loaded=True)
        self._mark_used(model.name, was_resident=bool(residents))
        return model

    async def unload(self, name: str) -> bool:
        self._require_ready()
        resident = next((model for model in await self.residents() if model.name == name), None)
        if resident is not None:
            model = await self._installed_model(name)
            if resident.remote:
                raise PlaygroundError("Cloud model entries cannot be used in the playground.")
            await self._inspect_model(model)
            with self._mutation():
                await self.client.residency({"model": name, "stream": False, "keep_alive": 0})
                await self._verify_residency(name, loaded=False)
        if self.used_model == name:
            self.used_model = None
        if self.started_model == name:
            self.started_model = None
        return resident is not None

    def _request_messages(self, prompt: str) -> list[Message]:
        if not prompt.strip():
            raise PlaygroundError("Enter a prompt with some text.")
        try:
            prompt_bytes = len(prompt.encode("utf-8"))
        except UnicodeError:
            raise PlaygroundError("The prompt is not valid UTF-8 text.") from None
        if prompt_bytes > PROMPT_BYTES:
            raise PlaygroundError("Prompt exceeds 4 KiB. Shorten it and try again.")
        if len(self.history) + 2 > MAX_MESSAGES:
            raise PlaygroundError("History is full (20 messages). Use /clear to start again.")
        messages = [*self.history, {"role": "user", "content": prompt}]
        content_bytes = sum(len(message["content"].encode("utf-8")) for message in messages)
        # Conservative byte-based estimate with separate template and output reserves.
        estimate = content_bytes + TEMPLATE_RESERVE + MESSAGE_RESERVE * (len(messages) + 1)
        if content_bytes > HISTORY_BYTES or estimate + self.settings.output > CONTEXT:
            raise PlaygroundError(
                "Prompt and history exceed the estimated context budget. "
                "Shorten the prompt or use /clear."
            )
        return messages

    def _thinking_option(self, details: JsonObject) -> dict[str, bool]:
        requested = self.settings.thinking
        thinking = details.get("thinking")
        values = thinking.get("values") if isinstance(thinking, dict) else None
        if isinstance(values, list):
            if any(value is requested for value in values):
                return {"think": requested}
            raise PlaygroundError(
                "This model does not support the selected thinking setting. "
                "Toggle it with /settings or choose another model."
            )
        capabilities = details.get("capabilities")
        if isinstance(capabilities, list):
            if "thinking" in capabilities:
                return {"think": requested}
            if not requested:
                return {}
        raise PlaygroundError(
            "Ollama did not confirm support for the selected thinking setting. "
            "Check /settings or select a model with reported capabilities."
        )

    async def chat(self, prompt: str, on_text: OnText) -> str | None:
        self._require_ready()
        messages = self._request_messages(prompt)
        model = await self._installed_model(self.selected)
        details = await self._inspect_model(model)
        payload = {
            "model": model.name,
            "messages": messages,
            "stream": True,
            "keep_alive": self.settings.keep_alive,
            "options": self.settings.options(),
            **self._thinking_option(details),
        }
        residents = await self._available_residency(model.name)
        with self._mutation():
            answer, stats = await self._read_chat(model.name, payload, on_text)
        self._mark_used(model.name, was_resident=bool(residents))
        if self.settings.keep_alive == 0:
            self.started_model = None
        self.stats = stats
        if not answer.strip():
            return "Ollama completed without answer text. This turn was not added to history."
        turn = [*messages, {"role": "assistant", "content": answer}]
        if sum(len(message["content"].encode("utf-8")) for message in turn) > HISTORY_BYTES:
            return "This completed turn exceeded the history limit. Earlier history was retained."
        self.history = turn
        return None

    async def _read_chat(
        self, model: str, payload: JsonObject, on_text: OnText
    ) -> tuple[str, Stats]:
        answer: list[str] = []
        first_content = None
        started = monotonic()
        async with self.client.chat(payload) as events:
            async for event in events:
                message = event.get("message", {})
                done = event.get("done")
                if remote_model(event):
                    raise OllamaError("Ollama reported a remote response.", uncertain=True)
                if (
                    not isinstance(message, dict)
                    or type(done) is not bool
                    or (not done and "message" not in event)
                    or message.get("role", "assistant") != "assistant"
                ):
                    raise OllamaError("Ollama returned a malformed chat event.", uncertain=True)
                for kind in ("thinking", "content"):
                    piece = message.get(kind, "")
                    if not isinstance(piece, str) or any(
                        0xD800 <= ord(char) <= 0xDFFF for char in piece
                    ):
                        raise OllamaError("Ollama returned malformed chat text.", uncertain=True)
                    if not piece:
                        continue
                    if kind == "content":
                        if first_content is None:
                            first_content = monotonic() - started
                        answer.append(piece)
                    if kind == "content" or self.settings.thinking:
                        on_text(kind, piece)
                if done:
                    stats = Stats.from_done(model, event, monotonic() - started, first_content)
                    return "".join(answer), stats
        raise OllamaError("Ollama's chat stream ended before its final event.", uncertain=True)
