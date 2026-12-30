import asyncio
import json
import os
import time
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4
import xml.etree.ElementTree as ET

import httpx
import pytest
import pytest_asyncio

from connector.local_runtime import Adapter, JobGate, Supervisor
from connector.local_state import LocalState
from connector.management import (
    DEADLINES,
    Denied,
    Executor,
    Fence,
    Journal,
    Operation,
    Result,
    proof,
)
from connector.recovery import Recovery
from connector.services import LinuxService, Services, Spec, WindowsService, NS
from gateway.inference import Runtime

pytestmark = pytest.mark.asyncio
TAG = "tiny:latest"
D = "sha256:" + "1" * 64
OTHER = "sha256:" + "2" * 64
UID = str(uuid4())


def fence():
    return Fence(UID, str(uuid4()), str(uuid4()), "a" * 32, 1, 1)


def op(command, f=None, **kwargs):
    now = time.time()
    return Operation(
        str(uuid4()),
        f or fence(),
        command,
        now - 1,
        now + 29,
        now + 29 + DEADLINES[command],
        **kwargs
    )


class Authority:
    allowed = True
    claimed = True

    async def authorize(self, op):
        return self.allowed

    async def claim(self, op):
        return self.claimed


class Processes:
    def __init__(self):
        self.identity = None
        self.alive = False
        self.external = False
        self.starts = self.stops = 0
        self.boot_time = 10

    def boot(self):
        return self.boot_time

    def start(self, exe, model_dir):
        self.starts += 1
        self.alive = True
        self.identity = dict(
            pid=123, created=100 + self.starts, exe=str(exe), boot=self.boot()
        )
        return self.identity

    def process(self, identity):
        return self.alive and self.identity == identity or None

    def listeners(self):
        if self.external:
            return [("127.0.0.1", 456)]
        return [("127.0.0.1", 123)] if self.alive else []

    def terminate(self, identity):
        assert self.process(identity)
        self.alive = False
        self.stops += 1


class Ollama:
    def __init__(self, processes):
        self.processes = processes
        self.rows = {}
        self.loaded = None
        self.requests = []
        self.bad_health = False
        self.pull_digest = D
        self.pull_unknown = False

    def response(self, request):
        assert request.url.host == "127.0.0.1" and request.url.port == 11434
        path = request.url.path
        data = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, path, data))
        if not self.processes.alive:
            return httpx.Response(503)

        def artifact(name):
            return {"name": name, "digest": self.rows[name], "size": 100}

        if path == "/api/version":
            return httpx.Response(
                503 if self.bad_health else 200, json={"version": "test"}
            )
        if path == "/api/tags":
            return httpx.Response(
                200, json={"models": [artifact(k) for k in self.rows]}
            )
        if path == "/api/ps":
            return httpx.Response(
                200, json={"models": [artifact(self.loaded)] if self.loaded else []}
            )
        if path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["thinking"]})
        if path == "/api/generate":
            assert "prompt" not in data and "messages" not in data
            self.loaded = data["model"] if data["keep_alive"] else None
            return httpx.Response(200, json={"done": True, "model": data["model"]})
        if path == "/api/pull":
            assert data == {"model": TAG, "stream": True, "insecure": False}
            self.rows[TAG] = self.pull_digest
            return httpx.Response(
                200,
                content=b'{"status":"pulling","total":100,"completed":100}\n'
                + (b"" if self.pull_unknown else b'{"status":"success"}\n'),
            )
        if path == "/api/delete":
            del self.rows[data["model"]]
            return httpx.Response(200, content=b"")
        raise AssertionError(path)


@pytest_asyncio.fixture
async def env(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    state = LocalState(root)
    exe = tmp_path / "path with spaces" / "ollama"
    exe.parent.mkdir()
    exe.write_text("fixture")
    exe.chmod(0o700)
    models = tmp_path / "models"
    models.mkdir()
    state.configure(str(exe), str(models), ["trusted"])
    state.change(service_stop=False)
    journal = Journal(root)
    process = Processes()
    ollama = Ollama(process)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(ollama.response),
        trust_env=False,
        follow_redirects=False,
    ) as client:
        runtime = Runtime(client, root)

        async def no_sleep(_):
            pass

        supervisor = Supervisor(state, process, sleep=no_sleep)
        gate = JobGate(runtime, state, journal)
        adapter = Adapter(
            state,
            supervisor,
            runtime,
            gate,
            capacity=lambda: dict(disk_free=2**40, memory_available=2**40),
        )
        authority = Authority()
        executor = Executor(journal, adapter, authority)
        yield state, journal, process, ollama, runtime, supervisor, gate, adapter, authority, executor


