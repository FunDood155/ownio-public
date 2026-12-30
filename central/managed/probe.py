"""Owner integration helper for python -i -m central.managed.probe on loopback."""

import getpass
import json
import warnings

import httpx

warnings.simplefilter("error", getpass.GetPassWarning)
_client = httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False, timeout=450)
_session = None
_keys = {}


def _auth(token):
    return {"Authorization": "Bearer " + token} if token else {}


def account(op, **fields):
    """Return safe fields only. Keep all issued secrets in this process."""
    global _session
    if op in ("register", "login", "reset"):
        fields["password"] = getpass.getpass()
        if op != "login":
            fields["confirmation"] = getpass.getpass("Confirm: ")
    response = _client.post("/account/" + op, json=fields, headers=_auth(_session))
    body = response.json()
    if response.is_success:
        if op == "login":
            _keys.clear()
            _session = body.pop("session")
        elif op == "logout":
            _session = None
            _keys.clear()
        elif op == "key-create":
            _keys[fields["label"]] = body.pop("secret")
    return body


def inspect_api(path="health", label="test"):
    if path not in ("health", "v1/models", "v1/status"):
        raise ValueError
    return _client.get("/" + path, headers={} if path == "health" else _auth(_keys[label])).json()


def probe(model="qwen3.5-2b", label="test"):
    """Consume SSE without printing generated text or persisting content."""
    payload = {
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "model": model,
        "max_tokens": 16,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    result = {"done": False, "content": False, "usage": None}
    with _client.stream(
        "POST", "/v1/chat/completions", json=payload, headers=_auth(_keys[label])
    ) as response:
        if not response.is_success:
            return json.loads(response.read())["error"]["code"]
        for line in response.iter_lines():
            if line == "data: [DONE]":
                result["done"] = True
                break
            if line.startswith("data: "):
                event = json.loads(line[6:])
                if "error" in event:
                    return event["error"]["code"]
                if event.get("usage"):
                    result["usage"] = event["usage"]
                for choice in event.get("choices", []):
                    if choice.get("delta", {}).get("content"):
                        result["content"] = True
    return result
