"""Authoritative multi-Connector sessions, routing and remote runtime adapter."""

import asyncio
import hmac
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from time import monotonic
from uuid import uuid4

from websockets.asyncio.server import serve, ServerConnection
from websockets.asyncio.connection import Connection
from websockets.exceptions import ConnectionClosed

from gateway.keys import Fault, authorize, credential, lock, read_keys
from .recovery import Recovery
from .limits import MAX_SERVERS, MAX_MODELS
from .scheduler import FleetScheduler
from gateway.schemas import MODELS
from playgrounds.terminal.session import Stats

from .protocol import (Ack, Cancel, Heartbeat, Hello, Job, Pong, ProtocolError, Terminal,
                       Text, Welcome, MAX_EVENTS, MAX_JOBS, MAX_TEXT, OFFLINE_SECONDS,
                       QUEUE_SIZE, WS_OPTIONS, receive, send, wire_version, FLEET_SUBPROTOCOL)


@dataclass
class Pending:
    id: str
    messages: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))
    seq: int = 0
    size: int = 0
    terminal: bool = False


@dataclass
class Session:
    ws: object
    digest: str
    key_id: str
    label: str
    id: str = field(default_factory=lambda: uuid4().hex)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    heartbeat: Heartbeat | None = None
    heartbeat_at: float = field(default_factory=monotonic)
    heartbeat_utc: str | None = None
    ordinal: int = 0
    pending: Pending | None = None
    assigned: int = 0
    approved: list[str] | None = None
    active_model: str | None = None