async def start(env):
    r = await env[-1].execute(op("runtime.start"))
    assert r.state == "succeeded"


async def test_start_stop_restart_and_no_replay(env):
    state, journal, process, ollama, runtime, supervisor, gate, adapter, auth, ex = env
    request = op("runtime.start")
    first = await ex.execute(request)
    assert (
        first.state == "succeeded"
        and process.starts == 1
        and not state.read()["stopped"]
    )
    assert await ex.execute(request) == first and process.starts == 1
    with pytest.raises(Denied):
        await ex.execute(replace(request, operation="runtime.stop"))
    assert (await ex.execute(op("runtime.restart"))).state == "succeeded"
    assert process.starts == 2 and process.stops == 1
    assert (await ex.execute(op("runtime.stop"))).state == "succeeded"
    assert (
        supervisor.observe() == "stopped"
        and state.read()["stopped"]
        and not gate.available()
    )


async def test_external_runtime_never_killed(env):
    env[2].external = True
    for cmd in ("runtime.start", "runtime.stop", "runtime.restart"):
        r = await env[-1].execute(op(cmd))
        assert r.state == "failed"
    assert env[2].starts == env[2].stops == 0


async def test_start_health_failure_uncertain_and_replay(env):
    env[3].bad_health = True
    request = op("runtime.start")
    result = await env[-1].execute(request)
    assert result.state == "uncertain" and env[1].fenced()
    assert await env[-1].execute(request) == result
    with pytest.raises(Denied):
        await env[-1].execute(op("runtime.start"))
    assert env[2].starts == 1


async def test_stale_authority_expiry_consent(env):
    state, journal, process, ollama, runtime, supervisor, gate, adapter, auth, ex = env
    auth.allowed = False
    with pytest.raises(Denied):
        await ex.execute(op("runtime.start"))
    auth.allowed = True
    request = op("runtime.start")
    expired = replace(
        request,
        submitted=request.submitted - 200,
        expires=request.expires - 200,
        deadline=request.deadline - 200,
    )
    with pytest.raises(Denied):
        await ex.execute(expired)
    state.change(emergency=True)
    with pytest.raises(Denied):
        await ex.execute(request)
    assert process.starts == 0
    with pytest.raises(Denied):
        await Executor(journal, adapter).execute(request)


async def test_durable_claim_crash_windows_and_mismatch(env):
    state, journal, *_ = env
    cmd = op("runtime.start")
    assert journal.claim(cmd)[1]
    assert not journal.claim(cmd)[1]
    with pytest.raises(Denied):
        journal.claim(replace(cmd, fence=replace(cmd.fence, epoch=2)))
    journal.recover()
    assert journal.lookup(cmd).state == "uncertain"
    assert journal.fenced()
    assert (await env[-1].reconcile(cmd)).state == "failed"
    cmd2 = op("runtime.start")
    journal.claim(cmd2)
    journal.change(Result(cmd2.id, "executing"), "claimed")
    Journal(state.root).recover()
    assert journal.lookup(cmd2).state == "uncertain"


async def test_concurrent_claim_independent_cancel(env):
    journal = env[1]
    cmd = op("runtime.start")
    result = await asyncio.gather(
        *[asyncio.to_thread(journal.claim, cmd) for _ in range(10)]
    )
    assert sum(x[1] for x in result) == 1
    with pytest.raises(Denied):
        journal.claim(
            op("model.unload", configuration=UID, runtime_tag=TAG, artifact_digest=D)
        )
    assert journal.claim(op("inference.cancel", job=UID))[1]


async def test_model_load_unload_delete(env):
    await start(env)
    ollama = env[3]
    ollama.rows.update({TAG: D, "other:latest": OTHER})
    ex = env[-1]
    fields = dict(runtime_tag=TAG, artifact_digest=D, configuration=UID)
    assert (await ex.execute(op("model.load", **fields))).state == "succeeded"
    assert ollama.loaded == TAG
    assert (
        await ex.execute(op("model.delete", confirmed=True, **fields))
    ).state == "failed"
    assert (await ex.execute(op("model.unload", **fields))).state == "succeeded"
    assert ollama.rows[TAG] == D and ollama.loaded is None
    assert (
        await ex.execute(op("model.delete", confirmed=True, **fields))
    ).state == "succeeded"
    assert ollama.rows == {"other:latest": OTHER}


