"""Strict version-1 wire messages. Both peers validate every frame."""

import asyncio
import logging
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, model_validator

from gateway.schemas import Chat, MODELS, Strict

VERSION = 1
FLEET_VERSION = 2
FLEET_SUBPROTOCOL = "ownio.v2"
MAX_MODELS = 20
HEARTBEAT_SECONDS = 10
OFFLINE_SECONDS = 30
MAX_FRAME = 65536
MAX_TEXT = 256 * 1024
MAX_EVENTS = 4096
MAX_JOBS = 4096
QUEUE_SIZE = 32
ModelID = Literal["qwen3.5-0.8b", "qwen3.5-2b", "qwen3.5-4b", "qwen3.5-9b"]
ID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Seq = Annotated[int, Field(ge=0, le=2**31 - 1)]
Count = Annotated[int, Field(ge=0, le=2**63 - 1)]
Seconds = Annotated[float, Field(ge=0, le=240)]
ErrorCode = Literal["thinking_unsupported", "model_unavailable", "external_residency",
                    "recovery_required", "runtime_unavailable", "timeout", "cancelled",
                    "output_limit", "unknown_finish", "internal_error",
                    "invalid_catalog", "ambiguous_catalog", "remote_model", "invalid_metadata",
               "transition_failed", "residency_unverified", "state_unavailable", "runtime_error",
               "invalid_event", "invalid_text", "truncated_stream", "inventory_limit"]

# The underlying library's debug/handshake logs may include Authorization.
WIRE_LOG = logging.getLogger("ownio.private_wire")
WIRE_LOG.disabled = True
WIRE_LOG.propagate = False

WS_OPTIONS = dict(max_size=MAX_FRAME, max_queue=8, write_limit=32768,
                  compression=None, open_timeout=5, close_timeout=2,
                  ping_interval=10, ping_timeout=10, logger=WIRE_LOG)


class ProtocolError(Exception):
    pass


class Message(Strict):
    v: Literal[1, 2] = VERSION
    session: ID


class Welcome(Message):
    type: Literal["welcome"] = "welcome"


class Hello(Message):
    type: Literal["hello"] = "hello"


class Inventory(Strict):
    reachable: bool = False
    ready: bool = False
    recovery: bool = False
    version: str | None = Field(default=None, max_length=64, pattern=r"^[0-9A-Za-z.+_-]+$")
    models: list[ModelID] | None = Field(default=None, max_length=MAX_MODELS)
    resident: list[ModelID] | None = Field(default=None, max_length=1)
    external: bool = False
    # Version 2 only: verified supported thinking values by exact public model.
    installed: list[ModelID] | None = Field(default=None, max_length=MAX_MODELS)
    approved: list[ModelID] | None = Field(default=None, max_length=MAX_MODELS)
    capabilities: dict[ModelID, list[bool]] | None = Field(default=None, max_length=MAX_MODELS)
    issue: Literal["inventory_invalid", "inventory_limit", "metadata_unavailable"] | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.models is not None and len(set(self.models)) != len(self.models):
            raise ValueError
        for values in (self.installed, self.approved):
            if values is not None and len(values) != len(set(values)):
                raise ValueError
            if values is not None and not set(self.models or []).issubset(values):
                raise ValueError
        if self.capabilities is not None:
            if set(self.capabilities) != set(self.models or []) or any(
                not values or len(values) > 2 or len(values) != len(set(values))
                for values in self.capabilities.values()
            ):
                raise ValueError
        if self.issue and self.ready:
            raise ValueError
        if self.ready and (not self.reachable or not self.models or self.recovery or self.external):
            raise ValueError
        return self


Percent = Annotated[float, Field(ge=0, le=100)]
Age = Annotated[float, Field(ge=0, le=86400)]


