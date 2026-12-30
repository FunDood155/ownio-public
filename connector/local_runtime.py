"""Scoped local process and Ollama operations. No generic command or URL executor."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from uuid import UUID

import psutil

from gateway.state import atomic, read_private
from playgrounds.terminal.ollama import OllamaClient
from playgrounds.terminal.session import Model, remote_model
from .local_state import absolute
from .management import Denied, canonical, digest, require, tag, decode

PORT = 11434
RESERVE = 512 * 1024**2


class NativeProcesses:
    """Explicit executable, fixed loopback listener, process creation identity.

    A process handed to us by name or port alone is never owned. psutil's
    terminate checks PID reuse; a wrong/unobservable listener fails closed.
    """

    def __init__(self):
        self.child = None

    def boot(self):
        return int(psutil.boot_time())

    def start(self, exe, model_dir):
        keys = (
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "PATH",
            "LANG",
            "LD_LIBRARY_PATH",
        )
        env = {k: os.environ[k] for k in keys if k in os.environ}
        env.update(
            OLLAMA_HOST="127.0.0.1:11434",
            OLLAMA_MODELS=str(model_dir),
            OLLAMA_NUM_PARALLEL="1",
            OLLAMA_MAX_LOADED_MODELS="1",
            OLLAMA_NO_CLOUD="1",
        )
        proc = subprocess.Popen(
            [str(exe), "serve"],
            cwd=str(exe.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            creationflags=(
                (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
                if os.name == "nt"
                else 0
            ),
            start_new_session=os.name != "nt",
        )
        self.child = proc
        p = psutil.Process(proc.pid)
        return {
            "pid": p.pid,
            "created": p.create_time(),
            "exe": str(exe),
            "boot": self.boot(),
        }

    def process(self, identity):
        try:
            if (
                self.child is not None
                and self.child.pid == identity["pid"]
                and self.child.poll() is not None
            ):
                return None
            p = psutil.Process(identity["pid"])
            if (
                p.create_time() != identity["created"]
                or p.status() == psutil.STATUS_ZOMBIE
            ):
                return None
            require(
                os.path.normcase(p.exe()) == os.path.normcase(identity["exe"]), "fenced"
            )
            args = p.cmdline()
            require(len(args) == 2 and args[1] == "serve", "fenced")
            require(p.username() == psutil.Process().username(), "fenced")
            return p
        except psutil.NoSuchProcess:
            return None
        except psutil.Error:
            raise Denied("not_ready") from None

    def listeners(self):
        try:
            rows = [
                (c.laddr.ip, c.pid)
                for c in psutil.net_connections(kind="tcp")
                if c.status == psutil.CONN_LISTEN and c.laddr.port == PORT
            ]
            # Some OSes hide other users' PID/listener details. A successful
            # connection without an observed listener is an unknown conflict.
            if not rows:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(0.2)
                    if sock.connect_ex(("127.0.0.1", PORT)) == 0:
                        return [("unknown", None)]
            return rows
        except (OSError, psutil.Error):
            raise Denied("not_ready") from None

    def terminate(self, identity):
        p = self.process(identity)
        require(p is not None, "fenced")
        p.terminate()  # psutil verifies create-time/PID reuse on signal


class Supervisor:
    def __init__(self, state, processes=None, *, sleep=asyncio.sleep, clock=time.time):
        self.state = state
        self.processes = processes or NativeProcesses()
        self.path = state.root / "managed-process.json"
        self.sleep, self.clock = sleep, clock

    def record(self):
        if not os.path.lexists(self.path):
            return {"state": "stopped", "identity": None}
        d = decode(read_private(self.path, 16384))
        require(
            isinstance(d, dict)
            and set(d) == {"state", "identity"}
            and d["state"] in ("launch_pending", "running", "stopped"),
            "not_ready",
        )
        if d["state"] == "running":
            i = d["identity"]
            require(
                isinstance(i, dict)
                and set(i) == {"pid", "created", "exe", "boot"}
                and type(i["pid"]) is int
                and i["pid"] > 0
                and type(i["created"]) in (int, float)
                and 0 < i["created"] < 10**11
                and type(i["boot"]) is int
                and i["boot"] > 0
                and isinstance(i["exe"], str)
                and Path(i["exe"]).is_absolute(),
                "not_ready",
            )
        else:
            require(d["identity"] is None, "not_ready")
        return d

    def save(self, status, identity=None):
        atomic(self.path, canonical({"state": status, "identity": identity}))

    def observe(self):
        d = self.record()
        rows = self.processes.listeners()
        if d["state"] == "launch_pending":
            return "uncertain"
        ident = d["identity"]
        # A normal host reboot is not evidence of a managed crash. Windows
        # boot_time can vary slightly between measurements; tolerate 2 seconds.
        if ident is not None and abs(self.processes.boot() - ident["boot"]) > 2:
            return "external" if rows else "stopped"
        if ident is not None and self.processes.process(ident) is not None:
            if not rows:
                return "starting"
            if rows == [("127.0.0.1", ident["pid"])]:
                return "running"
            return "conflict"
        if rows:
            return "external"
        return "crashed" if ident is not None else "stopped"

    def owned(self):
        require(self.observe() == "running", "not_ready")
        return self.record()["identity"]

    async def start(self, runtime, before_effect, recheck):
        p = self.state.check("runtime.start")
        current = self.observe()
        if current == "running":
            observed = await self.verify(runtime)
            await before_effect()
            self.state.change(stopped=False)
            return observed
        require(current in ("stopped", "crashed"), "not_ready")
        exe = absolute(p["executable"])
        model_dir = absolute(p["model_dir"], directory=True)
        require(
            exe.name.lower() in ("ollama", "ollama.exe") and os.access(exe, os.X_OK)
        )
        await before_effect()
        require(self.observe() in ("stopped", "crashed"), "busy")
        self.save("launch_pending")  # durable before spawn; no blind retry if lost
        self.state.change(stopped=False)
        ident = self.processes.start(exe, model_dir)
        self.save("running", ident)
        for _ in range(30):
            await recheck()
            status = self.observe()
            if status == "running":
                try:
                    return await self.verify(runtime)
                except Exception:
                    pass
            elif status != "starting":
                break
            await self.sleep(0.5)
        raise Denied("verification_failed")

    async def verify(self, runtime):
        ident = self.owned()
        version = (await runtime.metadata("/api/version")).get("version")
        require(
            isinstance(version, str) and 0 < len(version) <= 64, "verification_failed"
        )
        rows = await artifacts(runtime)
        resident = await runtime.resident()
        require(
            not runtime.recovery
            and not os.path.lexists(runtime.marker)
            and (resident is None or resident == runtime.managed),
            "not_ready",
        )
        self.owned()
        # Evidence is bounded and no prompt/response/credential or raw upstream error.
        return {
            "verified": True,
            "runtime": "running",
            "idle": True,
            "inventory": [[k, v["digest"]] for k, v in sorted(rows.items())],
            "identity": ident["created"],
            "resident": resident,
        }

    async def stop(self, runtime, before_effect, recheck):
        status = self.observe()
        require(status in ("running", "starting", "stopped", "crashed"), "not_ready")
        require(
            not runtime.recovery and not os.path.lexists(runtime.marker), "not_ready"
        )
        if status in ("running", "starting"):
            ident = self.record()["identity"]
            if status == "running":
                resident = await runtime.resident()
                require(resident is None or resident == runtime.managed, "busy")
            else:
                # A starting process has not yet established listener identity.
                raise Denied("not_ready")
            await before_effect()
            self.state.change(stopped=True)  # intentional even if terminate fails
            require(self.owned() == ident, "fenced")
            self.processes.terminate(ident)
            for _ in range(30):
                await recheck()
                status = self.observe()
                if status == "crashed":
                    break
                require(status in ("running", "starting"), "verification_failed")
                await self.sleep(0.5)
            else:
                raise Denied("verification_failed")
        else:
            await before_effect()
            self.state.change(stopped=True)
        require(self.observe() in ("stopped", "crashed"), "verification_failed")
        self.save("stopped")
        runtime.managed = None
        return {"verified": True, "runtime": "stopped", "idle": True}


async def artifacts(runtime):
    rows = (await runtime.metadata("/api/tags")).get("models")
    require(isinstance(rows, list) and len(rows) <= 256, "verification_failed")
    out = {}
    for row in rows:
        require(isinstance(row, dict), "verification_failed")
        model = Model.from_api(row)
        require(model.name not in out, "verification_failed")
        if model.remote:
            continue
        raw = row.get("digest")
        require(isinstance(raw, str), "verification_failed")
        d = digest("sha256:" + raw.removeprefix("sha256:"))
        size = row.get("size")
        out[model.name] = {
            "digest": d,
            "size": size if type(size) is int and size > 0 else None,
        }
    return out


class JobGate:
    """Single local runtime lease; cancellation bypasses routine management.

    Transport owns the inference task and terminal accounting; we never clear
    Runtime.inflight or equate cancellation request with safe settlement.
    """

    def __init__(
        self, runtime, preferences, journal, *, service=False, supervisor=None
    ):
        self.runtime, self.preferences, self.journal = runtime, preferences, journal
        self.service, self.supervisor = service, supervisor
        self.job = self.task = None
        self.routine = False
        self.recovery_block = False

    def available(self):
        p = self.preferences.read()
        if p["executable"] is not None and self.supervisor is not None:
            try:
                if self.supervisor.observe() != "running":
                    return False
            except Exception:
                return False
        return not (
            p["emergency"]
            or (self.service and p["service_stop"])
            or (p["executable"] is not None and (p["stopped"] or not p["consent"]))
            or self.routine
            or self.recovery_block
            or self.journal.fenced()
            or self.runtime.recovery
            or os.path.lexists(self.runtime.marker)
        )

    def active_allowed(self, job):
        p = self.preferences.read()
        require(
            self.job == str(UUID(job))
            and not p["emergency"]
            and (p["executable"] is None or p["consent"] and not p["stopped"]),
            "fenced",
        )
        if p["executable"] is not None and self.supervisor is not None:
            self.supervisor.owned()

    def attach(self, job, task):
        require(self.available() and self.task is None, "busy")
        self.job, self.task = str(UUID(job)), task

    def detach(self, task):
        if self.task is task:
            self.job = self.task = None

    def idle(self):
        return (
            self.task is None
            and not self.runtime.recovery
            and not os.path.lexists(self.runtime.marker)
        )

    async def cancel(self, job, before_effect):
        require(
            self.job == job and self.task is not None and not self.task.done(),
            "invalid_target",
        )
        task = self.task
        await before_effect()
        require(
            self.task is task and self.job == job and not task.done(), "invalid_target"
        )
        require(task.cancel(), "invalid_target")
        await asyncio.gather(task, return_exceptions=True)
        require(task.cancelled(), "verification_failed")
        # Do not detach: transport is responsible for settlement/evidence.
        require(
            not self.runtime.recovery and not os.path.lexists(self.runtime.marker),
            "verification_failed",
        )
        return {"verified": True, "cancelled_job": job, "local_execution_stopped": True}


class Adapter:
    def __init__(self, state, supervisor, runtime, gate, *, capacity=None):
        self.state, self.supervisor, self.runtime, self.gate = (
            state,
            supervisor,
            runtime,
            gate,
        )
        self.capacity = capacity or self.measure
        self.progress = None

    def check_consent(self, cmd):
        self.state.check(cmd)

    def measure(self):
        p = self.state.read()
        try:
            path = absolute(p["model_dir"], directory=True)
            return {
                "disk_free": psutil.disk_usage(str(path)).free,
                "memory_available": psutil.virtual_memory().available,
            }
        except Exception:
            return {"disk_free": None, "memory_available": None}

    def preflight(self, model_bytes=None):
        c = self.capacity()
        disk, mem = c.get("disk_free"), c.get("memory_available")
        known = type(model_bytes) is int and model_bytes > 0
        return {
            "disk_free": disk,
            "memory_available": mem,
            "expected_bytes": model_bytes if known else None,
            "disk_safe": (
                disk >= model_bytes + RESERVE if known and type(disk) is int else None
            ),
            "memory_safe": (
                mem >= model_bytes + RESERVE if known and type(mem) is int else None
            ),
            "warning": "estimate_only" if known else "requirements_unknown",
            "confirmation_required": True,
        }

    async def perform(self, op, before_effect, recheck):
        self.check_consent(op.operation)
        if op.operation == "inference.cancel":
            return await self.gate.cancel(op.job, before_effect)
        require(not self.gate.routine, "busy")
        self.gate.routine = True
        self.progress = {"id": op.id, "operation": op.operation, "phase": "draining"}
        try:
            # Existing inference can finish naturally, but new jobs stay fenced.
            for _ in range(20):
                if self.gate.idle():
                    break
                await recheck()
                await asyncio.sleep(0.25)
            require(self.gate.idle(), "busy")
            self.progress = {"id": op.id, "operation": op.operation, "phase": "executing"}
            if op.operation == "runtime.start":
                return await self.supervisor.start(self.runtime, before_effect, recheck)
            if op.operation == "runtime.stop":
                return await self.supervisor.stop(self.runtime, before_effect, recheck)
            if op.operation == "runtime.restart":
                await self.supervisor.stop(self.runtime, before_effect, recheck)
                await recheck()
                return await self.supervisor.start(self.runtime, before_effect, recheck)
            return await self.model(op, before_effect, recheck)
        finally:
            self.gate.routine = False
            self.progress = None

    async def model(self, op, before_effect, recheck):
        self.supervisor.owned()
        name = tag(op.runtime_tag)
        p = self.state.read()
        require(not name.lower().endswith((":cloud", "-cloud")), "policy_denied")
        namespace = name.split("/")[0] if "/" in name else "library"
        require(namespace == "library" or namespace in p["namespaces"], "policy_denied")
        rows = await artifacts(self.runtime)
        current = rows.get(name)
        resident = await self.runtime.resident()
        require(resident is None or resident == self.runtime.managed, "busy")

        async def effect():
            await before_effect()
            require(self.gate.idle(), "busy")
            self.supervisor.owned()

        if op.operation == "model.download":
            if current:
                require(
                    op.artifact_digest in (None, current["digest"]), "invalid_target"
                )
                return {
                    "verified": True,
                    "observed_digest": current["digest"],
                    "existing": True,
                }
            # Do not overwrite an installed remote/cloud artifact hidden from
            # the local inventory; names can alias library/foo and foo.
            all_models = await self.runtime.models("/api/tags")
            require(
                not any(m.name == name and m.remote for m in all_models),
                "policy_denied",
            )
            info = self.preflight(op.expected_bytes)
            require(
                info["disk_safe"] is True and info["memory_safe"] is True,
                "policy_denied",
            )
            await effect()
            # Only trusted local Ollama registry name. Never insecure or arbitrary URL.
            done = False
            layers = {}
            async with self.runtime.client.stream(
                "POST",
                "/api/pull",
                json={"model": name, "stream": True, "insecure": False},
            ) as response:
                response.raise_for_status()
                async for event in OllamaClient._events(response):
                    await recheck()
                    self.supervisor.owned()
                    require("error" not in event, "runtime_error")
                    total, completed = event.get("total"), event.get("completed")
                    if total is not None or completed is not None:
                        require(
                            type(total) is int
                            and type(completed) is int
                            and 0 <= completed <= total <= op.expected_bytes,
                            "policy_denied",
                        )
                        layer = event.get("digest", "anonymous")
                        if layer != "anonymous":
                            digest(layer)
                        layers[layer] = max(total, layers.get(layer, 0))
                        require(
                            len(layers) <= 256
                            and sum(layers.values()) <= op.expected_bytes,
                            "policy_denied",
                        )
                        free = self.capacity().get("disk_free")
                        require(type(free) is int and free >= RESERVE, "policy_denied")
                        self.progress = {
                            "id": op.id,
                            "operation": op.operation,
                            "phase": "executing",
                            "completed_bytes": completed,
                            "total_bytes": total,
                        }
                    if event.get("status") == "success":
                        done = True
            require(done, "verification_failed")
            seen = (await artifacts(self.runtime)).get(name)
            require(
                seen is not None
                and seen["size"] is not None
                and seen["size"] <= op.expected_bytes
                and op.artifact_digest in (None, seen["digest"]),
                "verification_failed",
            )
            return {
                "verified": True,
                "observed_digest": seen["digest"],
                "existing": False,
            }
        require(
            current is not None and current["digest"] == op.artifact_digest,
            "invalid_target",
        )
        info = await self.runtime.metadata("/api/show", {"model": name})
        require(not remote_model(info), "policy_denied")
        if op.operation == "model.load":
            require(resident in (None, name), "busy")
            require(
                self.preflight(current["size"])["memory_safe"] is True, "policy_denied"
            )
            await effect()
            require(
                (await artifacts(self.runtime)).get(name) == current, "invalid_target"
            )
            await recheck()
            self.supervisor.owned()
            if resident is None:
                await self.runtime.transition(name, True)  # empty prompt; no inference
            require(await self.runtime.resident() == name, "verification_failed")
            loaded = (await self.runtime.metadata("/api/ps"))["models"]
            require(
                len(loaded) == 1
                and loaded[0].get("digest")
                in (op.artifact_digest, op.artifact_digest[7:]),
                "verification_failed",
            )
        elif op.operation == "model.unload":
            require(resident in (None, name), "busy")
            await effect()
            await recheck()
            self.supervisor.owned()
            if resident == name:
                await self.runtime.transition(name, False)
            require(await self.runtime.resident() is None, "verification_failed")
            require(
                (await artifacts(self.runtime)).get(name) == current,
                "verification_failed",
            )
        elif op.operation == "model.delete":
            require(resident is None, "busy")
            await effect()
            require(
                (await artifacts(self.runtime)).get(name) == current
                and await self.runtime.resident() is None,
                "invalid_target",
            )
            await recheck()
            self.supervisor.owned()
            async with self.runtime.client.stream(
                "DELETE", "/api/delete", json={"model": name}
            ) as response:
                response.raise_for_status()
                await OllamaClient._body(response, 65536)
            after = await artifacts(self.runtime)
            require(
                name not in after
                and all(after.get(k) == v for k, v in rows.items() if k != name),
                "verification_failed",
            )
        else:
            raise Denied("invalid_target")
        self.supervisor.owned()
        return {
            "verified": True,
            "tag": name,
            "artifact": current["digest"],
            "operation": op.operation,
        }

    async def reconciliation_evidence(self, op):
        require(self.gate.idle() and not self.gate.routine, "busy")
        status = self.supervisor.observe()
        # A healthy listener or inventory cannot prove an interrupted pull or
        # transition has stopped. Require observed absence of owned process and
        # any listener, and preserve unresolved inference markers.
        require(status == "stopped" or status == "crashed", "not_ready")
        return {
            "idle": True,
            "runtime": status,
            "operation": op.id,
            "inventory_known": False,
        }

    async def snapshot(self):
        try:
            status = self.supervisor.observe()
            # An external runtime may be used by the existing foreground flow,
            # but this manager cannot alter it or claim it ready.
            rows = (
                await artifacts(self.runtime)
                if status in ("running", "external")
                else {}
            )
            resident = (
                await self.runtime.resident()
                if status in ("running", "external")
                else None
            )
            inventory = [
                {
                    "tag": k,
                    "digest": v["digest"],
                    "size": v["size"],
                    "resident": k == resident,
                }
                for k, v in sorted(rows.items())
            ]
        except Exception:
            status, inventory = "unknown", None
        p = self.state.read()
        return {
            "runtime": status,
            "inventory": inventory,
            "consent": p["consent"],
            "emergency": p["emergency"],
            "intentional_stop": p["stopped"],
            "busy": self.gate.task is not None,
            "draining": self.gate.routine,
            "recovery_block": self.gate.recovery_block,
            "progress": self.progress,
            "idle": self.gate.idle(),
        }