async def test_download_verifies_digest_and_never_auto_pulls(env):
    await start(env)
    ex, ollama = env[-1], env[3]
    fields = dict(runtime_tag=TAG, artifact_digest=D, configuration=UID)
    assert (await ex.execute(op("model.load", **fields))).state == "failed"
    assert not any(x[1] == "/api/pull" for x in ollama.requests)
    with pytest.raises(Denied):
        op("model.download", runtime_tag=TAG, expected_bytes=1000)
    download = op(
        "model.download",
        runtime_tag=TAG,
        expected_bytes=1000,
        confirmed=True,
        artifact_digest=D,
    )
    result = await ex.execute(download)
    assert result.state == "succeeded" and result.observed_digest == D
    assert result.db_step("executing")["observed_digest"] == D
    assert await ex.execute(download) == result
    assert sum(x[1] == "/api/pull" for x in ollama.requests) == 1
    assert ollama.loaded is None


@pytest.mark.parametrize("case", ["digest", "cancel", "disk", "unknown", "namespace"])
async def test_download_fail_closed(env, case):
    await start(env)
    ex, adapter, ollama = env[-1], env[-3], env[3]
    name = TAG
    if case == "digest":
        ollama.pull_digest = OTHER
    if case == "cancel":
        ollama.pull_unknown = True
    if case == "disk":
        adapter.capacity = lambda: dict(disk_free=1, memory_available=1000)
    if case == "unknown":
        adapter.capacity = lambda: dict(disk_free=None, memory_available=None)
    if case == "namespace":
        name = "untrusted/tiny:latest"
    r = await ex.execute(
        op(
            "model.download",
            runtime_tag=name,
            expected_bytes=1000,
            confirmed=True,
            artifact_digest=D,
        )
    )
    assert r.state == ("uncertain" if case in ("digest", "cancel") else "failed")
    assert r.observed_digest is None
    assert env[1].fenced() == (case in ("digest", "cancel"))


@pytest.mark.parametrize(
    "name",
    ["https://evil/a:tag", "../foo:tag", "a/b/c:tag", "a:tag;cmd", "tag", "a:latest\n"],
)
async def test_tags_not_paths(name):
    with pytest.raises(Denied):
        op("model.download", runtime_tag=name, expected_bytes=4, confirmed=True)


async def test_emergency_and_exact_job_cancel(env):
    await start(env)
    state, _, _, _, runtime, _, gate, adapter, _, ex = env
    task = asyncio.create_task(asyncio.sleep(60))
    gate.attach(UID, task)
    wrong = await ex.execute(op("inference.cancel", job=str(uuid4())))
    assert wrong.state == "failed" and not task.done()
    state.change(emergency=True, stopped=True)
    assert not gate.available()
    result = await ex.execute(op("inference.cancel", job=UID))
    assert result.state == "succeeded" and task.cancelled()
    gate.detach(task)
    assert gate.idle() and not gate.available()


class Clock:
    value = 1000

    def __call__(self):
        return self.value


class RecoveryAuthority:
    claims = 0
    allow = True
    resolved = False

    async def detect(self, row):
        return True

    async def authorize(self, row, f):
        return self.allow

    async def claim(self, row, f):
        self.claims += 1
        return True

    async def validate(self, row, f):
        return True

    async def failure(self, row, f):
        return True

    async def resolve(self, row, f, evidence, manual):
        return self.resolved


async def test_recovery_delay_claim_resolution_anti_loop(env):
    await start(env)
    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    f, clock, auth = fence(), Clock(), RecoveryAuthority()
    r = Recovery(state, supervisor, runtime, gate, auth, clock=clock, monotonic=clock)
    process.alive = False
    inc = await r.detect(f)
    assert inc["state"] == "waiting" and gate.recovery_block
    clock.value += 4
    assert (await r.attempt(f))["state"] == "waiting" and process.starts == 1
    clock.value += 1
    assert (await r.attempt(f))["state"] == "validating" and process.starts == 2
    assert (await r.attempt(f))["state"] == "validating" and auth.claims == 1
    with pytest.raises(Denied):
        await r.resolve(f)
    auth.resolved = True
    assert (await r.resolve(f))["state"] == "resolved"
    process.alive = False
    assert (await r.detect(f))["state"] == "suppressed"
    assert process.starts == 2


