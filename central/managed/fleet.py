"""Managed WSS transport. One authenticated peer and one job per machine."""

import asyncio
import json
import re
import secrets
from threading import Lock
from collections import OrderedDict
from contextlib import suppress
from datetime import UTC, datetime
from http import HTTPStatus
from time import monotonic
from uuid import UUID, uuid4
from websockets.exceptions import ConnectionClosed
from psycopg.types.json import Jsonb
from pydantic import Field, TypeAdapter
from typing import Annotated
from gateway.keys import authorize, credential, Fault
from gateway.schemas import Strict, strict_json
from playgrounds.terminal.session import Stats
from central.hub import Hub
from central.protocol import Ack, Text, Terminal, MAX_EVENTS, QUEUE_SIZE
from .control import worker
from .identity import call
from .registry import Registry, evidence
from .routing import FleetControl, Queue, destinations
from .service import check, digest
from central.management_wire import MANAGEMENT_PROTOCOL, ConnectorFrames, Telemetry, RecoveryRequest, SessionFence, parse, encode
from .operations import Operations
from .emergency import Emergency

PROTOCOL = "ownio.policy.v3"
RESULT = TypeAdapter(Annotated[Ack | Text | Terminal, Field(discriminator="type")])


class Artifact(Strict):
    runtime_tag: str = Field(min_length=1, max_length=256)
    artifact_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    aliases: list[str] = Field(min_length=1, max_length=20)
    loaded: bool
    thinking: list[bool] = Field(min_length=1, max_length=2)


class Observation(Strict):
    seq: int = Field(ge=0, lt=2**31)
    reachable: bool
    idle: bool
    artifacts: list[Artifact] = Field(max_length=20)


class Setup(Strict):
    hardware: str
    specs: dict[str, str | int]
    models: list[str] = Field(max_length=20)


class Peer:
    def __init__(self, ws, row, binding):
        self.ws, self.sid, self.binding = ws, row["id"], binding
        self.g, self.e = row["credential_generation"], row["authorization_epoch"]
        self.session = uuid4().hex
        self.shared = False
        self.seen = 0
        self.seq = -1
        self.configs = {}
        self.installed = []
        self.results = None
        self.idle = False
        self.reachable = False
        self.closed = False

    def fresh(self):
        return not self.closed and monotonic() - self.seen < 25


