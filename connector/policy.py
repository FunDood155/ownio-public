"""Explicit managed Connector mode, pinned TLS and local-only inventory."""

import asyncio
import json
import os
import platform
import re
from types import SimpleNamespace
from uuid import UUID, uuid4
import psutil
from websockets.asyncio.client import connect
from central.config import endpoint
from central.protocol import WS_OPTIONS, Ack, Terminal, Measurement
from central.management_wire import MANAGEMENT_PROTOCOL
from gateway.schemas import Chat, MODELS, strict_json
from gateway.state import atomic, read_private
from playgrounds.terminal.session import Model, remote_model
from .agent import Relay

PROTOCOL = "ownio.policy.v3"


def hardware(root, create=False):
    path = root / "machine-id"
    if create and not os.path.lexists(path):
        atomic(path, str(uuid4()).encode())
    return str(UUID(read_private(path, 36).decode("ascii")))


def socket(url, tls, secret, suffix="", protocol=PROTOCOL):
    endpoint(url, remote=None)
    if ((suffix, protocol) not in (("", PROTOCOL), ("/enroll", PROTOCOL),
                                   ("/legacy", PROTOCOL), ("", MANAGEMENT_PROTOCOL))
            or not tls.check_hostname or tls.verify_mode != 2):
        raise ValueError
    return connect(
        url + suffix,
        ssl=tls,
        proxy=None,
        subprotocols=[protocol],
        additional_headers={"Authorization": "Bearer " + secret},
        **WS_OPTIONS,
    )


async def register(root, url, tls, token, models):
    if not re.fullmatch(r"ownio_enroll_[A-Za-z0-9_-]{43}", token):
        raise ValueError
    specs = dict(
        os=platform.system(),
        cpu=f"{os.cpu_count()} logical CPUs",
        ram_mib=psutil.virtual_memory().total // 1048576,
        connector_version="3",
    )
    async with socket(url, tls, token, "/enroll") as ws, asyncio.timeout(8):
        if ws.subprotocol != PROTOCOL:
            raise ValueError
        await ws.send(
            json.dumps(dict(hardware=hardware(root, True), specs=specs, models=models))
        )
        result = strict_json(await ws.recv())
        return UUID(result["server"]), UUID(result["enrollment"])


async def inventory(runtime, *, busy=False):
    if runtime.recovery or (not busy and os.path.lexists(runtime.marker)):
        raise ValueError
    rows = (await runtime.metadata("/api/tags"))["models"]
    if len(rows) > 256 or len({r["name"] for r in rows}) != len(rows):
        raise ValueError
    loaded = await runtime.resident()
    if loaded and loaded != runtime.managed:
        raise ValueError
    entries = []
    for r in rows:
        tag = r["name"]
        if tag not in runtime.tags.values() or Model.from_api(r).remote:
            continue
        info = await runtime.metadata("/api/show", {"model": tag})
        if remote_model(info):
            continue
        thinking = info.get("thinking", {}).get("values")
        if thinking is None:
            if "thinking" not in info.get("capabilities", []):
                continue
            thinking = [False, True]
        entries.append(
            dict(
                runtime_tag=tag,
                artifact_digest="sha256:" + r["digest"].removeprefix("sha256:"),
                loaded=tag == loaded,
                thinking=thinking,
                aliases=[k for k, t in runtime.tags.items() if t == tag],
            )
        )
    return entries