@pytest.mark.parametrize(
    "reason",
    ["emergency", "stopped", "consent", "revoked", "maintenance", "disconnected"],
)
async def test_recovery_suppression_and_fences(env, reason):
    await start(env)
    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    f, clock, auth = fence(), Clock(), RecoveryAuthority()
    if reason == "disconnected":
        auth = None
    r = Recovery(state, supervisor, runtime, gate, auth, clock=clock, monotonic=clock)
    process.alive = False
    await r.detect(f)
    if reason in ("emergency", "stopped"):
        state.change(**{reason: True})
    elif reason == "consent":
        state.change(consent=False)
    elif reason == "revoked":
        f = replace(f, epoch=2)
    elif reason == "maintenance":
        auth.allow = False
    clock.value += 20
    assert (await r.attempt(f))["state"] in ("waiting", "suppressed")
    assert process.starts == 1 and gate.recovery_block


async def test_recovery_crash_durable_attempt(env):
    await start(env)
    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    clock, auth, f = Clock(), RecoveryAuthority(), fence()
    r = Recovery(state, supervisor, runtime, gate, auth, clock=clock, monotonic=clock)
    process.alive = False
    inc = await r.detect(f)
    inc.update(state="attempting", attempted=True, cycles=1)
    r.save(inc)
    r2 = Recovery(state, supervisor, runtime, gate, auth, clock=clock, monotonic=clock)
    assert r2.recover()["state"] == "critical"
    clock.value += 20
    assert (await r2.attempt(f))["state"] == "critical"
    assert process.starts == 1 and gate.recovery_block


async def test_protected_state_corruption_symlink(env, tmp_path):
    state, journal, *_ = env
    path = state.root / "management.json"
    target = tmp_path / "outside"
    target.write_text("{}")
    path.symlink_to(target)
    with pytest.raises(OSError):
        journal.fenced()
    path.unlink()
    path.write_text('{"bad":{}}')
    path.chmod(0o600)
    with pytest.raises(Denied):
        journal.fenced()
    link = tmp_path / "linked"
    link.symlink_to(state.root, target_is_directory=True)
    with pytest.raises(Denied):
        LocalState(link)


async def test_linux_unit_install_idempotent_and_conflict(tmp_path):
    commands = []
    spec = Spec(
        "/home/test user/venv/bin/python",
        "/home/test user/source",
        "/home/test user/.ownio-connector",
        "1000",
        "ubuntu",
    )
    unit = tmp_path / "ownio-connector.service"
    enabled = False

    def runner(args):
        nonlocal enabled
        commands.append(args)
        if "--property=FragmentPath" in args:
            return str(unit).encode() if unit.exists() else b""
        if "--property=UnitFileState" in args:
            return b"enabled" if enabled else b"disabled"
        if "enable" in args:
            enabled = True
        if "disable" in args:
            enabled = False
        return b""

    manager = LinuxService(spec, unit, runner)
    manager.install()
    manager.install()
    assert unit.read_text() == spec.unit() and "Restart=no" in spec.unit()
    assert (
        '" /' not in spec.unit() and '"/home/test user/venv/bin/python"' in spec.unit()
    )
    manager.enable(True)
    manager.start()
    manager.enable(False)
    unit.write_text("foreign")
    with pytest.raises(Denied):
        manager.uninstall()
    unit.write_text(spec.unit())
    manager.uninstall()
    manager.uninstall()
    assert not unit.exists() and all(
        x[:2] == ["/usr/bin/systemctl", "--user"] for x in commands
    )


