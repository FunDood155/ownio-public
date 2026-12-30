"""Outbound single-session Connector. Runtime ownership remains on its individual host."""

import asyncio
import os
import random
from time import monotonic

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from central.protocol import (Ack, Cancel, Heartbeat, Hello, Inventory, Job, Measurement,
    Pong, ProtocolError, Terminal, Text, Welcome, HEARTBEAT_SECONDS, MAX_EVENTS,
    MAX_JOBS, MAX_TEXT, OFFLINE_SECONDS, WS_OPTIONS, receive, send, wire_version, FLEET_SUBPROTOCOL)
from gateway.keys import Fault
from gateway.main import classify
from gateway.schemas import MODELS
from playgrounds.terminal.session import remote_model
from .telemetry import Sampler

SAFE_ERRORS = {"thinking_unsupported", "model_unavailable", "external_residency",
               "recovery_required", "runtime_unavailable", "timeout", "cancelled",
               "output_limit", "unknown_finish", "internal_error",
               "invalid_catalog", "ambiguous_catalog", "remote_model", "invalid_metadata",
               "transition_failed", "residency_unverified", "state_unavailable", "runtime_error",
               "invalid_event", "invalid_text", "truncated_stream", "inventory_limit"}


async def inventory(runtime, fleet=False):
    result = {}
    try:
        async with asyncio.timeout(5):
            version = (await runtime.metadata("/api/version")).get("version")
            if not isinstance(version, str) or not version or len(version) > 64:
                raise ValueError
            result.update(reachable=True, version=version)
            if fleet:
                installed = await runtime.catalog(approved_only=False)
                result["installed"] = installed
                result["approved"] = [model for model in MODELS if model in runtime.approved]
                compatible = {}
                for model in installed:
                    if model not in runtime.approved:
                        continue
                    info = await runtime.metadata("/api/show", {"model": MODELS[model]})
                    if remote_model(info):
                        continue
                    thinking, caps = info.get("thinking", {}), info.get("capabilities", [])
                    if not isinstance(thinking, dict) or not isinstance(caps, list):
                        continue
                    values = thinking.get("values")
                    if values is None and "thinking" in caps:
                        values = [False, True]
                    if isinstance(values, list):
                        known = [value for value in (False, True) if any(item is value for item in values)]
                        if known:
                            compatible[model] = known
                result["models"] = list(compatible)
                result["capabilities"] = compatible
            else:
                result["models"] = await runtime.catalog()
            try:
                resident = await runtime.resident()
                result["resident"] = [k for k, v in MODELS.items() if v == resident]
                result["external"] = bool(resident and resident != runtime.managed)
            except Fault as error:
                if error.code != "external_residency":
                    raise
                result["external"] = True
            result["ready"] = bool(result["models"] and not result["external"]
                                   and not runtime.recovery)
            return Inventory(**result, recovery=runtime.recovery)
    except Exception as exc:
        # Never report malformed metadata or upstream text, or partial inventory.
        if fleet:
            issue = ("inventory_limit" if isinstance(exc, Fault) and exc.code == "inventory_limit"
                     else "inventory_invalid" if isinstance(exc, Fault) and exc.code in (
                         "invalid_catalog", "ambiguous_catalog") else "metadata_unavailable")
            # Local approval is configuration, independent of runtime reachability.
            return Inventory(recovery=runtime.recovery, issue=issue,
                             approved=[m for m in MODELS if m in runtime.approved])
        return Inventory(recovery=runtime.recovery)


class Relay:
    def __init__(self, session, job):
        self.session, self.job = session, job
        self.seq, self.size, self.stats = 1, 0, None

    async def text(self, field, piece):
        self.size += len(piece.encode())
        if self.size > MAX_TEXT:
            raise Fault(503, "output_limit")
        # JSON escaping and UTF-8 fit in the wire frame even for worst-case text.
        for start in range(0, len(piece), 4096):
            if self.seq >= MAX_EVENTS - 1:
                raise Fault(503, "output_limit")
            await self.session.send(Text(session=self.session.id, job=self.job.job,
                seq=self.seq, field=field, text=piece[start:start + 4096]))
            self.seq += 1

    async def finish(self, stats):
        self.stats = stats  # Terminal evidence is sent only AFTER Runtime.run finalizes.


