import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .keys import Fault

MODELS = {
    "qwen3.5-0.8b": "qwen3.5:0.8b-q8_0",
    "qwen3.5-2b": "qwen3.5:2b-q4_K_M",
    "qwen3.5-4b": "qwen3.5:4b-q4_K_M",
    "qwen3.5-9b": "qwen3.5:9b-q4_K_M",
}


def strict_json(data):
    """Reject ambiguous object members and non-JSON constants before validation."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON member")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("invalid JSON constant")

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid_constant)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Message(Strict):
    role: Literal["system", "user", "assistant"]
    content: str


class StreamOptions(Strict):
    include_usage: bool


class Chat(Strict):
    model: str = Field(min_length=1, max_length=128)
    messages: list[Message] = Field(min_length=1, max_length=20)
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float = Field(default=0.7, ge=0, le=2)
    max_tokens: int = Field(default=512, ge=1, le=1024)
    think: bool = False

    @model_validator(mode="after")
    def validate_chat(self):
        if "stream_options" in self.model_fields_set and (not self.stream or not self.stream_options):
            raise ValueError
        total = 0
        for index, message in enumerate(self.messages):
            size = len(message.content.encode())
            if size > 4096 or not message.content.strip() or (index and message.role == "system"):
                raise ValueError
            total += size
        if self.messages[-1].role != "user" or total > 8192:
            raise ValueError
        if total + 256 + 32 * (len(self.messages) + 1) + self.max_tokens > 4096:
            raise ValueError
        return self


def envelope(error: Fault):
    category = "server_error" if error.status >= 500 else "invalid_request_error"
    return {"error": {"message": error.code.replace("_", " "), "type": category,
                      "code": error.code, "param": None}}