class PolicyHub(Hub):
    protocol = PROTOCOL
    protocols = [PROTOCOL, MANAGEMENT_PROTOCOL]

    def __init__(self, root, host, port, tls, store, **kwargs):
        super().__init__(root, host, port, tls, **kwargs)
        self.challenges = {}
        self.challenge_lock = Lock()
        self.control = FleetControl(store)
        self.control.fleet = self
        self.registry = Registry(store, root, self.max_servers, self.fence)
        from .maintenance import Maintenance
        self.maintenance = Maintenance(store, self.registry)
        self.operations = Operations(self)
        self.emergency = Emergency(self)
        self.telemetry = OrderedDict()
        self.manual_recovery = {}

    @property
    def recovery(self):
        return bool(self.ledger.blocked or self.ledger.global_block)

    def scheduler(self, **limits):
        self.queue = Queue(self, **limits)
        return self.queue

    def select_protocol(self, ws, offered):
        check(offered in ([PROTOCOL], [MANAGEMENT_PROTOCOL]))
        if getattr(ws, "setup", None) or getattr(ws, "legacy", False):
            check(offered == [PROTOCOL])
        return offered[0]

    def fence(self, sid):
        peer = self.sessions.get(sid)
        if peer:
            peer.closed = True
            self.loop.call_soon_threadsafe(lambda: asyncio.create_task(peer.ws.close()))

    async def __aenter__(self):
        self.loop = asyncio.get_running_loop()
        result = await super().__aenter__()
        self.operation_sweep = asyncio.create_task(self.operations.sweep())
        self.maintenance_task = asyncio.create_task(self.maintenance.loop(self))
        return result

    async def __aexit__(self, *args):
        self.maintenance_task.cancel()
        await asyncio.gather(self.maintenance_task, return_exceptions=True)
        await self.emergency.close()
        for task in list(self.operations.finishing.values()):
            task.cancel()
        await asyncio.gather(*list(self.operations.finishing.values()), return_exceptions=True)
        self.operation_sweep.cancel()
        await asyncio.gather(self.operation_sweep, return_exceptions=True)
        return await super().__aexit__(*args)

    async def handshake(self, ws, request):
        try:
            check(self.control.online and not self.closing and not request.headers.get_all("Origin"))
            (auth,) = request.headers.get_all("Authorization")
            if request.path == "/connector/enroll":
                check(re.fullmatch(r"Bearer ownio_enroll_[A-Za-z0-9_-]{43}", auth))
                ws.setup = digest(auth[7:])
            else:
                check(request.path in ("/connector", "/connector/legacy"))
                ws.legacy = request.path.endswith("/legacy")
                ws.proof = credential(auth, "server")
                await worker(authorize, self.root, ws.proof, "server")
        except Exception:
            return ws.respond(HTTPStatus.FORBIDDEN, "Connector access denied")

    def consume(self, proof, setup):
        hardware = UUID(setup.hardware)
        check(hardware.version == 4 and len(set(setup.models)) == len(setup.models))
        check({"os", "cpu", "ram_mib", "connector_version"} <= setup.specs.keys())
        for k, v in setup.specs.items():
            if k in ("ram_mib", "disk_mib", "vram_mib"):
                check(type(v) is int and 0 <= v < 2**40 and (k != "ram_mib" or v > 0))
            else:
                check(type(v) is str and re.fullmatch(r"[a-zA-Z0-9 ._()+@-]{1,128}", v))
        check(setup.specs["connector_version"] == "3")
        check(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model) for model in setup.models))
        sid = uuid4()
        with self.control.store.trusted(registry=True) as db:
            en = call(
                db,
                "SELECT ownio.v3_enroll_consume(%s,%s,%s,%s,%s) AS id",
                (proof, sid, hardware, Jsonb(setup.specs), setup.models),
            )
        return {"server": str(sid), "enrollment": str(en["id"])}

    def challenge(self, sid, label, actor, session):
        row = self.registry.machine(sid)
        check(
            row
            and row["account"] == actor["id"]
            and row["binding"]
            and not row["hardware_digest"]
            and (actor["role"] == "owner" or actor["is_contributor"])
            and re.fullmatch("[A-Za-z0-9 ._-]{1,48}", label)
        )
        token = secrets.token_urlsafe(32)
        with self.challenge_lock:
            self.challenges = {k: v for k, v in self.challenges.items() if v[0] > monotonic()}
            check(len(self.challenges) < 64)
            self.challenges[sid] = (monotonic() + 300, digest(token), label, session, row)
        return {"challenge": token}

    def reconcile_legacy(self, ws, data):
        from .identity import whoami

        key = authorize(self.root, ws.proof, "server")
        sid = UUID(key.id)
        with self.challenge_lock:
            expires, proof, label, session, row = self.challenges[sid]
            check(monotonic() < expires and secrets.compare_digest(proof, digest(data["challenge"])))
            del self.challenges[sid]
        machine = UUID(data["hardware"])
        check(
            machine.version == 4
            and row == self.registry.machine(sid)
            and row["binding"] == digest(key.verifier)
        )
        actor = whoami(self.control.store, session)
        check(actor["id"] == row["account"] and (actor["role"] == "owner" or actor["is_contributor"]))
        self.registry.apply(sid, "reconcile", actor["id"], machine, label, expected_row=row)

    def identify(self, ws, hardware):
        key = authorize(self.root, ws.proof, "server")
        sid = UUID(key.id)
        row = self.registry.machine(sid)
        check(
            row
            and row["binding"] == digest(key.verifier)
            and row["hardware_digest"] == digest(str(UUID(hardware)))
        )
        peer = Peer(ws, row, row["binding"])
        peer.machine = str(UUID(hardware))
        peer.account = str(row["account"])
        peer.managed = ws.subprotocol == MANAGEMENT_PROTOCOL
        peer.telemetry_seq = -1
        peer.telemetry_at = 0
        peer.resources = None
        return peer

    def observe(self, peer, report):
        check(len(report.artifacts) <= self.models_per_server)
        items = {a.runtime_tag: a for a in report.artifacts}
        check(len(items) == len(report.artifacts) and sum(a.loaded for a in items.values()) <= 1)
        check(report.reachable or not items and not report.idle)
        check(
            all(
                re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*){0,3}:[A-Za-z0-9][A-Za-z0-9._-]*",
                    tag,
                )
                for tag in items
            )
        )
        aliases = [alias for a in items.values() for alias in a.aliases]
        check(len(aliases) == len(set(aliases)) and len(aliases) <= self.models_per_server)
        key = authorize(self.root, peer.ws.proof, "server")
        check(key.id == peer.sid.hex and digest(key.verifier) == peer.binding)
        args = (peer.sid, peer.g, peer.e, peer.binding)
        with self.control.store.trusted() as db:
            call(db, "SELECT ownio.v3_connector_presence(%s,%s,%s,%s)", args)
            models = call(
                db,
                """SELECT m.* FROM ownio.model_configurations m JOIN
                ownio.server_model_policies p ON p.configuration_id=m.id JOIN ownio.servers s ON s.id=p.server_id
                WHERE s.id=%s AND (m.private_owner=s.account OR m.private_owner IS NULL
                AND m.approval_state='approved' AND m.publication_eligible)""",
                (peer.sid,),
                many=True,
            )
            configs = {}
            for m in models:
                a = items.get(m["runtime_tag"])
                if (
                    a
                    and m["model_id"] in a.aliases
                    and a.artifact_digest == m["artifact_digest"]
                    and report.reachable
                    and m["license_identifier"]
                    and "chat" in m["capabilities"]
                ):
                    configs[m["id"]] = a
            check(len(configs) <= self.models_per_server)
            if report.reachable:
                call(
                    db,
                    "SELECT ownio.v3_ready(%s,%s,%s,%s,%s::uuid[],%s)",
                    (*args, list(configs), evidence(peer.session, peer.g, peer.e, report.model_dump())),
                )
            shared = (
                call(db, "SELECT sharing_mode FROM ownio.servers WHERE id=%s", (peer.sid,))[
                    "sharing_mode"
                ]
                == "shared"
            )
        return configs, shared

    async def handler(self, ws):
        peer = None
        try:
            async with asyncio.timeout(5):
                raw = await ws.recv()
                if hasattr(ws, "setup"):
                    result = await worker(self.consume, ws.setup, Setup.model_validate(strict_json(raw)))
                    await ws.send(json.dumps(result))
                    return
                if ws.legacy:
                    await worker(self.reconcile_legacy, ws, strict_json(raw))
                    await ws.send("reconciled")
                    return
                peer = await worker(self.identify, ws, raw)
                check(peer.sid not in self.sessions and len(self.sessions) < self.max_servers)
                self.sessions[peer.sid] = peer
                await ws.send(peer.session)
                if peer.managed:
                    await ws.send(encode(SessionFence(session=peer.session, server=str(peer.sid),
                        account=peer.account, machine=peer.machine, generation=peer.g, epoch=peer.e)))
            while not peer.closed:
                async with asyncio.timeout(28):
                    raw = await ws.recv()
                message = strict_json(raw)
                if str(message.get("type", "")).startswith("management."):
                    check(peer.managed)
                    frame = parse(raw, ConnectorFrames)
                    check(frame.session == peer.session)
                    if isinstance(frame, Telemetry):
                        check(frame.seq == peer.telemetry_seq + 1 and monotonic() - peer.telemetry_at >= .75)
                        peer.telemetry_seq = frame.seq
                        peer.telemetry_at = monotonic()
                        peer.resources = frame.resources
                        peer.telemetry = frame
                        self.telemetry[peer.sid] = (peer.session, peer.g, peer.e, peer.telemetry_at, frame)
                        self.telemetry.move_to_end(peer.sid)
                        while len(self.telemetry) > 64:
                            self.telemetry.popitem(last=False)
                    elif isinstance(frame, RecoveryRequest):
                        from .crash import handle
                        await handle(self, peer, frame)
                    elif frame.id in self.emergency.remote:
                        await self.emergency.handle(peer,frame)
                    else:
                        await self.operations.handle(peer, frame)
                elif "artifacts" in message:
                    report = Observation.model_validate(message)
                    check(report.seq == peer.seq + 1)
                    seen = monotonic()
                    peer.configs, peer.shared = await worker(self.observe, peer, report)
                    peer.seq, peer.idle, peer.reachable = report.seq, report.idle, report.reachable
                    peer.installed = report.artifacts
                    peer.seen = seen
                    self.changed()
                else:
                    check(peer.results is not None)
                    await asyncio.wait_for(peer.results.put(RESULT.validate_python(message)), 5)
        except Exception:
            await ws.close(code=1008, reason="Session ended")
        finally:
            if peer and self.sessions.get(peer.sid) is peer:
                peer.closed = True
                self.sessions.pop(peer.sid)
                for ident,grant in list(self.manual_recovery.items()):
                    if grant[0] is peer:
                        self.manual_recovery.pop(ident,None)
                self.changed()

    def matches(self, q, rows, free=True):
        result = []
        for row in rows:
            peer = self.sessions.get(row["id"])
            if (
                peer
                and peer.fresh()
                and peer.seen >= self.control.fresh_after
                and (peer.g, peer.e) == (row["credential_generation"], row["authorization_epoch"])
                and not self.ledger.quarantined(peer.sid.hex)
                and self.operations.initialized
                and peer.sid not in self.operations.blocked
                and peer.sid not in self.operations.recovery_blocked
                and q["configuration_id"] in peer.configs
                and q.get("think", False) in peer.configs[q["configuration_id"]].thinking
                and (not free or peer.idle and peer.sid not in self.reserved)
            ):
                result.append(peer)
        return sorted(result, key=lambda p: not p.configs[q["configuration_id"]].loaded)

    async def deliver(self, peer, chat, row, reply, cid):
        job = row["id"]
        sid = peer.sid.hex
        artifact = peer.configs[cid]
        peer.results = asyncio.Queue(QUEUE_SIZE)
        safe = False
        try:
            check(peer.fresh() and peer.idle and self.control.online)
            peer.idle = False
            row["sent"] = True
            async with asyncio.timeout(5):
                await peer.ws.send(
                    json.dumps(
                        dict(
                            job=job,
                            session=peer.session,
                            chat=chat.model_dump(exclude_unset=True),
                            runtime_tag=artifact.runtime_tag,
                            artifact_digest=artifact.artifact_digest,
                        )
                    )
                )
            for seq in range(MAX_EVENTS):
                until = monotonic() + (5 if not seq else 240)
                while True:
                    check(peer.fresh() and self.control.online, 503, "connector_unavailable")
                    check(monotonic() < until, 504, "timeout")
                    try:
                        msg = await asyncio.wait_for(peer.results.get(), 0.3)
                        break
                    except TimeoutError:
                        continue
                check(
                    msg.session == peer.session and msg.job == job and msg.seq == seq,
                    503,
                    "invalid_event",
                )
                if seq == 0:
                    check(isinstance(msg, Ack), 503, "invalid_event")
                elif isinstance(msg, Text):
                    check(chat.think or msg.field == "content", 503, "invalid_event")
                    await reply.text(msg.field, msg.text)
                else:
                    check(isinstance(msg, Terminal) and msg.safe, 503, "runtime_error")
                    self.ledger.clear(sid, job)
                    safe = True
                    if msg.error == "model_unavailable" and seq == 1:
                        # Authenticated preflight refusal before runtime entry, with no text.
                        row["not_executed"] = True
                        raise Fault(503, "model_unavailable")
                    if msg.error == "cancelled":
                        raise Fault(499, "cancelled")
                    if msg.error:
                        raise Fault(503, "runtime_error")
                    m = msg.stats
                    check(
                        (m.input_tokens or 0) <= 4096 and (m.output_tokens or 0) <= chat.max_tokens,
                        503,
                        "invalid_measurement",
                    )
                    row.update(
                        prompt_tokens=m.input_tokens,
                        completion_tokens=m.output_tokens,
                        inference_s=m.wall_seconds,
                        finish_reason=m.reason,
                    )
                    await reply.finish(
                        Stats(
                            chat.model,
                            m.wall_seconds,
                            m.first_content_s,
                            m.total_ns,
                            m.load_ns,
                            m.input_tokens,
                            m.output_tokens,
                            m.prompt_ns,
                            m.generation_ns,
                            m.reason,
                        )
                    )
                    return
            raise Fault(503, "output_limit")
        except (OSError, ConnectionClosed):
            raise Fault(503, "connector_unavailable") from None
        finally:
            peer.results = None
            if not safe:
                self.ledger.quarantine(sid)
                peer.closed = True
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await peer.ws.send(json.dumps({"cancel": job, "session": peer.session}))
                await peer.ws.close()

    async def snapshot(self, state):
        live = [p for p in self.sessions.values() if p.fresh() and p.shared]
        ready = False
        if self.control.serving:
            with suppress(Fault):
                ready = (await self.discovery())["state"] == "available"
        return (
            dict(
                connected=bool(live),
                reachable=any(p.reachable for p in live),
                ready=ready,
                busy=any(p.sid in self.reserved for p in live),
                recovery=any(self.ledger.quarantined(p.sid.hex) for p in live),
            ),
            {},
        )

    async def api_status(self, actor, sid, scheduler):
        # Never serialize process-wide metrics, peer identities or another
        # account's private activity. Summarize just this route.
        catalog = await self.discovery(actor, sid)
        scope = "personal" if sid else "shared"

        def visible(q):
            return (
                q["route_scope"] == scope
                and q["intended_server"] == sid
                and (not sid or q["account"] == actor["id"])
            )

        models = [{"id": m["id"], "state": m["state"]} for m in catalog["models"]]
        return {
            "snapshot": {"scope": scope, "models": models},
            "health": {
                "database": True,
                "ready": bool(catalog["available"]),
                "busy": any(m["state"] == "busy" for m in models),
            },
            "waiting": sum(visible(t.q) for t in scheduler.pending),
            "active_count": sum(visible(q) for q in scheduler.running.values()),
        }

    def listing(self, actor=None, sid=None):
        with self.control.store.trusted() as db:
            if sid:
                check(actor and (actor["is_contributor"] or actor["role"] == "owner"))
                check(
                    call(
                        db, "SELECT id FROM ownio.servers WHERE id=%s AND account=%s", (sid, actor["id"])
                    )
                )
            models = call(
                db,
                """SELECT m.id,m.model_id,m.supports_thinking,m.output_limit,m.context_limit FROM ownio.model_configurations m
                WHERE ((m.private_owner IS NULL AND m.approval_state='approved' AND m.publication_eligible)
                    OR m.private_owner=%s)
                AND (%s::uuid IS NULL OR EXISTS(SELECT FROM ownio.server_model_policies p
                    WHERE p.server_id=%s AND p.configuration_id=m.id AND p.personal_enabled))
                ORDER BY m.model_id LIMIT 100""",
                (actor["id"] if sid else None, sid, sid),
                many=True,
            )
            for m in models:
                q = dict(
                    account=actor["id"] if actor else None,
                    intended_server=sid,
                    configuration_id=m["id"],
                    quota_scope="owner_exempt" if not actor or actor["role"] == "owner" else "standard",
                )
                m["targets"] = destinations(db, q)
                m["q"] = q
        return models

    async def discovery(self, actor=None, sid=None):
        models = await worker(self.listing, actor, sid)
        check(self.control.online, 503, "database_unavailable")
        results = []
        now = datetime.now(UTC)
        for m in models:
            q = m["q"]
            values = []
            peers = set()
            free = False
            for think in ([False, True] if m["supports_thinking"] else [False]):
                q["think"] = think
                compatible = self.matches(q, m["targets"], False)
                if compatible:
                    values.append(think)
                    peers.update(compatible)
                    free = free or bool(self.matches(q, m["targets"]))
            age = min((monotonic() - p.seen for p in peers), default=0)
            results.append(
                dict(
                    id=m["model_id"],
                    configuration_id=m["id"],
                    state="available" if free else "busy" if peers else "offline",
                    think=values,
                    output_limit=min(1024, m["output_limit"] or 0),
                    context_limit=min(4096, m["context_limit"] or 0),
                    observed_at=now,
                    inventory_age_s=age,
                    loaded=any(p.configs[m["id"]].loaded for p in peers),
                )
            )
        return {
            "models": results,
            "available": [m["id"] for m in results if m["state"] == "available"],
            "state": "available" if any(m["state"] == "available" for m in results) else "unavailable",
            "as_of": now,
        }
