import { afterEach, expect, test, vi } from "vitest";
import { generate, limits } from "../src/play/transport";
import {
  defaults,
  validate,
  makeBody,
  bytes,
  status,
  type Inventory,
} from "../src/play/contracts";
import { destination } from "../src/app/session";
const model = "fixture",
  stamp = new Date().toISOString(),
  data: Inventory = {
    state: "available",
    as_of: stamp,
    models: [
      {
        id: model,
        state: "available",
        inventory_age_s: 0,
        observed_at: stamp,
        think: [false],
      },
    ],
  };
const body = makeBody(model, [], "hello", defaults);
const ref = "a".repeat(32);
const base = { id: "chatcmpl-" + ref, model, object: "chat.completion.chunk" };
const frame = (delta: object, end: string | null = null) =>
  "data: " +
  JSON.stringify({
    ...base,
    choices: [{ index: 0, delta, finish_reason: end }],
  }) +
  "\r\n\r\n";
const role = frame({ role: "assistant" }),
  finish = frame({}, "stop"),
  answer = frame({ content: "界🚀" }),
  done = "data: [DONE]\n\n";
const hooks = () => ({ header: vi.fn(), piece: vi.fn() });
function mock(text: string, fragment = false) {
  const encoded = new TextEncoder().encode(text);
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          new ReadableStream({
            start(c) {
              if (fragment)
                for (const n of encoded) c.enqueue(Uint8Array.of(n));
              else c.enqueue(encoded);
              c.close();
            },
          }),
          {
            headers: {
              "Content-Type": "text/event-stream",
              "X-Request-ID": ref,
            },
          },
        ),
    ),
  );
}
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
test.each([true, false])(
  "incremental frames, comments, reasoning and nullable usage %s",
  async (split) => {
    const obs = hooks();
    mock(
      ": ping\n\n" +
        role +
        frame({ reasoning_content: "scratch" }) +
        answer.replace(',"choices"', ',\r\ndata: "choices"') +
        finish +
        "data: " +
        JSON.stringify({ ...base, choices: [], usage: null }) +
        "\n\n" +
        done,
      split,
    );
    const r = await generate(
      body,
      new AbortController().signal,
      performance.now(),
      obs,
    );
    expect(r).toMatchObject({
      content: "界🚀",
      usage: null,
      request: ref,
      finish: "stop",
    });
    expect(r.first).not.toBeNull();
    expect(obs.piece).toHaveBeenCalledWith("", "scratch");
    expect(obs.header).toHaveBeenCalledWith(ref);
    expect(fetch).toHaveBeenCalledOnce();
  },
);
test.each([
  role + finish,
  role + done,
  role + finish + answer + done,
  answer + finish + done,
  role + role + finish + done,
  role + "data: bad\n\n",
  role + 'data: {"error":{}}\n\n',
  role.replace(model, "wrong") + finish + done,
])("invalid sequence %#", async (text) => {
  mock(text);
  await expect(
    generate(body, new AbortController().signal, 0, hooks()),
  ).rejects.toThrow("Incomplete");
});
test("timeout before first byte cancels once", async () => {
  vi.useFakeTimers();
  vi.stubGlobal(
    "fetch",
    vi.fn(
      (_url, { signal }) =>
        new Promise((_, reject) =>
          signal.addEventListener("abort", () => reject(signal.reason)),
        ),
    ),
  );
  const result = expect(
    generate(body, new AbortController().signal, 0, hooks()),
  ).rejects.toThrow("timed out");
  await vi.advanceTimersByTimeAsync(limits.headers);
  await result;
  expect(fetch).toHaveBeenCalledOnce();
});
test("abort after headers releases reader and never replays", async () => {
  const stop = new AbortController(),
    cancel = vi.fn(),
    obs = hooks();
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          new ReadableStream({
            start(c) {
              c.enqueue(new TextEncoder().encode(role + answer));
            },
            cancel,
          }),
          { headers: { "Content-Type": "text/event-stream" } },
        ),
    ),
  );
  obs.piece.mockImplementation(() => stop.abort());
  await expect(generate(body, stop.signal, 0, obs)).rejects.toThrow();
  expect(cancel).toHaveBeenCalledOnce();
});
test("context, message bytes, body size and parameter bounds", () => {
  function check(prompt: string, params = {}) {
    return validate(
      { ...makeBody(model, [], prompt, defaults), ...params },
      data,
      defaults,
    );
  }
  expect(bytes("字🚀")).toBe(7);
  expect(check("🚀".repeat(816))).toBe("");
  expect(check("🚀".repeat(816) + "x")).toContain("budget");
  expect(check("x".repeat(4097))).toContain("too long");
  expect(check("x".repeat(4096))).toContain("budget");
  expect(check(" ", {})).toContain("blank");
  expect(check("x", { max_tokens: 1, temperature: 0 })).toBe("");
  expect(check("x", { max_tokens: 1024, temperature: 2 })).toBe("");
  for (const v of [0, 1.1, 1025])
    expect(check("x", { max_tokens: v })).toBeTruthy();
  for (const v of [-1, Infinity, 2.1])
    expect(check("x", { temperature: v })).toBeTruthy();
  expect(check("x", { think: true })).toContain("unsupported");
  expect(check("x", { model: "absent" })).toContain("published");
  expect(
    check("x", {
      model: model,
      messages: [
        { role: "user", content: "x" },
        { role: "system", content: "a" },
        { role: "user", content: "b" },
      ],
    }),
  ).toContain("roles");
  for (const n of [20, 21])
    expect(
      !!check("x", { messages: Array(n).fill({ role: "user", content: "x" }) }),
    ).toBe(n > 20);
  expect(
    check("x", {
      messages: Array(3).fill({ role: "user", content: "x".repeat(3000) }),
    }),
  ).toContain("Combined");
  expect(check("x", { extra: "x".repeat(32768) })).toContain("32 KiB");
});
test("strict JSON body and prefix projection", () => {
  const b = makeBody(
    model,
    [
      {
        prompt: "old",
        answer: {
          content: "response",
          first: null,
          usage: null,
          finish: "stop",
          model,
        },
      },
    ],
    "new",
    { ...defaults, stream: false, system: "system" },
  );
  expect(b.messages.map((x) => x.content)).toEqual([
    "system",
    "old",
    "response",
    "new",
  ]);
  expect(b).not.toHaveProperty("stream_options");
  expect(body.stream_options).toEqual({ include_usage: true });
});
test("selection containment, global override and busy", () => {
  const path = "/console/playground?model=qwen3.5-2b";
  expect(destination(path)).toBe(path);
  for (const v of [
    path + "&next=/",
    "//host",
    "/console/playground?model=%2f%2Fexample",
    "/console/playground?model=x#y",
  ])
    expect(destination(v)).toBe("/console/");
  expect(status({ ...data, state: "unavailable" }, data.models[0])).toBe(
    "unavailable",
  );
  expect(status({ ...data, state: "busy" }, data.models[0])).toBe("busy");
  expect(status(data, data.models[0], true)).toBe("stale");
});

test("effective output and validation follow selected route configuration", async () => {
  const { effectiveSettings, outputLimit } = await import("../src/play/contracts");
  const limited = { ...data, models: [{ ...data.models[0], output_limit: 256, context_limit: 1024 }] };
  expect(outputLimit(limited, model)).toBe(256);
  const options = effectiveSettings(defaults, limited, model);
  expect(options.max).toBe("256");
  expect(validate(makeBody(model, [], "hello", options), limited, options)).toBe("");
  expect(validate(body, limited, defaults)).toContain("256");
  expect(validate(makeBody(model, [], "x".repeat(800), options), limited, options)).toContain("Context exceeds");
  expect(effectiveSettings({ ...defaults, max: "128" }, limited, model).max).toBe("128");
  expect(effectiveSettings(defaults, data, model).max).toBe("512");
});