class Resources(Strict):
    sampled_at: Count
    age_s: Age
    os: Literal["Windows", "Linux", "Other"]
    cpu_percent: Percent | None = None
    cpu_count: Annotated[int, Field(ge=1, le=4096)] | None = None
    ram_total: Count | None = None
    ram_used: Count | None = None
    disk_total: Count | None = None
    disk_used: Count | None = None
    uptime_s: Count | None = None
    gpu_percent: Percent | None = None
    gpu_memory_total: Count | None = None
    gpu_memory_used: Count | None = None
    gpu_temperature_c: Annotated[float, Field(ge=-50, le=200)] | None = None

    @model_validator(mode="after")
    def consistent(self):
        for total, used in ((self.ram_total, self.ram_used), (self.disk_total, self.disk_used),
                            (self.gpu_memory_total, self.gpu_memory_used)):
            if used is not None and (total is None or used > total):
                raise ValueError
        return self


class Heartbeat(Message):
    type: Literal["heartbeat"] = "heartbeat"
    seq: Seq
    busy: bool
    inventory: Inventory
    inventory_age_s: Age | None = None
    resources: Resources | None = None
    job: ID | None = None
    phase: Literal["preparing", "generating"] | None = None


class Pong(Message):
    type: Literal["pong"] = "pong"
    seq: Seq


class Job(Message):
    type: Literal["job"] = "job"
    job: ID
    ordinal: Annotated[int, Field(ge=1, le=MAX_JOBS)]
    chat: Chat

    @model_validator(mode="after")
    def known_model(self):
        if self.chat.model not in MODELS:
            raise ValueError
        return self


class Cancel(Message):
    type: Literal["cancel"] = "cancel"
    job: ID


class Result(Message):
    job: ID
    seq: Seq


class Ack(Result):
    type: Literal["ack"] = "ack"


class Text(Result):
    type: Literal["text"] = "text"
    field: Literal["thinking", "content"]
    text: str = Field(min_length=1, max_length=8192)


class Measurement(Strict):
    reason: Literal["stop", "length"]
    input_tokens: Count | None
    output_tokens: Count | None
    total_ns: Count | None
    load_ns: Count | None
    prompt_ns: Count | None
    generation_ns: Count | None
    wall_seconds: Seconds
    prepare_s: Seconds | None = None
    first_content_s: Seconds | None = None


class Terminal(Result):
    type: Literal["terminal"] = "terminal"
    safe: bool
    stats: Measurement | None = None
    error: ErrorCode | None = None

    @model_validator(mode="after")
    def consistent(self):
        if (self.stats is None) == (self.error is None) or (self.stats and not self.safe):
            raise ValueError
        return self


Wire = TypeAdapter(Annotated[Welcome | Hello | Heartbeat | Pong | Job | Cancel |
                             Ack | Text | Terminal, Field(discriminator="type")])


def wire_version(ws):
    return FLEET_VERSION if getattr(ws, "subprotocol", None) == FLEET_SUBPROTOCOL else VERSION


async def receive(ws):
    raw = await ws.recv()
    if not isinstance(raw, str) or len(raw.encode()) > MAX_FRAME:
        raise ProtocolError("Invalid frame")
    try:
        # A protocol version is required on the wire, even though constructors default it.
        import json
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result
        value = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != wire_version(ws):
            raise ValueError
        message = Wire.validate_python(value)
        if isinstance(message, Heartbeat):
            if wire_version(ws) == VERSION:
                if (any(k in value for k in ("inventory_age_s", "resources", "job", "phase"))
                        or any(k in value["inventory"] for k in ("capabilities", "installed", "approved", "issue"))):
                    raise ValueError
            elif (message.inventory_age_s is None or message.busy != (message.job is not None and message.phase is not None)
                  or (not message.busy and (message.job is not None or message.phase is not None))
                  or (message.inventory.ready and (message.inventory.capabilities is None or message.inventory.installed is None
                       or message.inventory.approved is None))):
                raise ValueError
        return message
    except (ValueError, RecursionError):
        raise ProtocolError("Invalid message") from None


async def send(ws, message, lock):
    # Exclude unset Chat defaults so null stream_options never becomes explicit.
    raw = message.model_dump_json(exclude_unset=True)
    # Constructors default type and v, so place them explicitly on the wire.
    import json
    data = json.loads(raw)
    data.update(v=wire_version(ws), type=message.type)
    raw = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(raw.encode()) > MAX_FRAME:
        raise ProtocolError("Frame budget exceeded")
    async with asyncio.timeout(5):
        async with lock:
            await ws.send(raw)
