"""Explicit background service entry point and local-owner request mailbox.

Neither this module nor service-run installs/starts a native service or an
Ollama process on import. The 016 wire protocol is unchanged.
"""

from __future__ import annotations
import asyncio
import json
import os
import time
from dataclasses import asdict
from uuid import uuid4

from websockets.exceptions import WebSocketException
from gateway.state import atomic, lock, read_private
from gateway.main import local_runtime
from .agent import retry_delay
from .config import approved_models, load
from .local_state import LocalState
from .local_runtime import Adapter, JobGate, Supervisor
from .management import (
    DEADLINES,
    Denied,
    Executor,
    Fence,
    Journal,
    Operation,
    canonical,
    require,
    uuid_text,
    decode,
)
from .policy import hardware, session
from central.protocol import ProtocolError
from .recovery import Recovery
from .services import Services
from .emergency import Emergency


def local_fence(root):
    # Local records are deliberately not Central IDs / remote DB assertions.
    machine = hardware(root)
    return Fence(machine, machine, machine, "0" * 32, 1, 1)


class LocalAuthority:
    """Same OS owner, protected local mailbox; never use for network messages."""

    def __init__(self, root, op, mailbox=None):
        self.mailbox = mailbox
        self.root = root
        self.fence = local_fence(root)
        self.op = op

    async def authorize(self, op):
        return (
            op == self.op
            and op.fence == self.fence
            and local_fence(self.mailbox.root if self.mailbox else self.root)
            == self.fence
            and (
                self.mailbox is None
                or self.mailbox.read() == op
                and not self.mailbox.cancelled(op)
            )
        )

    async def claim(self, op):
        return await self.authorize(op)


class Mailbox:
    def __init__(self, root, journal, safety=False):
        self.root, self.journal = root, journal
        prefix = "local-safety" if safety else "local"
        self.path = root / (prefix + "-request.json")
        self.cancel_path = root / (prefix + "-cancel.json")
        self.rejection_path = root / (prefix + "-rejected.json")
        self.lock_name = prefix + "-request.lock"

    def read(self):
        if not os.path.lexists(self.path):
            return None
        op = Operation.parse(decode(read_private(self.path, 16384)))
        require(op.fence == local_fence(self.root), "fenced")
        return op

    def cancelled(self, op):
        if not os.path.lexists(self.cancel_path):
            return False
        row = decode(read_private(self.cancel_path, 1024))
        require(set(row) == {"id"})
        return uuid_text(row["id"]) == op.id

    def cancel(self, id):
        uuid_text(id)
        with lock(self.root, self.lock_name, wait=True):
            op = self.read()
            require(op is not None and op.id == id, "invalid_target")
            result = self.journal.lookup(op)
            require(
                result is None or result.state in ("claimed", "executing"),
                "invalid_target",
            )
            atomic(self.cancel_path, canonical({"id": id}))

    def rejection(self, op):
        if not os.path.lexists(self.rejection_path):
            return None
        row = decode(read_private(self.rejection_path, 1024))
        require(set(row) == {"id", "state", "failure"} and row["state"] == "rejected")
        return row if uuid_text(row["id"]) == op.id else None

    def reject(self, op, failure):
        from .management import FAILURES

        require(failure in FAILURES)
        row = {"id": op.id, "state": "rejected", "failure": failure}
        atomic(self.rejection_path, canonical(row))
        return row

    def submit(self, op):
        require(op.fence == local_fence(self.root), "fenced")
        with lock(self.root, self.lock_name, wait=True):
            other = self.read()
            if other:
                result = self.journal.lookup(other)
                require(
                    result is not None
                    and result.state in ("succeeded", "failed", "cancelled")
                    or result is None
                    and (
                        time.time() >= other.expires
                        or self.cancelled(other)
                        or self.rejection(other) is not None
                    ),
                    "busy",
                )
            atomic(self.path, canonical(asdict(op)))

    def status(self):
        op = self.read()
        if not op:
            return None
        result = self.journal.lookup(op)
        if result is None and self.rejection(op):
            return self.rejection(op)
        return (
            {**asdict(result), "cancellation_requested": self.cancelled(op)}
            if result
            else {
                "id": op.id,
                "state": (
                    "cancelled_before_claim"
                    if self.cancelled(op)
                    else "expired" if time.time() >= op.expires else "received"
                ),
            }
        )