async def test_windows_xml_same_account_logon_not_boot(tmp_path):
    spec = Spec(
        r"C:\Users\Test User\venv\python.exe",
        r"C:\Users\Test User\source",
        r"C:\Users\Test User\.ownio-connector",
        "S-1-5-21-123",
        "windows",
    )
    xml = ET.fromstring(spec.xml(True))
    manager = WindowsService(
        spec,
        tmp_path,
        lambda *a, **k: b"",
        executable=r"C:\Windows\System32\schtasks.exe",
    )
    manager.verify(xml)
    ns = {"t": NS}
    assert xml.findtext("t:Triggers/t:LogonTrigger/t:Enabled", namespaces=ns) == "true"
    assert (
        ET.fromstring(spec.xml(False)).findtext(
            "t:Triggers/t:LogonTrigger/t:Enabled", namespaces=ns
        )
        == "false"
    )
    xml.find("t:Principals/t:Principal/t:RunLevel", ns).text = "HighestAvailable"
    with pytest.raises(Denied):
        manager.verify(xml)


async def test_emergency_stop_independent_and_durable(env):
    from connector.emergency import Emergency

    await start(env)
    state, journal, process, _, runtime, supervisor, gate, adapter, *_ = env
    eid = str(uuid4())
    state.change(emergency=True, emergency_id=eid, stopped=True)
    emergency = Emergency(state, adapter)
    result = await emergency.stop_if_safe()
    assert result["state"] == "stopped" and process.stops == 1 and not gate.available()
    assert await Emergency(state, adapter).stop_if_safe() == result
    assert process.stops == 1


async def test_emergency_uncertain_does_not_release_fence(env):
    from connector.emergency import Emergency

    await start(env)
    state, journal, process, _, runtime, supervisor, gate, adapter, *_ = env
    eid = str(uuid4())
    state.change(emergency=True, emergency_id=eid, stopped=True)
    emergency = Emergency(state, adapter)
    emergency.save({"id": eid, "state": "claimed", "evidence": None})
    emergency.recover()
    assert (await emergency.stop_if_safe())["state"] == "uncertain"
    state.change(emergency=False)
    with pytest.raises(Denied):
        state.check("runtime.start")
    assert process.stops == 0


async def test_pid_reuse_is_external_not_ours(env):
    await start(env)
    process = env[2]
    process.identity = dict(process.identity, created=999)
    assert env[5].observe() == "external"
    assert (await env[-1].execute(op("runtime.stop"))).state == "failed"
    assert process.stops == 0


async def test_mailbox_receipt_cancel_independent_safety(env):
    from connector.service_runtime import (
        Mailbox,
        LocalAuthority,
        local_fence,
        local_operation,
    )
    from gateway.state import atomic

    state, journal, _, _, runtime, supervisor, gate, adapter, *_ = env
    atomic(state.root / "machine-id", UID.encode())
    box = Mailbox(state.root, journal)
    safety = Mailbox(state.root, journal, safety=True)
    local = local_fence(state.root)
    routine = op("runtime.start", local)
    box.submit(routine)
    assert box.status()["state"] == "received"
    cancel = op("inference.cancel", local, job=UID)
    safety.submit(cancel)
    assert safety.status()["state"] == "received"
    box.cancel(routine.id)
    assert box.status()["state"] == "cancelled_before_claim"
    next_op = op("runtime.start", local)
    box.submit(next_op)
    assert not await LocalAuthority(state.root, routine, box).authorize(routine)
    assert (
        await local_operation(state, journal, adapter, next_op)
    ).state == "succeeded"
    assert box.status()["state"] == "succeeded"


async def test_service_lifecycle_consent_ticket_conflicts_and_residual_state(
    env, monkeypatch, tmp_path
):
    from gateway.state import atomic, lock
    import connector.services as svc

    state = env[0]
    atomic(state.root / "machine-id", UID.encode())
    monkeypatch.setattr(svc, "load", lambda root: ("mock", None, "synthetic"))
    monkeypatch.setattr(svc, "approved_models", lambda root: [])
    calls = []

    class Manager:
        active = False

        def install(self):
            calls.append("install")

        def verify(self):
            pass

        def enabled(self):
            return self.active

        def enable(self, enabled):
            self.active = enabled
            calls.append(("enable", enabled))

        def start(self):
            calls.append("start")

        def uninstall(self):
            calls.append("uninstall")

    spec = Spec(
        "/home/test/venv/bin/python",
        "/home/test/source",
        str(state.root),
        "1000",
        "ubuntu",
    )
    native = Manager()
    service = Services(state, spec, native, sleeper=lambda _: None)
    service.install()
    assert not state.read()["startup"]
    service.install()
    service.start()
    assert not state.read()["startup"]
    service.enter()
    with pytest.raises(FileNotFoundError):
        service.enter()
    service.enable(True)
    service.enter()
    assert service.status()["native_autostart_enabled"]
    with lock(state.root, "instance"):
        with pytest.raises(Denied):
            service.start()
        with pytest.raises(Denied):
            service.stop()
    assert state.read()["service_stop"]
    service.enable(False)
    service.uninstall()
    assert (state.root / "machine-id").exists() and not service.path.exists()
    assert state.read()["consent"] and not state.read()["startup"]
    service.install()
    with pytest.raises(Denied):
        Services(state, replace(spec, identity="different"), native).read()


