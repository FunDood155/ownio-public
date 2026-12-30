"""Private bounded fleet configuration; old listener and credential files remain intact."""
import os

from gateway.schemas import Strict
from gateway.state import atomic, read_private
from pydantic import Field

DEFAULT_SERVERS = 4
MAX_SERVERS = 16
MAX_WAITING = 32
MAX_MODELS = 20


class Limits(Strict):
    servers: int = Field(default=DEFAULT_SERVERS, ge=1, le=MAX_SERVERS)
    waiting: int = Field(default=3, ge=0, le=MAX_WAITING)
    models_per_server: int = Field(default=MAX_MODELS, ge=1, le=MAX_MODELS)


def load_limits(root):
    path = root / "fleet.json"
    return Limits.model_validate_json(read_private(path, 2048)) if os.path.lexists(path) else Limits()


def save_limits(root, limits):
    atomic(root / "fleet.json", limits.model_dump_json().encode())