async def components(root, runtime_root):
    # Kept as an async context manager by caller; construction itself has no IO
    # to Ollama, Central, or service managers.
    state = LocalState(root)
    journal = Journal(root)
    journal.recover()
    return state, journal


async def local_operation(state, journal, adapter, op):
    mailbox = Mailbox(state.root, journal, safety=op.operation == "inference.cancel")
    task = asyncio.create_task(
        Executor(journal, adapter, LocalAuthority(state.root, op, mailbox)).execute(op)
    )
    try:
        while not task.done():
            await asyncio.wait([task], timeout=0.2)
            if not task.done() and mailbox.cancelled(op):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return journal.lookup(op)
        return await task
    except Denied as error:
        if journal.lookup(op) is None:
            mailbox.reject(op, error.code)
            return None
        raise
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def managed_session(root, runtime_root, *, service=False, extra=()):
    state, journal = await components(root, runtime_root)
    if service:
        Services(state).enter()
    async with local_runtime(
        runtime_root, None, approved=approved_models(root)
    ) as runtime:
        supervisor = Supervisor(state)
        gate = JobGate(runtime, state, journal, service=service, supervisor=supervisor)
        adapter = Adapter(state, supervisor, runtime, gate)
        recovery = Recovery(state, supervisor, runtime, gate)
        recovery.recover()
        emergency = Emergency(state, adapter)
        emergency.recover()
        mailbox = Mailbox(root, journal)
        safety = Mailbox(root, journal, safety=True)
        stopping = asyncio.Event()
        online = False

        async def connect_loop():
            nonlocal online
            attempt = 0
            while not stopping.is_set():
                start = time.monotonic()
                try:
                    url, tls, token = load(root)  # fresh protected credential
                    await session(
                        root,
                        url,
                        tls,
                        token,
                        runtime,
                        extra,
                        gate=gate,
                        adapter=adapter,
                        journal=journal,
                        recovery=recovery,
                        connected=lambda status: set_online(status),
                    )
                except (OSError, TimeoutError, WebSocketException, ValueError, ProtocolError):
                    pass
                finally:
                    online = False
                if time.monotonic() - start >= 25:
                    attempt = 0
                await asyncio.sleep(retry_delay(attempt))
                attempt = min(attempt + 1, 5)

        def set_online(status):
            nonlocal online
            online = status

        async def monitor():
            command = None
            command_op = None
            safety_task = None
            try:
                while True:
                    p = state.read()
                    if (
                        (p["emergency"] or not p["consent"])
                        and command is not None
                        and command_op not in ("runtime.stop", "inference.cancel")
                    ):
                        command.cancel()
                        await asyncio.gather(command, return_exceptions=True)
                        command = None
                    if p["emergency"] and gate.task and not gate.task.done():
                        # Only this exact local inference task; no process kill.
                        gate.task.cancel()
                    if command is not None and command.done():
                        await asyncio.gather(command, return_exceptions=True)
                        command = None
                    if safety_task is not None and safety_task.done():
                        await asyncio.gather(safety_task, return_exceptions=True)
                        safety_task = None
                    cancel = safety.read()
                    if (
                        safety_task is None
                        and cancel
                        and time.time() < cancel.expires
                        and journal.lookup(cancel) is None
                        and not safety.rejection(cancel)
                        and not safety.cancelled(cancel)
                    ):
                        safety_task = asyncio.create_task(
                            local_operation(state, journal, adapter, cancel)
                        )
                    if service and p["service_stop"]:
                        # Immediately gate new jobs; drain current work naturally.
                        # An unresolved Runtime marker remains durable after exit.
                        if command is not None:
                            command.cancel()
                            await asyncio.gather(command, return_exceptions=True)
                            command = None
                        if gate.task is None:
                            stopping.set()
                            return
                    elif command is None:
                        op = mailbox.read()
                        if (
                            op
                            and time.time() < op.expires
                            and journal.lookup(op) is None
                            and not mailbox.cancelled(op)
                            and not mailbox.rejection(op)
                            and (
                                not p["emergency"]
                                or op.operation in ("runtime.stop", "inference.cancel")
                            )
                        ):
                            command_op = op.operation
                            command = asyncio.create_task(
                                local_operation(state, journal, adapter, op)
                            )
                    if not gate.routine:
                        # No 018 authority yet: observe a crash, retain an incident,
                        # never automatically restart on a bare 016 connection.
                        await recovery.detect()
                        if command is None:
                            await emergency.stop_if_safe()
                    status = {
                        "busy": gate.task is not None,
                        "draining": gate.routine,
                        "progress": adapter.progress,
                    }
                    if gate.task is None and not gate.routine:
                        try:
                            async with asyncio.timeout(2):
                                status = await adapter.snapshot()
                        except TimeoutError:
                            status.update(runtime="unknown", inventory=None)
                    status.update(
                        safety_operation=safety.status(),
                        connected=online,
                        observed_at=time.time(),
                        operation=mailbox.status(),
                        incident=recovery.read(),
                        emergency_stop=emergency.read(),
                    )
                    atomic(root / "local-status.json", canonical(status))
                    await asyncio.sleep(0.5)
            finally:
                if command is not None:
                    command.cancel()
                    await asyncio.gather(command, return_exceptions=True)
                if safety_task is not None:
                    safety_task.cancel()
                    await asyncio.gather(safety_task, return_exceptions=True)

        tasks = [asyncio.create_task(connect_loop()), asyncio.create_task(monitor())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                t.result()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            atomic(
                root / "local-status.json",
                canonical(
                    {
                        "connected": False,
                        "observed_at": time.time(),
                        "stopped": True,
                        "operation": mailbox.status(),
                        "incident": recovery.read(),
                    }
                ),
            )


def add_commands(sub):
    setup = sub.add_parser(
        "local-setup",
        help="Explicitly authorize same-user Ollama management while stopped",
    )
    setup.add_argument("--ollama", required=True)
    setup.add_argument("--model-dir", required=True)
    setup.add_argument("--namespace", action="append", default=[])
    setup.add_argument("--consent", action="store_true", required=True)
    service = sub.add_parser("service")
    service.add_argument(
        "command",
        choices=(
            "install",
            "enable",
            "disable",
            "start",
            "stop",
            "status",
            "uninstall",
        ),
    )
    service.add_argument("--confirm", action="store_true")
    sub.add_parser(
        "service-run", help="Native service entry point (requires setup/start ticket)"
    )
    consent = sub.add_parser("local-restriction")
    consent.add_argument("command", choices=("emergency", "clear-emergency", "opt-out"))
    consent.add_argument("--confirm", action="store_true", required=True)
    op = sub.add_parser("local-operation")
    op.add_argument("command", choices=tuple(DEADLINES))
    op.add_argument("--tag")
    op.add_argument("--digest")
    op.add_argument("--expected-bytes", type=int)
    op.add_argument("--job")
    op.add_argument("--confirm", action="store_true")
    sub.add_parser("local-cancel").add_argument("id")
    rec = sub.add_parser(
        "local-reconcile",
        help="Reconcile a local uncertain operation only after verified stop",
    )
    rec.add_argument("id")
    rec.add_argument("--confirm", action="store_true", required=True)
    ext = sub.add_parser(
        "local-external",
        help="Opt out of Ownio management after owned runtime is stopped",
    )
    ext.add_argument("--confirm", action="store_true", required=True)
    sub.add_parser("local-status")
    pre = sub.add_parser("local-preflight")
    pre.add_argument("--expected-bytes", type=int)
    return {
        "local-setup",
        "service",
        "service-run",
        "local-restriction",
        "local-operation",
        "local-status",
        "local-preflight",
        "local-cancel",
        "local-reconcile",
        "local-external",
    }


def dispatch(args, root, runtime_root, foreground):
    state = LocalState(root)
    action = args.action
    if action == "service":
        manager = Services(state)
        if args.command == "status":
            print(json.dumps(manager.status()))
            return
        require(args.confirm, "policy_denied")
        # Serializes native service registration/control without holding the
        # instance lock while the manager starts or waits for shutdown.
        with lock(root, "service-admin.lock", wait=True):
            if args.command in ("enable", "disable"):
                manager.enable(args.command == "enable")
            else:
                getattr(manager, args.command)()
        print(
            "Service command accepted; use service status to verify the local instance."
        )
        return
    if action == "local-restriction":
        if args.command == "clear-emergency":
            p = root / "emergency-stop.json"
            if os.path.lexists(p):
                row = decode(read_private(p, 4096))
                require(row["state"] not in ("claimed", "uncertain"), "not_ready")
        changes = {
            "emergency": {
                "emergency": True,
                "stopped": True,
                "emergency_id": (
                    state.read()["emergency_id"]
                    if state.read()["emergency"]
                    else str(uuid4())
                ),
            },
            "clear-emergency": {"emergency": False},
            "opt-out": {"consent": False, "stopped": True},
        }
        state.change(**changes[args.command])
        if args.command == "emergency":
            try:
                with lock(root, "instance"), lock(runtime_root, "instance"):

                    async def stop_offline():
                        journal = Journal(root)
                        journal.recover()
                        async with local_runtime(runtime_root, None) as runtime:
                            supervisor = Supervisor(state)
                            adapter = Adapter(
                                state,
                                supervisor,
                                runtime,
                                JobGate(runtime, state, journal, supervisor=supervisor),
                            )
                            emergency = Emergency(state, adapter)
                            emergency.recover()
                            await emergency.stop_if_safe()

                    asyncio.run(stop_offline())
            except BlockingIOError:
                pass  # active managed Connector observes the independent flag
        print(
            "Local restriction saved. This is not a platform restriction or proof of runtime stop."
        )
        return
    if action == "local-setup":
        with lock(root, "instance"), lock(runtime_root, "instance"):
            load(root)
            hardware(root)
            old = Supervisor(state).record()
            require(old["state"] == "stopped", "busy")
            state.configure(args.ollama, args.model_dir, args.namespace)
        print("Local management authorized. No service or Ollama started.")
        return
    journal = Journal(root)
    mailbox = Mailbox(root, journal)
    if action in ("local-external", "local-reconcile"):
        with lock(root, "instance"), lock(runtime_root, "instance"):
            journal.recover()

            async def local_admin():
                async with local_runtime(runtime_root, None) as runtime:
                    supervisor = Supervisor(state)
                    gate = JobGate(runtime, state, journal, supervisor=supervisor)
                    adapter = Adapter(state, supervisor, runtime, gate)
                    if action == "local-external":
                        recovery = Recovery(state, supervisor, runtime, gate)
                        incident = recovery.recover()
                        require(
                            gate.idle()
                            and not journal.fenced()
                            and (incident is None or incident["state"] == "resolved"),
                            "not_ready",
                        )
                        require(
                            supervisor.observe() == "stopped"
                            or supervisor.record()["state"] == "stopped"
                            and supervisor.observe() == "external",
                            "busy",
                        )
                        supervisor.save("stopped")
                        state.change(
                            consent=False,
                            stopped=True,
                            executable=None,
                            model_dir=None,
                            namespaces=[],
                        )
                        return {"mode": "external", "managed_operations": False}
                    operation = mailbox.read()
                    if operation is None or operation.id != args.id:
                        operation = Mailbox(root, journal, safety=True).read()
                    require(
                        operation is not None and operation.id == args.id,
                        "invalid_target",
                    )
                    result = await Executor(
                        journal, adapter, LocalAuthority(root, operation)
                    ).reconcile(operation)
                    return asdict(result)

            print(json.dumps(asyncio.run(local_admin())))
        return
    if action == "local-cancel":
        mailbox.cancel(args.id)
        print(
            "Local cancellation requested; check local-status for the verified outcome."
        )
        return
    if action == "local-status":
        status = {
            "operation": mailbox.status(),
            "safety_operation": Mailbox(root, journal, safety=True).status(),
            "restrictions": {
                k: state.read()[k]
                for k in ("consent", "startup", "emergency", "stopped", "service_stop")
            },
        }
        if os.path.lexists(root / "local-status.json"):
            status["last_observation"] = decode(
                read_private(root / "local-status.json", 262144)
            )
        # Never confuse stale observation with actual connection status.
        try:
            with lock(root, "instance"):
                active = False
        except BlockingIOError:
            active = True
        status["instance_lease_held"] = active
        status["observation_is_cached"] = True
        last = status.get("last_observation", {})
        status["connection_last_observed"] = (
            last.get("connected")
            if active and 0 <= time.time() - last.get("observed_at", 0) <= 20
            else None
        )
        status["connection"] = None if active else False
        try:
            status["runtime_process"] = Supervisor(state).observe()
        except Exception:
            status["runtime_process"] = "unknown"
        print(json.dumps(status))
        return
    if action == "service-run":
        with lock(root, "instance"), lock(runtime_root, "instance"):
            asyncio.run(
                foreground(
                    managed_session(root, runtime_root, service=True),
                    graceful=lambda: state.change(service_stop=True),
                )
            )
        return
    if action == "local-preflight":

        async def preflight():
            async with local_runtime(runtime_root, None) as runtime:
                adapter = Adapter(
                    state, Supervisor(state), runtime, JobGate(runtime, state, journal)
                )
                print(json.dumps(adapter.preflight(args.expected_bytes)))

        asyncio.run(preflight())
        return
    if action == "local-operation":
        now = time.time()
        op = Operation(
            id=str(uuid4()),
            fence=local_fence(root),
            operation=args.command,
            submitted=now,
            expires=now + 30,
            deadline=now + 30 + DEADLINES[args.command],
            configuration=(
                str(uuid4())
                if args.command.startswith("model.")
                and args.command != "model.download"
                else None
            ),
            job=args.job,
            runtime_tag=args.tag,
            artifact_digest=args.digest,
            confirmed=args.confirm,
            expected_bytes=args.expected_bytes,
        )
        mailbox = Mailbox(root, journal, safety=op.operation == "inference.cancel")
        mailbox.submit(op)
        # If the service is running, its monitor consumes the protected request.
        # Otherwise, the same local owner may execute under both runtime leases.
        try:
            with lock(root, "instance"), lock(runtime_root, "instance"):

                async def offline():
                    journal.recover()
                    async with local_runtime(runtime_root, None) as runtime:
                        supervisor = Supervisor(state)
                        adapter = Adapter(
                            state,
                            supervisor,
                            runtime,
                            JobGate(runtime, state, journal, supervisor=supervisor),
                        )
                        recovery = Recovery(
                            state, adapter.supervisor, runtime, adapter.gate
                        )
                        recovery.recover()
                        await recovery.detect()
                        return await local_operation(state, journal, adapter, op)

                result = asyncio.run(offline())
                print(
                    json.dumps(
                        asdict(result) if result is not None else mailbox.status()
                    )
                )
        except BlockingIOError:
            print(json.dumps({"id": op.id, "state": "received"}))
        return
    raise Denied("invalid_target")