async def test_windows_mock_registration_idempotent_and_remove(tmp_path):
    spec = Spec(
        r"C:\Users\Test User\venv\pythonw.exe",
        r"C:\Users\Test User\source",
        r"C:\Users\Test User\.ownio-connector",
        "S-1-5-21-123",
        "windows",
    )
    tmp_path.chmod(0o700)
    registered = None
    calls = []

    def runner(args, missing=False):
        nonlocal registered
        calls.append(args)
        if "/Query" in args:
            return registered
        if "/Create" in args:
            assert registered is None or "/F" in args
            registered = Path(args[args.index("/XML") + 1]).read_bytes()
        if "/Delete" in args:
            registered = None
        return b""

    manager = WindowsService(
        spec, tmp_path, runner, executable=r"C:\Windows\System32\schtasks.exe"
    )
    manager.install()
    manager.install()
    assert manager.enabled() is False
    manager.enable(True)
    manager.start()
    assert manager.enabled()
    manager.enable(False)
    manager.uninstall()
    manager.uninstall()
    assert registered is None and sum("/Create" in a for a in calls) == 3


async def test_linux_install_dependency_and_rollback(tmp_path):
    spec = Spec(
        "/home/test/venv/bin/python",
        "/home/test/source",
        "/home/test/.ownio-connector",
        "1000",
        "ubuntu",
    )
    path = tmp_path / "ownio-connector.service"

    def missing(args):
        raise Denied("not_ready")

    with pytest.raises(Denied):
        LinuxService(spec, path, missing).install()
    assert not path.exists()

    def failure(args):
        if "daemon-reload" in args:
            raise Denied("runtime_error")
        return b""

    with pytest.raises(Denied):
        LinuxService(spec, path, failure).install()
    assert not path.exists()


async def test_recovery_no_attempt_after_readiness_failure(env):
    await start(env)
    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    clock, auth, f = Clock(), RecoveryAuthority(), fence()
    r = Recovery(state, supervisor, runtime, gate, auth, clock=clock, monotonic=clock)
    process.alive = False
    await r.detect(f)
    ollama.bad_health = True
    clock.value += 5
    out = await r.attempt(f)
    assert out["state"] == "critical" and out["attempted"]
    assert (await r.attempt(f))["state"] == "critical" and process.starts == 2


async def test_reboot_does_not_count_as_crash(env):
    await start(env)
    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    process.alive = False
    process.boot_time += 100
    assert supervisor.observe() == "stopped"
    assert await Recovery(state, supervisor, runtime, gate).detect(fence()) is None
    assert process.starts == 1


async def test_emergency_stops_owned_runtime_but_preserves_uncertain_journal(env):
    from connector.emergency import Emergency

    await start(env)
    state, journal, process, _, runtime, supervisor, gate, adapter, *_ = env
    pending = op("model.download", runtime_tag=TAG, confirmed=True, expected_bytes=1000)
    journal.claim(pending)
    journal.recover()
    state.change(emergency=True, emergency_id=str(uuid4()), stopped=True)
    assert (await Emergency(state, adapter).stop_if_safe())["state"] == "stopped"
    assert journal.lookup(pending).state == "uncertain" and process.stops == 1
    assert (await env[-1].reconcile(pending)).state == "failed"
    assert not journal.fenced()


async def test_db_result_cannot_turn_uncertain_into_success(env):
    result = await env[-1].execute(op("runtime.start"))
    assert result.db_step("executing")["step"] == "succeeded"
    with pytest.raises(Denied):
        result.db_step("uncertain")
    with pytest.raises(Denied):
        Result(str(uuid4()), "claimed").db_step("submitted")


