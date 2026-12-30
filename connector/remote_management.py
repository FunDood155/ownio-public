"""Authenticated session-bound RPC adapter for the Task 017 executor."""
import asyncio
import secrets
from dataclasses import asdict
from central.management_wire import (
    CentralFrames, Deliver, EmergencyDeliver, Reconcile, AuthorityReply, AuthorityRequest, Outcome, Abort,
    Telemetry, Progress, RecoveryRequest, SessionFence, ManualResolve, parse, encode,
)
from central.protocol import ProtocolError
from .management import Executor, Denied, Fence, Journal
from .telemetry import Sampler


class RemoteLink:
    """One wire reader, bounded inference inbox, independent management tasks."""
    def __init__(self, ws, session, machine, adapter, journal, path, recovery=None):
        self.ws, self.session, self.machine = ws, session, machine
        self.adapter, self.journal, self.path = adapter, journal, path
        self.inbox = asyncio.Queue(8)
        self.pending = {}
        self.jobs = {}
        self.send_lock = asyncio.Lock()
        self.safety = Journal(path)
        self.safety.path = path / "remote-emergency-management.json"
        self.safety.recover()
        self.closed = False
        self.fence = None
        self.recovery = recovery

    async def send(self, raw):
        async with asyncio.timeout(5):
            async with self.send_lock:
                await self.ws.send(raw)

    async def emit(self, frame):
        await self.send(encode(frame))

    async def recv(self):
        result = await self.inbox.get()
        if result is None:
            raise ProtocolError("Session ended")
        return result

    async def rpc(self, op, action):
        if self.closed or op.id not in self.jobs:
            return False
        correlation = secrets.token_hex(16)
        fut = asyncio.get_running_loop().create_future()
        self.pending[correlation] = (op.id, fut)
        try:
            await self.emit(AuthorityRequest(session=self.session, id=op.id,
                correlation=correlation, action=action))
            async with asyncio.timeout(4):
                return await fut
        finally:
            self.pending.pop(correlation, None)

    async def authorize(self, op):
        return await self.rpc(op, "authorize")

    async def claim(self, op):
        return await self.rpc(op, "claim")

    async def reconcile(self, op):
        from .management import Result, proof, require
        try:
            require(await self.rpc(op,"reconcile") is True,"fenced")
            previous = self.journal.lookup(op)
            require(previous is not None,"not_ready")
            evidence = await self.adapter.reconciliation_evidence(op)
            require(evidence.get("idle") is True,"not_ready")
            require(await self.rpc(op,"reconcile") is True,"fenced")
            if previous.state == "uncertain":
                result = self.journal._reconcile(op,evidence=evidence)
            else:
                # A historical local success cannot promote uncertain SQL state.
                require(previous.state in ("failed","cancelled","succeeded"),"not_ready")
                result = Result(op.id,"failed","verification_failed",proof(evidence))
            await self.emit(Outcome(session=self.session,**asdict(result)))
        except Exception:
            await self.emit(Outcome(session=self.session,id=op.id,state="uncertain",failure="unknown_outcome"))
        finally:
            self.jobs.pop(op.id,None)

    async def execute(self, op, safety=False):
        journal=self.safety if safety else self.journal
        try:
            result = await Executor(journal, self.adapter, self).execute(op)
            await self.emit(Outcome(session=self.session, **asdict(result)))
        except asyncio.CancelledError:
            if not self.closed:
                result = journal.lookup(op)
                if result and result.state in ("cancelled","failed","uncertain"):
                    await self.emit(Outcome(session=self.session, **asdict(result)))
            raise
        except (Denied, TimeoutError):
            # Never invent an executor receipt before a durable claim. The
            # Central coordinator will retain uncertainty if no valid result.
            await self.emit(Outcome(session=self.session, id=op.id,
                                    state="uncertain", failure="unknown_outcome"))
        finally:
            self.jobs.pop(op.id, None)

    async def reader(self):
        from .management import decode
        try:
            while True:
                raw = await self.ws.recv()
                try:
                    data = decode(raw)
                except (Denied, ValueError, TypeError, RecursionError):
                    raise ProtocolError("Invalid frame") from None
                if not isinstance(data, dict):
                    raise ProtocolError("Invalid frame")
                if not str(data.get("type", "")).startswith("management."):
                    await asyncio.wait_for(self.inbox.put(raw), 5)
                    continue
                f = parse(raw, CentralFrames)
                if f.session != self.session:
                    raise ProtocolError("Wrong session")
                if isinstance(f, SessionFence):
                    if self.fence is not None or f.machine != self.machine:
                        raise ProtocolError("Invalid session fence")
                    self.fence = Fence(f.server, f.account, f.machine, f.session, f.generation, f.epoch)
                elif isinstance(f, (Deliver,EmergencyDeliver)):
                    op = f.validated()
                    if op.fence != self.fence or op.id in self.jobs or len(self.jobs)>=3:
                        raise ProtocolError("Invalid delivery")
                    safety=isinstance(f,EmergencyDeliver)
                    if safety:
                        # Cancel remote routine attempts, keep their durable
                        # uncertainty; stop adapter still verifies safe idle.
                        for task in list(self.jobs.values()):
                            task.cancel()
                        await asyncio.gather(*list(self.jobs.values()),return_exceptions=True)
                    self.jobs[op.id] = asyncio.create_task(self.execute(op,safety))
                elif isinstance(f, Reconcile):
                    op=f.validated()
                    old=op.fence
                    if self.fence is None or (old.machine,old.server,old.account) != (
                        self.fence.machine,self.fence.server,self.fence.account) or op.id in self.jobs or len(self.jobs)>=2:
                        raise ProtocolError("Invalid reconciliation")
                    self.jobs[op.id]=asyncio.create_task(self.reconcile(op))
                elif isinstance(f, ManualResolve):
                    if self.recovery is None or self.fence is None:
                        raise ProtocolError("Recovery unavailable")
                    incident=self.recovery.read()
                    if not incident or incident["id"]!=f.id or f.id in self.jobs or len(self.jobs)>=3:
                        raise ProtocolError("Invalid incident")
                    self.jobs[f.id]=asyncio.create_task(self.manual_resolve(f.id))
                elif isinstance(f, AuthorityReply):
                    pending = self.pending.get(f.correlation)
                    if not pending or pending[0] != f.id or pending[1].done():
                        raise ProtocolError("Invalid authority reply")
                    pending[1].set_result(f.allowed)
                elif isinstance(f, Abort):
                    if f.id in self.jobs:
                        self.jobs[f.id].cancel()
        finally:
            self.closed = True
            for task in list(self.jobs.values()):
                task.cancel()
            await asyncio.gather(*list(self.jobs.values()), return_exceptions=True)
            # Unblock inference loop if transport closes.
            while not self.inbox.empty():
                self.inbox.get_nowait()
            self.inbox.put_nowait(None)

    async def telemetry(self):
        with Sampler(self.path, interval=lambda: 2 if self.adapter.gate.task is not None or self.jobs else 15) as sampler:
            seq = 0
            last = 0
            loop = asyncio.get_running_loop()
            while not self.closed:
                resources = sampler.snapshot()
                active = self.adapter.gate.task is not None or bool(self.jobs)
                if resources and loop.time() - last >= (2 if active else 15):
                    status, idle, capacity = "unknown", False, {}
                    try:
                        if hasattr(self.adapter, "supervisor"):
                            status = await asyncio.to_thread(self.adapter.supervisor.observe)
                            idle = self.adapter.gate.idle()
                            capacity = await asyncio.to_thread(self.adapter.capacity)
                    except Exception:
                        status, idle, capacity = "unknown", False, {}
                    progress = getattr(self.adapter, "progress", None)
                    value = None
                    if progress and progress.get("id") in self.jobs:
                        value = Progress.model_validate({k: v for k, v in progress.items()
                            if k in ("id", "phase", "total_bytes", "completed_bytes")})
                    await self.emit(Telemetry(session=self.session, seq=seq, resources=resources,
                        runtime=status, idle=idle, disk_free=capacity.get("disk_free"),
                        memory_available=capacity.get("memory_available"), progress=value))
                    seq += 1
                    last = loop.time()
                await asyncio.sleep(.25)

    async def manual_resolve(self,ident):
        try:
            await self.recovery.resolve(self.fence,manual=True)
        except Exception:
            pass
        finally:
            self.jobs.pop(ident,None)

    async def recovery_loop(self):
        if self.recovery is None:
            return
        authority = IncidentAuthority(self)
        self.recovery.authority = authority
        try:
            while not self.closed:
                try:
                    if self.fence is not None:
                        incident = self.recovery.read()
                        if incident and incident["state"] in ("waiting", "suppressed"):
                            if incident["fence"] != asdict(self.fence):
                                await self.recovery.bind(self.fence)
                            elif incident["fence"] == asdict(self.fence):
                                await authority.detect(incident)
                            await self.recovery.attempt(self.fence)
                        incident = self.recovery.read()
                        if incident and incident["state"] == "validating" and incident["fence"] == asdict(self.fence):
                            await self.recovery.resolve(self.fence)
                        if incident and incident["state"] == "critical" and incident["fence"]:
                            prior = Fence(**incident["fence"])
                            if (prior.server, prior.account, prior.machine) == (self.fence.server, self.fence.account, self.fence.machine):
                                await authority.failure(incident, self.fence)
                except Exception:
                    pass
                await asyncio.sleep(1)
        finally:
            self.recovery.authority = None


