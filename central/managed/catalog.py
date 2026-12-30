"""Public projection. Never serialize the diagnostic snapshot."""

from datetime import UTC, datetime
from time import monotonic

from gateway.keys import Fault, lock, read_keys
from gateway.schemas import MODELS

# Adding a gateway mapping does not publish it.
PUBLISHED = {"qwen3.5-0.8b", "qwen3.5-2b", "qwen3.5-4b", "qwen3.5-9b"}
ORDER = ("available", "busy", "stale", "unavailable", "offline")


def catalog(hub):
    control = hub.control
    if not control.online:
        raise Fault(503, "database_unavailable")
    with lock(hub.root, "keys.lock", exclusive=False):
        keys = read_keys(hub.root, "server")
    observations = {}
    eligible = {s.key_id for s in hub.candidates(None)}
    free = {s.key_id for s in hub.candidates(None, free=True)}
    for key in keys:
        if key.revoked:
            continue
        try:
            allowed = set(control.server(key)) & PUBLISHED & MODELS.keys()
        except Fault:
            continue
        last = hub.last.get(key.id)
        if not last:
            continue
        _, when, heartbeat, seen, _ = last
        inv = heartbeat.inventory
        approved = inv.approved if inv.approved is not None else inv.models
        session = hub.sessions.get(key.id)
        age = max(0, monotonic() - seen) + (heartbeat.inventory_age_s or 0)
        online = (
            session
            and session.heartbeat
            and not session.closed.is_set()
            and monotonic() - seen < hub.offline
        )
        for model in allowed.intersection(approved or ()):
            if not online:
                state = "offline"
            elif not hub.fresh(session):
                state = "stale"
            elif not inv.reachable and inv.issue == "metadata_unavailable":
                state = "offline"
            elif key.id not in eligible or model not in hub.available_models(session):
                state = "unavailable"
            else:
                state = "available" if key.id in free else "busy"
            caps = (inv.capabilities or {}).get(model, []) if state in ("available", "busy") else []
            observations.setdefault(model, []).append((state, age, when, caps))
    models = []
    for model, rows in sorted(observations.items()):
        state, age, when, _ = min(rows, key=lambda item: (ORDER.index(item[0]), item[1]))
        models.append(
            {
                "id": model,
                "state": state,
                "observed_at": when,
                "inventory_age_s": round(age, 3),
                "think": sorted({v for row in rows for v in row[3]}) or None,
            }
        )
    state = min((m["state"] for m in models), key=ORDER.index, default="unknown")
    return {
        "state": state if control.serving else "unavailable",
        "as_of": datetime.now(UTC),
        "models": models,
        "settings": {
            "stream": True,
            "temperature": [0, 2],
            "max_tokens": [1, 1024],
            "context": 4096,
            "max_messages": 20,
            "message_bytes": 4096,
            "total_bytes": 8192,
            "roles": ["system", "user", "assistant"],
        },
    }
