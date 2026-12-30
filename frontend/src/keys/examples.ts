import { apiOrigin, cloudMode } from "../cloud-mode";
export const base = apiOrigin + "/v1";
export const languages = ["cURL", "Python", "Node.js"] as const;
export const tasks = [
  "List models",
  "First completion",
  "Stream a response",
] as const;
export const setup = `set +x
unset OWNIO_API_KEY
read -r -s -p 'Personal key (hidden): ' OWNIO_API_KEY
printf '\\n'
export OWNIO_API_KEY`;
export function example(language: (typeof languages)[number], index: number) {
  const stream = index === 2,
    chat = index !== 0;
  const url = base + (chat ? "/chat/completions" : "/models");
  const body = JSON.stringify({
    model: "qwen3.5-2b",
    messages: [{ role: "user", content: "Reply with OK." }],
    max_tokens: 32,
    ...(stream && { stream: true, stream_options: { include_usage: true } }),
  });
  if (language === "cURL")
    return `(
  set +x
  set -eo pipefail
  : "${"${OWNIO_API_KEY:?Set OWNIO_API_KEY}"}"
  printf 'Authorization: Bearer %s\\n' "$OWNIO_API_KEY" |
    curl -q --noproxy '*' --fail-with-body -sS -N \\
      --connect-timeout 5 --max-time ${chat ? 455 : 15} -H @- \\
${
  chat
    ? `      -H 'Content-Type: application/json' \\
      --data '${body}' \\
`
    : ""
}      '${url}'${
      stream
        ? ` |
    awk '/^data:/ {
      print; fflush()
      if (/^data: .*"error"[ ]*:/) exit 1
      if (/^data: .*"finish_reason":[ ]*"/) finished=1
      if (/^data: \\[DONE\\]/) done=1
    } END { if (!finished || !done) exit 1 }'`
        : ""
    }
) || (echo 'Check configuration, HTTP status and delivery before retrying.' >&2; exit 1)`;
  if (language === "Python")
    return `import os, json, http.client

key = os.getenv("OWNIO_API_KEY")
if not key:
    raise SystemExit("Set OWNIO_API_KEY")
client = http.client.${cloudMode ? "HTTPSConnection" : "HTTPConnection"}(${JSON.stringify(new URL(apiOrigin).hostname)}, ${new URL(apiOrigin).port}, timeout=${chat ? 455 : 15})
headers = {"Authorization": "Bearer " + key}
${
  chat
    ? `headers["Content-Type"] = "application/json"
payload = '${body}'
`
    : ""
}try:
    client.request("${chat ? "POST" : "GET"}", "${url.slice(base.length - 3)}", ${chat ? "payload" : "None"}, headers)
    res = client.getresponse()
    if res.status != 200:
        raise SystemExit(f"HTTP {res.status}, check usage before retry")
    ${
      stream
        ? `finished = False
    for line in res:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]" and finished:
            break
        event = json.loads(data)
        if "error" in event:
            raise SystemExit("Interrupted stream")
        for item in event["choices"]:
            print(item["delta"].get("content", ""), end="", flush=True)
            finished |= bool(item.get("finish_reason"))
    else:
        raise SystemExit("Incomplete stream")`
        : `print(json.load(res)["${chat ? "choices" : "data"}"])`
    }
except (OSError, http.client.HTTPException, ValueError, KeyError):
    raise SystemExit("Delivery uncertain, check usage")
finally:
    client.close()`;
  return `const key = process.env.OWNIO_API_KEY
if (!key) throw Error("Set OWNIO_API_KEY")
try {
  const res = await fetch("${url}", {
    redirect: "error",
    signal: AbortSignal.timeout(${chat ? 455000 : 15000}),
    headers: {Authorization: "Bearer " + key${chat ? ', "Content-Type": "application/json"' : ""}},${
      chat
        ? `
    method: "POST",
    body: '${body}',`
        : ""
    }
  })
  if (!res.ok) {
    console.error("HTTP", res.status, "Retry-After", res.headers.get("Retry-After"))
    throw Error()
  }
  ${
    stream
      ? `let buffer = "", done = false, finished = false
  for await (const chunk of res.body.pipeThrough(new TextDecoderStream())) {
    buffer += chunk
    const lines = buffer.split("\\n")
    buffer = lines.pop()
    for (const line of lines) {
      if (!line.startsWith("data:")) continue
      const data = line.slice(5).trim()
      if (data === "[DONE]") { done = true; continue }
      const event = JSON.parse(data)
      if (event.error) throw Error()
      for (const item of event.choices) {
        process.stdout.write(item.delta.content ?? "")
        finished ||= !!item.finish_reason
      }
    }
  }
  if (!done || !finished) throw Error()`
      : `console.log((await res.json()).${chat ? "choices" : "data"})`
  }
} catch {
  console.error("Delivery uncertain, check usage before retrying")
  process.exitCode = 1
}`;
}