class IncidentAuthority:
    def __init__(self, link):
        self.link = link

    async def ask(self, incident, action, *, evidence=None, observation=None):
        link = self.link
        if link.closed or link.fence is None:
            return False
        correlation = secrets.token_hex(16)
        fut = asyncio.get_running_loop().create_future()
        ident = incident["id"]
        link.pending[correlation] = (ident, fut)
        try:
            await link.emit(RecoveryRequest(session=link.session, id=ident,
                correlation=correlation, action=action, generation=link.fence.generation,
                epoch=link.fence.epoch, suppression=incident["suppression"],
                outcome=incident["outcome"] if incident["outcome"] in
                    ("restart_failed", "readiness_failed", "uncertain") else None,
                evidence=evidence, observation=observation))
            async with asyncio.timeout(4):
                return await fut
        finally:
            link.pending.pop(correlation, None)

    async def detect(self, incident):
        return await self.ask(incident, "detect")

    async def authorize(self, incident, fence):
        return fence == self.link.fence and await self.ask(incident, "authorize")

    async def claim(self, incident, fence):
        return fence == self.link.fence and await self.ask(incident, "claim")

    async def validate(self, incident, fence):
        return fence == self.link.fence and await self.ask(incident, "validate", evidence=incident["evidence"])

    async def failure(self, incident, fence):
        return fence == self.link.fence and await self.ask(incident, "failure")

    async def resolve(self, incident, fence, evidence, manual):
        from .policy import inventory
        if fence != self.link.fence:
            return False
        items = await inventory(self.link.adapter.runtime)
        return await self.ask(incident, "manual_resolve" if manual else "resolve", evidence=evidence,
            observation=dict(seq=0, reachable=True, idle=self.link.adapter.gate.idle(), artifacts=items))
