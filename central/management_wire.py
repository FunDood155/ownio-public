"""V3 management extension. Separate from inference frames and old peers."""
from typing import Annotated, Literal
from pydantic import Field, TypeAdapter, model_validator
from gateway.schemas import Strict
from central.protocol import ID, Seq, Resources, MAX_FRAME, ProtocolError
from connector.management import Operation, Denied, decode, canonical

MANAGEMENT_PROTOCOL = "ownio.manage.v3"
UUIDText = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class Frame(Strict):
    session: ID


class Progress(Strict):
    id: UUIDText
    phase: Literal["draining", "executing"]
    completed_bytes: int | None = Field(default=None, ge=0, lt=2**50)
    total_bytes: int | None = Field(default=None, ge=0, lt=2**50)

    @model_validator(mode="after")
    def bounded_counts(self):
        if (self.completed_bytes is None) != (self.total_bytes is None):
            raise ValueError("Incomplete progress")
        if self.completed_bytes is not None and (
            self.phase != "executing" or self.completed_bytes > self.total_bytes
        ):
            raise ValueError("Invalid progress")
        return self


class Telemetry(Frame):
    type: Literal["management.telemetry"] = "management.telemetry"
    seq: Seq
    resources: Resources
    runtime: Literal["running","stopped","crashed","starting","conflict","external","uncertain","unknown"] = "unknown"
    idle: bool = False
    disk_free: int | None = Field(default=None, ge=0, lt=2**63)
    memory_available: int | None = Field(default=None, ge=0, lt=2**63)
    progress: Progress | None = None


class Deliver(Frame):
    type: Literal["management.deliver"] = "management.deliver"
    operation: dict

    def validated(self):
        try:
            op = Operation.parse(self.operation)
        except (Denied, ValueError, TypeError):
            raise ProtocolError("Invalid operation") from None
        if op.fence.session != self.session:
            raise ProtocolError("Wrong session")
        return op


class EmergencyDeliver(Frame):
    type: Literal["management.emergency_stop"] = "management.emergency_stop"
    operation: dict

    def validated(self):
        try:
            op=Operation.parse(self.operation)
            if op.fence.session!=self.session or op.operation!="runtime.stop":
                raise ValueError
            return op
        except (Denied, ValueError, TypeError):
            raise ProtocolError("Invalid emergency delivery") from None


class Reconcile(Frame):
    type: Literal["management.reconcile"] = "management.reconcile"
    operation: dict

    def validated(self):
        try:
            return Operation.parse(self.operation)
        except (Denied, ValueError, TypeError):
            raise ProtocolError("Invalid operation") from None


class AuthorityRequest(Frame):
    type: Literal["management.authority"] = "management.authority"
    id: UUIDText
    correlation: ID
    action: Literal["authorize", "claim", "reconcile"]


class AuthorityReply(Frame):
    type: Literal["management.authority_reply"] = "management.authority_reply"
    id: UUIDText
    correlation: ID
    allowed: bool


class Outcome(Frame):
    type: Literal["management.outcome"] = "management.outcome"
    id: UUIDText
    state: Literal["succeeded", "failed", "cancelled", "uncertain"]
    failure: Literal["offline", "deadline", "fenced", "not_authorized", "not_ready",
        "busy", "invalid_target", "runtime_error", "cancelled", "unknown_outcome",
        "verification_failed", "policy_denied"] | None = None
    evidence: Hash | None = None
    observed_digest: Digest | None = None


class Abort(Frame):
    type: Literal["management.abort"] = "management.abort"
    id: UUIDText


class RecoveryRequest(Frame):
    type: Literal["management.recovery"] = "management.recovery"
    id: UUIDText
    correlation: ID
    action: Literal["detect", "authorize", "claim", "validate", "failure", "resolve", "manual_resolve"]
    generation: int = Field(gt=0, lt=2**63)
    epoch: int = Field(gt=0, lt=2**63)
    suppression: Literal["opt_out", "intentional_shutdown", "emergency_stop", "revoked", "authorized_suppression"] | None = None
    outcome: Literal["restart_failed", "readiness_failed", "uncertain"] | None = None
    evidence: Hash | None = None
    observation: dict | None = None


class ManualResolve(Frame):
    type: Literal["management.manual_resolve"] = "management.manual_resolve"
    id: UUIDText


class SessionFence(Frame):
    type: Literal["management.fence"] = "management.fence"
    server: UUIDText
    account: UUIDText
    machine: UUIDText
    generation: int = Field(gt=0, lt=2**63)
    epoch: int = Field(gt=0, lt=2**63)


ConnectorFrames = TypeAdapter(Annotated[Telemetry | AuthorityRequest | Outcome | RecoveryRequest, Field(discriminator="type")])
CentralFrames = TypeAdapter(Annotated[Deliver | EmergencyDeliver | Reconcile | AuthorityReply | Abort | SessionFence | ManualResolve, Field(discriminator="type")])


def parse(raw, adapter):
    if not isinstance(raw, str) or len(raw.encode()) > MAX_FRAME:
        raise ProtocolError("Frame budget")
    try:
        value = decode(raw)
        return adapter.validate_python(value)
    except (ValueError, TypeError, RecursionError, KeyError, Denied):
        raise ProtocolError("Invalid management frame") from None


def encode(message):
    raw = canonical(message.model_dump()).decode()
    if len(raw.encode()) > MAX_FRAME:
        raise ProtocolError("Frame budget")
    return raw