class Connection:
    def __init__(self, ws, runtime, heartbeat, offline, sampler=None):
        self.ws, self.runtime = ws, runtime
        self.interval, self.offline = heartbeat, offline
        self.send_lock = asyncio.Lock()
        self.runtime_lock = asyncio.Lock()
        self.state_lock = asyncio.Lock()
        self.info = Inventory(recovery=runtime.recovery)
        self.job = self.task = None
        self.ordinal = 0
        self.seen = set()
        self.sent, self.pong = -1, -1
        self.last_pong = monotonic()
        self.id = None
        self.fleet = wire_version(ws) == 2
        self.sampler = sampler
        self.info_at = monotonic()
        self.refresh = asyncio.Event()
        self.work_record = {}

    async def send(self, message):
        await send(self.ws, message, self.send_lock)

    async def heartbeat(self):
        while True:
            start = monotonic()
            if self.job is None:
                async with self.runtime_lock:
                    if self.job is None:
                        self.info = await inventory(self.runtime, self.fleet)
                        self.info_at = monotonic()
            async with self.state_lock:
                self.sent += 1
                info = self.info.model_copy(update={"recovery": self.runtime.recovery,
                    "ready": self.info.ready and not self.runtime.recovery})
                extra = dict(inventory_age_s=min(86400, monotonic() - self.info_at),
                             resources=self.sampler.snapshot() if self.sampler else None,
                             job=self.job.job if self.job else None,
                             phase=("generating" if "prepare_s" in self.work_record else "preparing")
                                 if self.job else None) if self.fleet else {}
                await self.send(Heartbeat(session=self.id, seq=self.sent,
                                          busy=self.job is not None, inventory=info, **extra))
            try:
                async with asyncio.timeout(max(0, self.interval - (monotonic() - start))):
                    await self.refresh.wait()
            except TimeoutError:
                pass
            self.refresh.clear()

    async def watchdog(self):
        while monotonic() - self.last_pong < self.offline:
            await asyncio.sleep(min(0.2, self.offline / 4))
        raise ProtocolError("Heartbeat acknowledgement expired")

    async def execute(self, job):
        relay = Relay(self, job)
        record = {"id": job.job}
        self.work_record = record
        stats = error = None
        try:
            await self.send(Ack(session=self.id, job=job.job, seq=0))
            async with self.runtime_lock:
                if self.runtime.recovery or os.path.lexists(self.runtime.marker):
                    raise Fault(503, "recovery_required")
                if self.fleet and self.info.capabilities is not None and job.chat.think not in self.info.capabilities.get(job.chat.model, []):
                    raise Fault(400, "thinking_unsupported")
                if not self.info.ready or job.chat.model not in (self.info.models or []):
                    raise Fault(503, "model_unavailable")
                async with asyncio.timeout(240):
                    await self.runtime.run(job.chat, record, relay, lambda: None)
            s = relay.stats
            if s is None or self.runtime.recovery:
                raise Fault(503, "recovery_required")
            stats = Measurement(reason=s.reason, input_tokens=s.input_tokens,
                output_tokens=s.output_tokens, total_ns=s.total_ns, load_ns=s.load_ns,
                prompt_ns=s.prompt_ns, generation_ns=s.generation_ns,
                wall_seconds=s.wall_seconds, prepare_s=record.get("prepare_s"),
                first_content_s=record.get("first_content_s"))
        except asyncio.CancelledError:
            error = "cancelled"
        except Exception as exc:
            code = classify(exc).code
            error = code if code in SAFE_ERRORS else "runtime_unavailable"
        safe = not self.runtime.recovery and not os.path.lexists(self.runtime.marker)
        if not safe:
            self.runtime.recovery = True
            stats = None
            error = error or "recovery_required"
        # A disconnect before terminal delivery leaves Central's marker intact.
        try:
            async with self.state_lock:
                self.job = None
                if self.fleet:
                    self.refresh.set()
                await self.send(Terminal(session=self.id, job=job.job, seq=relay.seq,
                                          safe=safe, stats=stats, error=error))
        except Exception:
            await self.ws.close(code=1008, reason="job delivery failed")

    async def receiver(self):
        while True:
            message = await receive(self.ws)
            if message.session != self.id:
                raise ProtocolError("Wrong session")
            if isinstance(message, Pong):
                if message.seq != self.pong + 1 or message.seq > self.sent:
                    raise ProtocolError("Invalid pong")
                self.pong = message.seq
                self.last_pong = monotonic()
            elif isinstance(message, Job):
                async with self.state_lock:
                    if (self.job is not None or message.ordinal != self.ordinal + 1
                            or message.job in self.seen or len(self.seen) >= MAX_JOBS
                            or self.sent < 0):
                        raise ProtocolError("Invalid job")
                    self.ordinal = message.ordinal
                    self.seen.add(message.job)
                    self.job = message
                    self.work_record = {}
                    self.task = asyncio.create_task(self.execute(message))
            elif isinstance(message, Cancel):
                if self.job is None or message.job != self.job.job:
                    raise ProtocolError("Invalid cancellation")
                self.task.cancel()
            else:
                raise ProtocolError("Unexpected message")

    async def run(self):
        async with asyncio.timeout(5):
            welcome = await receive(self.ws)
            if not isinstance(welcome, Welcome):
                raise ProtocolError("Invalid welcome")
            self.id = welcome.session
            await self.send(Hello(session=self.id))
        tasks = [asyncio.create_task(fn()) for fn in
                 (self.heartbeat, self.watchdog, self.receiver)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self.task is not None:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)


async def run_session(endpoint, tls, token, runtime, *, heartbeat=HEARTBEAT_SECONDS,
                      offline=OFFLINE_SECONDS, sampler=None):
    if not endpoint.startswith("wss://") or not tls.check_hostname or tls.verify_mode != 2:
        raise ValueError("Verified WSS required")
    async with connect(endpoint, ssl=tls, proxy=None, subprotocols=[FLEET_SUBPROTOCOL],
                       additional_headers={"Authorization": "Bearer " + token}, **WS_OPTIONS) as ws:
        print("Connected to Central Platform.", flush=True)
        await Connection(ws, runtime, heartbeat, offline, sampler).run()


def retry_delay(attempt):
    return random.uniform(0.5, 1) * min(30, 2 ** min(attempt, 5))


async def reconnect(endpoint, tls, token, runtime):
    with Sampler(runtime.marker.parent) as sampler:
        await reconnect_loop(endpoint, tls, token, runtime, sampler)


async def reconnect_loop(endpoint, tls, token, runtime, sampler):
    attempt = 0
    while True:
        start = monotonic()
        try:
            await run_session(endpoint, tls, token, runtime, sampler=sampler)
        except (OSError, TimeoutError, WebSocketException, ProtocolError):
            pass
        print("Connector offline; retrying with backoff.", flush=True)
        if monotonic() - start >= OFFLINE_SECONDS:
            attempt = 0
        await asyncio.sleep(retry_delay(attempt))
        attempt = min(attempt + 1, 5)