class Hub:
    def __init__(self, root, host, port, tls, *, offline=OFFLINE_SECONDS,
                 max_servers=None, models_per_server=MAX_MODELS, account_only=False):
        if tls is None and not account_only:
            raise ValueError("TLS required")
        self.account_only = account_only
        self.root = root
        self.host, self.port, self.tls = host, port, tls
        self.offline = offline
        # Direct Phase 03 callers retain their single-server state semantics.
        # Production launcher always supplies the explicit configured fleet limit.
        self.legacy = max_servers is None
        self.max_servers = 1 if self.legacy else max_servers
        if not 1 <= self.max_servers <= MAX_SERVERS or not 1 <= models_per_server <= MAX_MODELS:
            raise ValueError("Invalid fleet limits")
        self.models_per_server = models_per_server
        self.ledger = Recovery(root, legacy=self.legacy)
        self.marker = self.ledger.global_marker
        self.sessions = {}
        self.last = {}
        self.reserved = {}
        self.order = 0
        self.assignments = {}
        self.server = None
        self.closing = False
        self.changed = lambda: None

    @property
    def current(self):
        return next(iter(self.sessions.values()), None)

    @property
    def recovery(self):
        return bool(self.ledger.global_block or self.ledger.blocked or any(
            s.heartbeat and s.heartbeat.inventory.recovery for s in self.sessions.values()))

    def scheduler(self, **limits):
        return FleetScheduler(self, **limits)

    @staticmethod
    def select_protocol(ws, offered):
        if not offered:
            return None  # Explicit, strict Phase 03 v1 compatibility.
        if FLEET_SUBPROTOCOL in offered:
            return FLEET_SUBPROTOCOL
        raise ProtocolError("Unsupported WebSocket protocol")

    async def __aenter__(self):
        if self.account_only:
            if not getattr(getattr(self,"control",None),"account_only",False):
                raise ValueError("V3 account authority required")
            return self
        self.ledger.load()
        maximum = self.max_servers + 8

        class BoundedConnection(ServerConnection):
            def connection_made(self, transport):
                if len(self.server.handler_tasks) >= maximum:
                    # Initialize base transport bookkeeping but don't create a WS handler.
                    Connection.connection_made(self, transport)
                    transport.abort()
                    return
                super().connection_made(transport)
        self.server = await serve(self.handler, self.host, self.port, ssl=self.tls,
                                  process_request=self.handshake, subprotocols=getattr(self,"protocols",[getattr(self,"protocol",FLEET_SUBPROTOCOL)]),
                                  select_subprotocol=self.select_protocol, create_connection=BoundedConnection,
                                  backlog=32, ssl_handshake_timeout=5, ssl_shutdown_timeout=2, **WS_OPTIONS)
        return self

    async def __aexit__(self, *_):
        self.closing = True
        if self.server is None:
            return
        self.server.close()
        async with asyncio.timeout(8):
            await self.server.wait_closed()

    def server_key(self, request):
        if self.account_only:
            raise Fault(503,"integration_pending")
        if request.path != "/connector" or request.headers.get_all("Origin"):
            raise Fault(403, "invalid_endpoint")
        headers = request.headers.get_all("Authorization")
        if len(headers) != 1:
            raise Fault(401, "invalid_key")
        digest = credential(headers[0], "server")
        key = authorize(self.root, digest, "server")
        if getattr(self, "control", None):
            self.control.server(key)
        return digest, key

    async def handshake(self, ws, request):
        try:
            _, key = self.server_key(request)
            if self.closing:
                return ws.respond(HTTPStatus.SERVICE_UNAVAILABLE, "Central stopping")
            if key.id in self.sessions:
                return ws.respond(HTTPStatus.CONFLICT, "Connector already connected")
            if len(self.sessions) >= self.max_servers:
                return ws.respond(HTTPStatus.SERVICE_UNAVAILABLE, "Server capacity reached")
            offered = request.headers.get_all("Sec-WebSocket-Protocol")
            if offered and FLEET_SUBPROTOCOL not in ",".join(offered).replace(" ", "").split(","):
                return ws.respond(HTTPStatus.BAD_REQUEST, "Unsupported protocol")
            with lock(self.root, "keys.lock", exclusive=False):
                if sum(k.revoked is None for k in read_keys(self.root, "server")) > self.max_servers:
                    return ws.respond(HTTPStatus.SERVICE_UNAVAILABLE, "Enrollment limit exceeded")
        except Fault as error:
            return ws.respond(HTTPStatus(error.status), "Connector access denied")
        except (OSError, ValueError):
            return ws.respond(HTTPStatus.SERVICE_UNAVAILABLE, "Registry unavailable")
        return None

    def reauthorize(self, session):
        key = authorize(self.root, session.digest, "server")
        if key.id != session.key_id:
            raise Fault(401, "invalid_key")
        session.approved = self.control.server(key) if getattr(self, "control", None) else key.models
        return key

    async def handler(self, ws):
        session = None
        try:
            digest, key = self.server_key(ws.request)
            if self.closing or key.id in self.sessions or len(self.sessions) >= self.max_servers:
                raise ProtocolError("Duplicate or excess session")
            session = Session(ws, digest, key.id, key.label, approved=key.models,
                              assigned=self.assignments.get(key.id, 0))
            self.sessions[key.id] = session
            await send(ws, Welcome(session=session.id), session.send_lock)
            async with asyncio.timeout(5):
                hello = await receive(ws)
                if not isinstance(hello, Hello) or hello.session != session.id:
                    raise ProtocolError("Invalid hello")
            print("Connector authenticated.", flush=True)
            while True:
                self.reauthorize(session)
                remaining = self.offline - (monotonic() - session.heartbeat_at)
                if remaining <= 0:
                    raise ProtocolError("Heartbeat expired")
                try:
                    async with asyncio.timeout(min(remaining, 0.5)):
                        message = await receive(ws)
                except TimeoutError:
                    continue
                self.reauthorize(session)
                if message.session != session.id:
                    raise ProtocolError("Stale session")
                if isinstance(message, Heartbeat):
                    expected = session.heartbeat.seq + 1 if session.heartbeat else 0
                    if message.seq != expected:
                        raise ProtocolError("Heartbeat sequence")
                    if message.busy and (session.pending is None or
                            (wire_version(ws) == 2 and message.job != session.pending.id)):
                        # A new session cannot claim work not assigned by this epoch.
                        raise ProtocolError("Unassigned busy state")
                    session.heartbeat = message
                    session.heartbeat_at = monotonic()
                    session.heartbeat_utc = datetime.now(timezone.utc).isoformat()
                    self.last[session.key_id] = (session.label, session.heartbeat_utc, message,
                                                 session.heartbeat_at, wire_version(ws))
                    await send(ws, Pong(session=session.id, seq=message.seq), session.send_lock)
                    self.changed()
                else:
                    self.receive_result(session, message)
        except (ConnectionClosed, ProtocolError, Fault, TimeoutError, OSError):
            pass
        finally:
            if session is not None:
                if session.pending is not None and not session.pending.terminal:
                    self.ledger.quarantine(session.key_id)
                session.closed.set()
                if self.sessions.get(session.key_id) is session:
                    del self.sessions[session.key_id]
                self.changed()
                print("Connector disconnected.", flush=True)
            await ws.close(code=1008, reason="session closed")

    def receive_result(self, session, message):
        pending = session.pending
        if (not isinstance(message, (Ack, Text, Terminal)) or not pending or pending.terminal
                or message.job != pending.id or message.seq != pending.seq
                or (pending.seq == 0) != isinstance(message, Ack)
                or pending.seq >= MAX_EVENTS):
            raise ProtocolError("Invalid job sequence")
        if isinstance(message, Text):
            try:
                pending.size += len(message.text.encode())
            except UnicodeError:
                raise ProtocolError("Invalid text") from None
            if pending.size > MAX_TEXT:
                raise ProtocolError("Output budget exceeded")
        try:
            pending.messages.put_nowait(message)
        except asyncio.QueueFull:
            raise ProtocolError("Slow response consumer") from None
        pending.seq += 1
        if isinstance(message, Terminal):
            pending.terminal = True
            if not message.safe:
                self.ledger.quarantine(session.key_id)
            if session.heartbeat:
                session.heartbeat.busy = False
                session.heartbeat.phase = None
                session.heartbeat.job = None

    def connection(self, server_id=None):
        session = self.sessions.get(server_id) if server_id else self.current
        if (session is None or session.closed.is_set() or not session.heartbeat
                or monotonic() - session.heartbeat_at >= self.offline):
            raise Fault(503, "connector_offline")
        try:
            self.reauthorize(session)
        except Fault:
            raise Fault(503, "connector_unavailable") from None
        return session

    def fresh(self, session):
        if getattr(self, "control", None) and session.heartbeat_at < self.control.fresh_after:
            return False
        age = monotonic() - session.heartbeat_at
        reported = session.heartbeat.inventory_age_s or 0
        return age + reported < max(self.offline, OFFLINE_SECONDS)

    def available_models(self, session):
        inv = session.heartbeat.inventory
        if not inv.models:
            return []
        approved = set(MODELS if session.approved is None else session.approved)
        eligible = [model for model in inv.models if model in approved]
        return eligible if len(eligible) <= self.models_per_server else []

    def candidates(self, model, think=None, *, free=False, waiting=False):
        if self.closing or self.ledger.global_block:
            return []
        matches = []
        try:
            with lock(self.root, "keys.lock", exclusive=False):
                keys = {k.id: k for k in read_keys(self.root, "server") if k.revoked is None}
        except (OSError, ValueError):
            return []
        if len(keys) > self.max_servers:
            return []
        for server_id, session in self.sessions.items():
            key = keys.get(server_id)
            if (key is None or not hmac.compare_digest(key.verifier, session.digest)
                    or session.closed.is_set() or not session.heartbeat
                    or monotonic() - session.heartbeat_at >= self.offline):
                continue
            try:
                session.approved = self.control.server(key, dispatch=True) if getattr(self, "control", None) else key.models
            except Fault:
                continue
            inv = session.heartbeat.inventory
            occupied = server_id in self.reserved or session.pending or session.heartbeat.busy
            if (self.ledger.quarantined(server_id) or inv.recovery or not inv.ready
                    or (not self.fresh(session) and (free or not waiting))
                    or session.ordinal >= MAX_JOBS):
                continue
            models = self.available_models(session)
            if not models or (model is not None and model not in models):
                continue
            if think is not None and model is not None and inv.capabilities is not None:
                if think not in inv.capabilities.get(model, []):
                    continue
            if free and occupied:
                continue
            matches.append(session)
        return matches

    def check_admission(self, model=None, think=None, *, waiting=False):
        if self.closing or self.ledger.global_block:
            raise Fault(503, "recovery_required")
        if self.candidates(model, think):
            return
        # Healthy heartbeat with last-known compatible inventory may justify
        # bounded queueing while executing/refreshing, never a new dispatch.
        potential = self.candidates(model, think, waiting=True)
        if any(waiting or s.key_id in self.reserved or s.pending or s.heartbeat.busy for s in potential):
            return
        if model and think is not None and self.candidates(model):
            raise Fault(400, "thinking_unsupported")
        if self.recovery and not self.candidates(None):
            raise Fault(503, "recovery_required")
        if not any(s.heartbeat and not s.closed.is_set() and
                   monotonic() - s.heartbeat_at < self.offline for s in self.sessions.values()):
            raise Fault(503, "connector_offline")
        raise Fault(503, "model_unavailable" if model else "connector_unavailable")

    async def catalog(self):
        # Verified eligible aggregate inventory; legacy unavailable returns its prior
        # response code when wholly offline, online zero models returns an empty list.
        connected = False
        for server_id in tuple(self.sessions):
            try:
                connected |= self.connection(server_id).heartbeat.inventory.reachable
            except Fault:
                pass
        if not connected:
            raise Fault(503, "connector_offline")
        models = {m for s in self.candidates(None) for m in self.available_models(s)}
        return [m for m in MODELS if m in models]

    async def eligible(self, model):
        self.check_admission(model)

    def choose(self, model, think=None):
        candidates = self.candidates(model, think, free=True)
        return min(candidates, key=lambda s: (
            model not in (s.heartbeat.inventory.resident or []), s.assigned, s.key_id), default=None)

    def reserve(self, session, record):
        if session.key_id in self.reserved:
            raise Fault(503, "connector_unavailable")
        self.order += 1
        session.assigned = self.order
        self.assignments[session.key_id] = self.order
        self.reserved[session.key_id] = (record["id"], session.id)
        record.update(server_id=session.key_id, session_id=session.id)
        session.active_model = record["model"]

    def release(self, record):
        key = record.get("server_id")
        if self.reserved.get(key) == (record["id"], record.get("session_id")):
            del self.reserved[key]
            session = self.sessions.get(key)
            if session and session.id == record.get("session_id"):
                session.active_model = None

    async def next_result(self, session, pending, recheck=None):
        while True:
            if recheck:
                recheck()
            try:
                self.reauthorize(session)
            except Fault:
                raise Fault(503, "connector_unavailable") from None
            if session.closed.is_set() and pending.messages.empty():
                raise Fault(503, "connector_offline")
            try:
                async with asyncio.timeout(0.2):
                    message = await pending.messages.get()
                try:
                    self.reauthorize(session)
                except Fault:
                    raise Fault(503, "connector_unavailable") from None
                return message
            except TimeoutError:
                if session.closed.is_set():
                    raise Fault(503, "connector_offline")

    async def run(self, chat, record, reply, recheck):
        # Direct Phase 03 adapter callers use the same reservation mechanism.
        direct = "server_id" not in record
        if direct:
            session = self.choose(chat.model, chat.think)
            if session is None:
                raise Fault(503, "connector_unavailable")
            record.setdefault("model", chat.model)
            self.reserve(session, record)
        try:
            await self._run_reserved(chat, record, reply, recheck)
        finally:
            if direct:
                self.release(record)
                self.changed()

    async def _run_reserved(self, chat, record, reply, recheck):
        key = record["server_id"]
        session = self.connection(key)
        if (session.id != record["session_id"] or self.reserved.get(key) != (record["id"], session.id)
                or session not in self.candidates(chat.model, chat.think) or session.pending
                or session.heartbeat.busy):
            raise Fault(503, "connector_unavailable")
        recheck()
        self.ledger.reserve(key, record["id"])
        pending = Pending(record["id"])
        session.pending = pending
        session.ordinal += 1
        safe = False
        try:
            await send(session.ws, Job(session=session.id, job=pending.id,
                                       ordinal=session.ordinal, chat=chat), session.send_lock)
            async with asyncio.timeout(5):
                ack = await self.next_result(session, pending, recheck if getattr(self, "control", None) else None)
                if not isinstance(ack, Ack):
                    raise ProtocolError("Missing acknowledgement")
            while True:
                message = await self.next_result(session, pending, recheck if getattr(self, "control", None) else None)
                if isinstance(message, Text):
                    if message.field == "thinking" and not chat.think:
                        raise ProtocolError("Unexpected thinking")
                    await reply.text(message.field, message.text)
                elif isinstance(message, Terminal):
                    if message.safe:
                        self.ledger.clear(key, record["id"])
                        safe = True
                    if message.error:
                        if session.heartbeat and message.safe:
                            info = session.heartbeat.inventory
                            if message.error == "model_unavailable":
                                info.models = [m for m in (info.models or []) if m != chat.model]
                                if info.capabilities is not None:
                                    info.capabilities.pop(chat.model, None)
                                info.ready = bool(info.models) and info.ready
                            elif message.error == "external_residency":
                                info.external = True
                                info.ready = False
                            elif message.error not in ("thinking_unsupported", "cancelled"):
                                info.ready = False
                        status = {"thinking_unsupported": 400, "timeout": 504,
                                  "internal_error": 500}.get(message.error, 503)
                        raise Fault(status, message.error)
                    measurement = message.stats
                    if getattr(self, "control", None) and (
                        (measurement.input_tokens or 0) > 4096 or (measurement.output_tokens or 0) > chat.max_tokens
                    ):
                        raise Fault(503, "invalid_measurement")
                    stats = Stats(chat.model, measurement.wall_seconds, measurement.first_content_s,
                                  measurement.total_ns, measurement.load_ns, measurement.input_tokens,
                                  measurement.output_tokens, measurement.prompt_ns,
                                  measurement.generation_ns, measurement.reason)
                    record.update(finish_reason=stats.reason, inference_s=stats.wall_seconds, prepare_s=measurement.prepare_s,
                                  load_ns=stats.load_ns, first_content_s=stats.first_content_seconds,
                                  prompt_tokens=stats.input_tokens, completion_tokens=stats.output_tokens,
                                  input_tps=stats.rate(stats.input_tokens, stats.prompt_ns),
                                  output_tps=stats.rate(stats.output_tokens, stats.generation_ns))
                    # Terminal success proves the selected runtime completed model use.
                    if session.heartbeat:
                        session.heartbeat.inventory.resident = [chat.model]
                    await reply.finish(stats)
                    return
        except (ProtocolError, ConnectionClosed):
            raise Fault(503, "connector_unavailable") from None
        finally:
            if not safe:
                self.ledger.quarantine(key)
                # On ambiguity, cancel and retire the connection. No retry or replay.
                with suppress(Exception):
                    async with asyncio.timeout(0.5):
                        await send(session.ws, Cancel(session=session.id, job=pending.id), session.send_lock)
                with suppress(Exception):
                    async with asyncio.timeout(2.5):
                        await session.ws.close(code=1008, reason="recovery required")
            session.pending = None
            if session.ordinal >= MAX_JOBS:
                with suppress(Exception):
                    await session.ws.close(code=1000, reason="session renewal")

    async def snapshot(self, state):
        if self.account_only:
            return dict(reachable=False,connected=False,ready=False,busy=False,recovery=self.control.failed), dict(servers=[],models=[],available=None)
        connected = reachable = busy = False
        recovery = self.recovery
        active = {session.key_id: session for session in self.candidates(None)}
        rows = []
        try:
            with lock(self.root, "keys.lock", exclusive=False):
                keys = read_keys(self.root, "server")
        except (OSError, ValueError):
            keys = []
        try:
            with lock(self.root, "keys.lock", exclusive=False):
                developers = read_keys(self.root)
        except (OSError, ValueError):
            developers = []
        models = {model: [] for model in MODELS}
        for key in keys:
            try:
                session = self.connection(key.id)
            except Fault:
                session = None
            last = self.last.get(key.id)
            heartbeat = session.heartbeat if session else last[2] if last else None
            inv = heartbeat.inventory if heartbeat else None
            fresh = bool(session and self.fresh(session))
            online = session is not None
            quarantined = self.ledger.quarantined(key.id) or bool(inv and inv.recovery)
            occupied = key.id in self.reserved or bool(session and heartbeat.busy)
            ready = key.id in active and not state.scheduler.closing
            connected |= online
            reachable |= bool(online and inv.reachable)
            busy |= occupied
            recovery |= quarantined
            labels = []
            allowed = set(MODELS if key.models is None else key.models)
            if getattr(self, "control", None):
                try:
                    allowed.intersection_update(self.control.server(key))
                except Fault:
                    allowed.clear()
            for model in (inv.installed if inv.installed is not None else inv.models or []) if inv else []:
                if key.revoked or model not in allowed or (inv.approved is not None and model not in inv.approved):
                    status = "disabled"
                elif not online:
                    status = "offline"
                elif not fresh or not ready or model not in (inv.models or []):
                    status = "unavailable"
                elif occupied:
                    status = ("loading" if session.active_model == model
                              and heartbeat.phase == "preparing" and model not in (inv.resident or [])
                              else "busy")
                else:
                    status = "loaded" if model in (inv.resident or []) else "cold"
                labels.append(dict(id=model, state=status, installed=True, stale=not fresh))
                models[model].append(dict(server_id=key.id, state=status))
            resources = heartbeat.resources if heartbeat else None
            resource_details = None
            if resources is not None:
                age = resources.age_s + (monotonic() - last[3] if last else 0)
                resource_details = dict(**resources.model_dump(exclude={"age_s"}),
                                        age_s=round(age, 3), stale=not online or age >= OFFLINE_SECONDS)
            row = dict(server_id=key.id, label=key.label, protocol=last[4] if last else None,
                connected=online, reachable=bool(online and inv.reachable), ready=ready,
                busy=occupied, recovery=quarantined, last_heartbeat=last[1] if last else None,
                session=session.id if session else None, stale=not fresh,
                state="disabled" if key.revoked else "recovery" if quarantined else
                      "offline" if not online else "busy" if occupied else "ready" if ready else "unavailable",
                last_inventory=inv.model_dump() if inv else None, models=labels,
                resources=resource_details, active_model=session.active_model if session else None,
                phase=heartbeat.phase if online else None,
                inventory_issue=("inventory_limit" if inv and inv.models and len(
                    [m for m in inv.models if m in allowed]) > self.models_per_server
                                 else inv.issue if inv else None))
            rows.append(row)
        eligible = [m for m in MODELS if any(m in self.available_models(s) for s in active.values())]
        ready = bool(active and not state.scheduler.closing and (
            self.control.serving if getattr(self, "control", None) else any(k.revoked is None for k in developers)))
        details = dict(version=None, available=eligible if connected else None, resident=None, connection=None,
                       servers=rows, models=[dict(id=m, replicas=replicas, available=m in eligible)
                                             for m, replicas in models.items() if replicas])
        # Backward-compatible legacy summary focuses on the first current/last server.
        first = next((r for r in rows if r["connected"]), None) or next(
            (r for r in rows if r["last_heartbeat"]), None)
        if first:
            details["connection"] = {k: first[k] for k in ("server_id", "label", "protocol",
                "connected", "last_heartbeat", "stale", "state", "last_inventory")}
            if first["connected"]:
                inv = first["last_inventory"]
                details.update(version=inv["version"], resident=inv["resident"],
                               external=inv["external"], session=first["session"])
        return dict(reachable=reachable, connected=connected, ready=ready, busy=busy,
                    recovery=recovery), details
