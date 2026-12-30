"""Run on the owner desktop with the optional SDK dependencies."""

import argparse
import asyncio
import getpass
import warnings
from time import monotonic

import httpx2
from openai import AsyncOpenAI, OpenAIError


def printable(text):
    return "".join(c for c in text or "" if c.isprintable() or c in "\n\t")


async def request(client, model, stream):
    start = monotonic()
    result = await client.chat.completions.create(
        model=model, messages=[{"role": "user", "content": "Define inference in one sentence."}],
        stream=stream, max_tokens=64,
    )
    if stream:
        finished = False
        async for event in result:
            for choice in event.choices:
                print(printable(choice.delta.content), end="", flush=True)
                finished = finished or choice.finish_reason is not None
        if not finished:
            raise RuntimeError("Stream incomplete")
    else:
        print(printable(result.choices[0].message.content))
    print(f"\n{model} · client wall time {monotonic() - start:.2f}s")


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, choices=[8000, 18000], default=8000)
    parser.add_argument("--mode", choices=["smoke", "pair", "sustain"], default="smoke")
    args = parser.parse_args()
    count = 2 if args.mode == "pair" else 1
    warnings.simplefilter("error", getpass.GetPassWarning)
    keys = [getpass.getpass(f"Temporary consumer key {n + 1}: ") for n in range(count)]

    async def run(key):
        async with AsyncOpenAI(api_key=key, base_url=f"http://127.0.0.1:{args.port}/v1",
                               http_client=httpx2.AsyncClient(trust_env=False, follow_redirects=False),
                               max_retries=0, timeout=460) as client:
            if args.mode == "sustain":
                end = monotonic() + 600
                for _ in range(60):
                    if monotonic() >= end:
                        break
                    await request(client, "qwen3.5-4b", False)
                    await asyncio.sleep(10)
            elif args.mode == "pair":
                await request(client, "qwen3.5-2b", False)
            else:
                print([model.id for model in (await client.models.list()).data])
                await request(client, "qwen3.5-2b", False)
                await request(client, "qwen3.5-2b", True)

    results = await asyncio.gather(*(run(key) for key in keys), return_exceptions=True)
    for result in results:
        if isinstance(result, Exception):
            raise SystemExit("Request failed. Inspect owner status before retrying.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, OpenAIError, EOFError, getpass.GetPassWarning):
        raise SystemExit("Stopped. Check gateway recovery status.") from None