async def session(
    root, url, tls, secret, runtime, extra=(), *, gate=None, connected=None, adapter=None, journal=None, recovery=None
):
    # Only a local operator can extend this session's allowlist.
    tags = {k: MODELS[k] for k in runtime.approved if k in MODELS}
    for entry in extra:
        alias, tag = entry.split("=", 1)
        if (
            alias in MODELS
            or alias in tags
            or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}", alias)
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*){0,3}:[A-Za-z0-9][A-Za-z0-9._-]*",
                tag,
            )
        ):
            raise ValueError
        tags[alias] = tag
    if len(tags) > 20:
        raise ValueError
    runtime.tags = tags
    runtime.approved = frozenset(tags)
    protocol = MANAGEMENT_PROTOCOL if adapter is not None and journal is not None else PROTOCOL
    async with socket(url, tls, secret, protocol=protocol) as ws:
        if ws.subprotocol != protocol:
            raise ValueError
        await ws.send(hardware(root))
        async with asyncio.timeout(5):
            session_id = await ws.recv()
        if not re.fullmatch("[0-9a-f]{32}", session_id):
            raise ValueError

        async def run(ws):
            if connected:
                connected(True)

            async def send(message):
                await ws.send(message.model_dump_json())

            link = SimpleNamespace(id=session_id, send=send)
            seen = set()
            seq = 0
            while True:
                try:
                    async with asyncio.timeout(8):
                        entries = await inventory(runtime)
                    reachable = True
                except Exception:
                    entries, reachable = [], False
                eligible = gate is None or gate.available()
                await ws.send(
                    json.dumps(
                        dict(
                            seq=seq,
                            reachable=reachable,
                            idle=reachable and eligible,
                            artifacts=entries if eligible else [],
                        )
                    )
                )
                seq += 1
                try:
                    raw = await asyncio.wait_for(ws.recv(), 8)
                except TimeoutError:
                    continue
                job = strict_json(raw)
                if (
                    not isinstance(job, dict)
                    or set(job) != {"session", "job", "chat", "runtime_tag", "artifact_digest"}
                    or job["session"] != session_id
                ):
                    raise ValueError
                rid = job["job"]
                if (
                    not re.fullmatch("[0-9a-f]{32}", rid)
                    or rid in seen
                    or len(seen) >= 4096
                ):
                    raise ValueError
                seen.add(rid)
                chat = Chat.model_validate(job["chat"])
                relay = Relay(link, SimpleNamespace(job=rid))
                await send(Ack(session=session_id, job=rid, seq=0))
                record = {"id": rid, "artifact_digest": job["artifact_digest"]}

                entered_runtime = False

                async def execute():
                    nonlocal entered_runtime
                    if gate is not None and not gate.available():
                        raise ValueError
                    if not any(
                        a["runtime_tag"]
                        == job["runtime_tag"]
                        == runtime.tags.get(chat.model)
                        and a["artifact_digest"] == job["artifact_digest"]
                        and chat.think in a["thinking"]
                        for a in await inventory(runtime)
                    ):
                        raise ValueError
                    entered_runtime = True
                    await runtime.run(
                        chat,
                        record,
                        relay,
                        (
                            (lambda: gate.active_allowed(rid))
                            if gate is not None
                            else (lambda: None)
                        ),
                    )

                if gate is not None and not gate.available():
                    await send(
                        Terminal(
                            session=session_id,
                            job=rid,
                            seq=relay.seq,
                            safe=gate.idle(),
                            stats=None,
                            error="model_unavailable",
                        )
                    )
                    continue
                task = asyncio.create_task(execute())
                if gate is not None:
                    try:
                        gate.attach(rid, task)
                    except Exception:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        await send(
                            Terminal(
                                session=session_id,
                                job=rid,
                                seq=relay.seq,
                                safe=gate.idle(),
                                stats=None,
                                error="model_unavailable",
                            )
                        )
                        continue
                try:
                    stop = asyncio.create_task(ws.recv())
                    stats = None
                    cancelled = False
                    try:
                        async with asyncio.timeout(240):
                            while not task.done():
                                done, _ = await asyncio.wait(
                                    [task, stop],
                                    timeout=8,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if stop in done:
                                    return
                                if not done:
                                    # A busy signal alone never refreshes inventory evidence.
                                    try:
                                        async with asyncio.timeout(5):
                                            observed = await inventory(runtime, busy=True)
                                        reachable = True
                                    except Exception:
                                        observed, reachable = [], False
                                    await ws.send(
                                        json.dumps(
                                            dict(
                                                seq=seq,
                                                reachable=reachable,
                                                idle=False,
                                                artifacts=observed,
                                            )
                                        )
                                    )
                                    seq += 1
                            await task
                            s = relay.stats
                            stats = Measurement(
                                reason=s.reason,
                                input_tokens=s.input_tokens,
                                output_tokens=s.output_tokens,
                                total_ns=s.total_ns,
                                load_ns=s.load_ns,
                                prompt_ns=s.prompt_ns,
                                generation_ns=s.generation_ns,
                                wall_seconds=s.wall_seconds,
                                first_content_s=s.first_content_seconds,
                            )
                    except asyncio.CancelledError:
                        if gate is None or asyncio.current_task().cancelling():
                            raise
                        cancelled = True
                        # Independent local cancellation still needs Central settlement.
                    except Exception:
                        pass
                    finally:
                        stop.cancel()
                        task.cancel()
                        await asyncio.gather(task, stop, return_exceptions=True)
                    safe = not runtime.recovery and not os.path.lexists(runtime.marker)
                    error = None if safe and stats else "runtime_error"
                    if safe and cancelled:
                        error = "cancelled"
                    elif safe and not entered_runtime:
                        error = "model_unavailable"
                    await send(
                        Terminal(
                            session=session_id,
                            job=rid,
                            seq=relay.seq,
                            safe=safe,
                            stats=stats if safe else None,
                            error=error,
                        )
                    )
                finally:
                    if gate is not None:
                        gate.detach(task)
        if protocol == PROTOCOL:
            await run(ws)
        else:
            from .remote_management import RemoteLink
            mux = RemoteLink(ws, session_id, hardware(root), adapter, journal, root, recovery)
            tasks = [asyncio.create_task(fn()) for fn in (mux.reader, mux.telemetry)]
            tasks.append(asyncio.create_task(run(mux)))
            if recovery is not None:
                tasks.append(asyncio.create_task(mux.recovery_loop()))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def prove_legacy(root, url, tls, secret, challenge):
    async with socket(url, tls, secret, "/legacy") as ws, asyncio.timeout(8):
        if ws.subprotocol != PROTOCOL:
            raise ValueError
        await ws.send(
            json.dumps(dict(hardware=hardware(root, True), challenge=challenge))
        )
        if await ws.recv() != "reconciled":
            raise ValueError