async def test_managed_service_reconnect_and_graceful_stop(env, monkeypatch):
    from contextlib import asynccontextmanager
    import connector.service_runtime as sr
    from gateway.state import atomic

    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    atomic(state.root / "machine-id", UID.encode())
    monkeypatch.setattr(sr, "load", lambda root: ("mock", None, "synthetic"))
    monkeypatch.setattr(sr, "approved_models", lambda root: [])
    monkeypatch.setattr(sr, "Supervisor", lambda state: supervisor)
    from types import SimpleNamespace

    monkeypatch.setattr(
        sr, "Services", lambda state: SimpleNamespace(enter=lambda: None)
    )
    monkeypatch.setattr(sr, "retry_delay", lambda attempt: 0.01)
    connections = []

    @asynccontextmanager
    async def runtime_context(*args, **kw):
        yield runtime

    monkeypatch.setattr(sr, "local_runtime", runtime_context)

    async def fake_session(*args, gate, connected, **kwargs):
        connected(True)
        connections.append(gate)
        # No managed runtime, and local preference remains stopped.
        assert not gate.available()
        if len(connections) == 1:
            return
        while not state.read()["service_stop"]:
            await asyncio.sleep(0.01)
        # Keep the connection alive until the monitor explicitly stops it.
        await asyncio.Future()

    monkeypatch.setattr(sr, "session", fake_session)
    task = asyncio.create_task(sr.managed_session(state.root, state.root, service=True))
    async with asyncio.timeout(5):
        while len(connections) < 2:
            if task.done():
                await task
            await asyncio.sleep(0.01)
        state.change(service_stop=True)
        await task
    status = json.loads((state.root / "local-status.json").read_bytes())
    assert status["connected"] is False and process.starts == 0


async def test_existing_policy_wire_gated_without_transport_change(env, monkeypatch):
    import connector.policy as policy
    from gateway.schemas import MODELS
    from gateway.state import atomic

    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    await start(env)
    atomic(state.root / "machine-id", UID.encode())
    alias = "qwen3.5-2b"
    ollama.rows[MODELS[alias]] = D
    state.change(stopped=True)  # do not enter the runtime even though it is healthy
    sent = []

    class Socket:
        subprotocol = policy.PROTOCOL
        calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def recv(self):
            self.calls += 1
            if self.calls == 1:
                return "b" * 32
            if self.calls == 2:
                return json.dumps(
                    {
                        "session": "b" * 32,
                        "job": uuid4().hex,
                        "chat": {
                            "model": alias,
                            "messages": [{"role": "user", "content": "synthetic"}],
                        },
                        "runtime_tag": MODELS[alias],
                        "artifact_digest": D,
                    }
                )
            raise StopAsyncIteration

        async def send(self, data):
            sent.append(json.loads(data) if data.startswith("{") else data)

    monkeypatch.setattr(policy, "socket", lambda *a, **k: Socket())
    with pytest.raises(StopAsyncIteration):
        await policy.session(state.root, "mock", None, "synthetic", runtime, gate=gate)
    observation = sent[1]
    assert (
        observation["reachable"]
        and not observation["idle"]
        and observation["artifacts"] == []
    )
    terminal = next(
        x for x in sent if isinstance(x, dict) and x.get("type") == "terminal"
    )
    assert terminal["safe"] and terminal["error"] == "model_unavailable"
    assert not any(x[1] in ("/api/generate", "/api/chat") for x in ollama.requests)


async def test_recovery_adopts_unbound_observation_once(env):
    from gateway.state import atomic

    await start(env)
    state, journal, process, ollama, runtime, supervisor, gate, *_ = env
    atomic(state.root / "machine-id", UID.encode())
    clock, auth, f = Clock(), RecoveryAuthority(), replace(fence(), machine=UID)
    process.alive = False
    local = Recovery(state, supervisor, runtime, gate, clock=clock, monotonic=clock)
    incident = await local.detect()
    assert incident["fence"] is None and incident["state"] == "waiting"
    bound = Recovery(
        state, supervisor, runtime, gate, auth, clock=clock, monotonic=clock
    )
    adopted = await bound.bind(f)
    assert adopted["id"] == incident["id"] and adopted["fence"] == asdict(f)
    with pytest.raises(Denied):
        await bound.bind(replace(f, epoch=2))
    assert process.starts == 1
