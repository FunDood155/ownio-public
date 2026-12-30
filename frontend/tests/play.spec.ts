import { expect, test, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { fixture } from "./fixtures";
const model = "qwen3.5-2b";
const route = "/console/playground?model=" + model;
const message = "How can I group a list of words by length in Python?";
const answer =
  "A dictionary works well here. Use **each word’s length** as the key and collect matching words in a list.\n\n```python\nfrom collections import defaultdict\n\nby_length = defaultdict(list)\nfor word in words:\n    by_length[len(word)].append(word)\n```\n\nThis takes one pass through the list and preserves the order within each group.";
async function setup(page: Page) {
  const data = await fixture(page);
  const inventory = data.catalog as {
    state: string;
    models: { state: string; id: string }[];
  };
  Object.assign(inventory, {
    settings: {
      stream: true,
      temperature: [0, 2],
      max_tokens: [1, 1024],
      context: 4096,
      max_messages: 20,
      message_bytes: 4096,
      total_bytes: 8192,
      roles: ["system", "user", "assistant"],
    },
  });
  inventory.models.forEach((m) => Object.assign(m, { think: [false, true] }));
  const posts: { model: string; messages: { content: string }[] }[] = [];
  const mode = {
    hold: false,
    broken: false,
    text: answer,
    release: () => {},
    deny: false,
  };
  const id = randomUUID(),
    ref = id.replaceAll("-", "");
  const usage = { prompt_tokens: 18, completion_tokens: 82, total_tokens: 100 };
  data.request = {
    id,
    model,
    key_id: null,
    source: "playground",
    outcome: "completed",
    charged: 100,
    provenance: "measured",
    finish_reason: "stop",
    ...usage,
    timings: {
      queue_s: 0.012,
      prepare_s: 0.065,
      inference_s: 3.514,
      wall_s: 3.591,
      first_content_s: 0.224,
      output_tps: 23.33,
    },
  };
  await page.route("**/browser/playground", async (r) => {
    const body = r.request().postDataJSON();
    posts.push(body);
    if (mode.hold)
      await new Promise<void>((resolve) => (mode.release = resolve));
    if (mode.deny)
      return r.fulfill({
        status: 429,
        json: {},
        headers: { "Retry-After": "1" },
      });
    const base = { id: "chatcmpl-" + ref, model: body.model };
    const headers = { "X-Request-ID": ref };
    if (!body.stream)
      return r.fulfill({
        headers,
        json: {
          ...base,
          object: "chat.completion",
          choices: [
            {
              index: 0,
              message: { role: "assistant", content: mode.text },
              finish_reason: "length",
            },
          ],
          usage,
        },
      });
    const frame = (delta: object, finish_reason: string | null = null) =>
      "data: " +
      JSON.stringify({
        ...base,
        object: "chat.completion.chunk",
        choices: [{ index: 0, delta, finish_reason }],
      }) +
      "\n\n";
    return r.fulfill({
      headers,
      contentType: "text/event-stream",
      body:
        frame({ role: "assistant" }) +
        frame({ reasoning_content: "transient only" }) +
        frame({ content: mode.text }) +
        frame({}, "stop") +
        "data: " +
        JSON.stringify({
          ...base,
          object: "chat.completion.chunk",
          choices: [],
          usage,
        }) +
        "\n\n" +
        (mode.broken ? "" : "data: [DONE]\n\n"),
    });
  });
  return { mode, data, inventory, posts };
}
const field = (page: Page) => page.getByLabel("Message", { exact: true });
async function submit(page: Page, text = message) {
  await field(page).fill(text);
  await field(page).press("Enter");
}
async function settled(page: Page) {
  await expect(page.getByText(/Request completed/)).toBeVisible();
}
for (const [width, height] of [
  [1440, 900],
  [768, 1024],
  [390, 844],
  [320, 800],
]) {
  test("Playground responsive " + width, async ({ page }) => {
    test.setTimeout(120000);
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.name));
    page.on("request", (r) => {
      if (new URL(r.url()).origin !== "http://127.0.0.1:8000")
        errors.push("external");
    });
    page.on("response", (r) => {
      if (
        !r.ok() &&
        ["script", "font", "stylesheet"].includes(r.request().resourceType())
      )
        errors.push("asset");
    });
    const { mode, inventory, posts } = await setup(page);
    await page.setViewportSize({ width, height });
    async function capture(name: string, theme: string) {
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(150);
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
        name,
      ).toBeLessThanOrEqual(width);
      if (process.env.OWNIO_EVIDENCE)
        await page.screenshot({
          path:
            process.env.OWNIO_EVIDENCE +
            "/" +
            name +
            "-" +
            width +
            "-" +
            theme +
            ".png",
          fullPage: true,
        });
    }
    for (const theme of ["graphite", "porcelain"]) {
      const snap = (name: string) => capture(name, theme);
      await page.goto("/about");
      await page.evaluate((t) => localStorage.setItem("ownio.theme", t), theme);
      await page.goto("/models");
      await expect(page.locator(".modelcard")).toHaveCount(4);
      await expect(page.locator("html")).toHaveCSS(
        "color-scheme",
        theme === "porcelain" ? "light" : "dark",
      );
      await snap("catalog");
      await page.getByLabel("Search models").fill("2b");
      await page.getByText("Model details", { exact: true }).first().click();
      await snap("details");
      await page.goto("/console/models");
      await expect(page.locator(".modelcard")).toHaveCount(4);
      await snap("personal");
      await page
        .locator(".modelcard")
        .nth(1)
        .getByText("Open in Playground")
        .click();
      await expect(field(page)).toBeVisible();
      if (theme === "porcelain")
        await page.getByLabel("New conversation", { exact: true }).click();
      await expect(page.getByLabel("Model", { exact: true })).toHaveValue(
        model,
      );
      await snap("empty");
      await page.getByLabel("Generation controls", { exact: true }).click();
      await snap("controls");
      await page.keyboard.press("Escape");
      mode.hold = true;
      const count = posts.length;
      await submit(page);
      await expect.poll(() => posts.length).toBe(count + 1);
      await expect(page.getByRole("button", { name: "Stop" })).toBeVisible();
      await snap("waiting");
      mode.hold = false;
      mode.release();
      await settled(page);
      await snap("conversation");
      await page.locator(".pair summary").first().click();
      await expect(page.locator(".stats")).toContainText("measured");
      await page.locator(".stats").evaluate((n) => n.scrollIntoView());
      await snap("statistics");
      await page.getByLabel("History", { exact: true }).click();
      await snap("history");
      await page.keyboard.press("Escape");
      mode.broken = true;
      mode.text = "The time complexity is linear because each word";
      await submit(page, "What is the time complexity?");
      await expect(page.getByText("Incomplete response")).toBeVisible();
      await snap("interrupted");
      mode.broken = false;
      mode.text = answer;
      inventory.state = "offline";
      await page.getByLabel("Refresh models and quota").click();
      await expect(page.getByText(/Model offline/)).toBeVisible();
      await snap("recovery");
      inventory.state = "available";
      await page.getByLabel("Refresh models and quota").click();
      await expect(page.getByRole("button", { name: "Retry" })).toBeEnabled();
    }
    expect(errors).toEqual([]);
  });
}
test("edit, regenerate, code, safe rendering, model change and stored drafts", async ({
  page,
}) => {
  const { mode, posts, data } = await setup(page);
  let external = false;
  page.on("request", (r) => {
    if (new URL(r.url()).hostname !== "127.0.0.1") external = true;
  });
  await page.goto(route);
  await submit(page);
  await settled(page);
  await expect(page.getByLabel("Copy code")).toBeVisible();
  await field(page).fill("Draft in progress");
  await page.reload();
  await expect(field(page)).toHaveValue("Draft in progress");
  await expect(page.locator(".rich")).toHaveCount(1);
  await page.getByLabel("Model", { exact: true }).selectOption("qwen3.5-0.8b");
  Object.assign(data.request as object, { model: "qwen3.5-0.8b" });
  mode.text =
    '**Markdown** ![no](https://example.invalid/image) [danger](javascript:alert(1)) <iframe src="https://example.invalid"></iframe>';
  await submit(page, "another");
  await expect(page.locator(".rich")).toHaveCount(2);
  await settled(page);
  expect(posts[1].messages.map((m) => m.content)).toEqual([
    message,
    answer,
    "another",
  ]);
  expect(posts[1].model).toBe("qwen3.5-0.8b");
  await expect(page.locator(".rich img,.rich iframe,.rich a")).toHaveCount(0);
  expect(external).toBe(false);
  page.on("dialog", (d) => d.accept());
  await page.getByText("Regenerate").first().click();
  await expect.poll(() => posts.length).toBe(3);
  await settled(page);
  expect(posts[2].messages.map((m) => m.content)).toEqual([message]);
  await expect(page.locator(".pair")).toHaveCount(1);
  await page.getByText("Edit", { exact: true }).click();
  await submit(page, "revised");
  await expect.poll(() => posts.length).toBe(4);
  await settled(page);
  expect(posts[3].messages.map((m) => m.content)).toEqual(["revised"]);
  await page.reload();
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue(
    "qwen3.5-0.8b",
  );
  await expect(page.locator(".question")).toHaveText("revised");
  expect(posts.length).toBe(4);
});
test("account scoped local data, rename, delete, clear and memory-only", async ({
  page,
}) => {
  const { data } = await setup(page);
  const history = page.getByLabel("History", { exact: true });
  const original = data.me;
  await page.goto(route);
  await field(page).fill("A local draft");
  await history.click();
  page.once("dialog", (d) => d.accept("First saved"));
  await page.getByLabel("Rename conversation").click();
  await page.getByRole("dialog").getByText("New conversation").click();
  await field(page).fill("Second local draft");
  await history.click();
  await page.getByText("First saved").click();
  await expect(field(page)).toHaveValue("A local draft");
  data.me = { ...(original as object), id: randomUUID() };
  await page.reload();
  await expect(field(page)).toHaveValue("");
  data.me = original;
  await page.reload();
  await expect(field(page)).toHaveValue("A local draft");
  await history.click();
  page.on("dialog", (d) => d.accept());
  await page.getByLabel("Delete conversation").first().click();
  await expect(page.getByLabel("Delete conversation")).toHaveCount(1);
  await page.getByText("Clear all conversations").click();
  await page.getByLabel("Save chat history").uncheck();
  await page.keyboard.press("Escape");
  await field(page).fill("Not saved");
  await page.reload();
  await expect(field(page)).toHaveValue("");
  await expect(page.locator(".foot")).toContainText("Memory only");
  expect(
    await page.evaluate(() =>
      JSON.stringify([localStorage, sessionStorage]).includes("Not saved"),
    ),
  ).toBe(false);
});
test("hidden and restored during generation, no duplicate or IME submit, stop before headers", async ({
  page,
}) => {
  const { mode, posts } = await setup(page);
  mode.hold = true;
  await page.goto(route);
  await field(page).fill("one");
  await field(page).dispatchEvent("keydown", {
    key: "Enter",
    isComposing: true,
  });
  expect(posts.length).toBe(0);
  await field(page).press("Shift+Enter");
  await expect(field(page)).toHaveValue("one\n");
  await page.locator("form").evaluate((form: HTMLFormElement) => {
    form.requestSubmit();
    form.requestSubmit();
  });
  await expect.poll(() => posts.length).toBe(1);
  const visibility = (value: string) =>
    page.evaluate((v) => {
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        value: v,
      });
      document.dispatchEvent(new Event("visibilitychange"));
    }, value);
  await visibility("hidden");
  await expect(field(page)).not.toBeVisible();
  await visibility("visible");
  await expect(field(page)).toHaveValue("one\n");
  await page.getByRole("button", { name: "Stop" }).click();
  mode.release();
  await expect(page.getByText(/No outstanding/)).toBeVisible();
  await expect(page.locator(".rich")).toHaveCount(0);
  await expect(field(page)).toHaveValue("one\n");
  expect(posts.length).toBe(1);
});
test("storage failure, quota gate, manual retry and removed selection", async ({
  page,
}) => {
  await page.addInitScript(() =>
    Object.defineProperty(window, "indexedDB", { value: undefined }),
  );
  const { data, inventory, mode, posts } = await setup(page);
  const u = data.usage as { outstanding: unknown };
  u.outstanding = {
    charged: 5120,
    model,
    outcome: "running",
    source: "api",
    id: randomUUID(),
    provenance: "reserved",
  };
  await page.goto(route);
  await expect(page.getByText(/Storage unavailable/)).toBeVisible();
  await submit(page);
  await expect(page.getByText(/api work running/)).toBeVisible();
  expect(posts.length).toBe(0);
  u.outstanding = null;
  inventory.state = "unavailable";
  await page.getByLabel("Refresh models and quota").click();
  await expect(page.getByText(/Model unavailable/)).toBeVisible();
  inventory.state = "available";
  inventory.models = inventory.models.filter((m) => m.id !== model);
  await page.getByLabel("Refresh models and quota").click();
  await expect(page.getByText(/no longer published/)).toBeVisible();
  await page.getByLabel("Model", { exact: true }).selectOption("qwen3.5-0.8b");
  mode.deny = true;
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/Quota or queue/)).toBeVisible();
  await expect(field(page)).toHaveValue(message);
  mode.deny = false;
  Object.assign(data.request as object, { model: "qwen3.5-0.8b" });
  await page.getByRole("button", { name: "Retry" }).click();
  await settled(page);
  expect(posts.length).toBe(2);
});
test("reload mid-flight, no replay and bounded detail recovery", async ({
  page,
}) => {
  const { mode, posts } = await setup(page);
  mode.hold = true;
  await page.goto(route);
  await submit(page);
  await expect.poll(() => posts.length).toBe(1);
  await page.waitForTimeout(200);
  await page.reload();
  mode.release();
  await expect(field(page)).toHaveValue(message);
  await page.getByText("Check settlement").click();
  await expect(page.getByText(/No outstanding/)).toBeVisible();
  expect(posts.length).toBe(1);
  mode.hold = false;
  let reads = 0;
  await page.route("**/browser/request", (r) => {
    reads++;
    return r.fulfill({ status: 404, json: {} });
  });
  await submit(page);
  await expect(page.getByText(/Settlement unconfirmed/)).toBeVisible();
  await page.locator(".pair summary").click();
  await expect(page.getByText("Server details unavailable.")).toBeVisible();
  await expect(page.locator(".rich")).toHaveCount(1);
  expect(reads).toBe(2);
});
test("logout during waiting, back and session expiration", async ({ page }) => {
  const { mode, posts, data } = await setup(page);
  mode.hold = true;
  await page.goto("/about");
  await page.goto(route);
  await submit(page);
  await expect.poll(() => posts.length).toBe(1);
  await page.route("**/browser/me", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.evaluate(() =>
    new BroadcastChannel("ownio.access").postMessage("changed"),
  );
  await expect(page.locator("#username")).toBeVisible();
  mode.release();
  await page.goBack();
  await page.unroute("**/browser/me");
  data.me = { ...(data.me as object), id: randomUUID() };
  await page.goto("/console/playground");
  await expect(field(page)).toHaveValue("");
  await expect(page.locator(".rich")).toHaveCount(0);
  expect(posts.length).toBe(1);
});
test("late tab writes cannot restore deleted chats", async ({
  page,
  context,
}) => {
  const { data } = await setup(page);
  await page.goto(route);
  await field(page).fill("first draft");
  await page.waitForTimeout(200);
  const second = await context.newPage();
  const other = await setup(second);
  other.data.me = data.me;
  await second.goto("/console/playground");
  await expect(field(second)).toHaveValue("first draft");
  page.on("dialog", (d) => d.accept());
  await page.getByLabel("History", { exact: true }).click();
  await page.getByText("Clear all conversations").click();
  await expect(second.getByText(/History changed/)).toBeVisible();
  await field(second).fill("stale draft");
  await page.reload();
  await expect(field(page)).toHaveValue("");
  await second.close();
});
test("long content, local code overflow, keyboard, touch and zoom", async ({
  browser,
}) => {
  const context = await browser.newContext({
    viewport: { width: 320, height: 800 },
    hasTouch: true,
    baseURL: "http://127.0.0.1:8000",
  });
  const page = await context.newPage();
  const { mode, inventory } = await setup(page);
  mode.text = "a".repeat(1000) + "\n\n```text\n" + "b".repeat(500) + "\n```";
  inventory.models[0].id = "x".repeat(128);
  await page.goto("/models");
  await expect(page.locator(".modelcard")).toHaveCount(4);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  await page.goto(route);
  await field(page).fill("Long text");
  await page.getByRole("button", { name: "Send" }).tap();
  await settled(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    320,
  );
  expect(
    await page
      .locator(".snippet pre")
      .evaluate((e) => e.scrollWidth > e.clientWidth),
  ).toBe(true);
  await page.locator(".thread").evaluate((e) => (e.scrollTop = 0));
  await expect(page.getByText("Latest", { exact: true })).toBeVisible();
  await page.getByText("Latest", { exact: true }).tap();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => (document.documentElement.style.zoom = "200%"));
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(1440);
  await context.close();
});
test("exact catalog, no matches, copy fallback, unknown state and safe deep link", async ({
  page,
}) => {
  const { inventory, posts } = await setup(page);
  await page.addInitScript(() =>
    Object.defineProperty(navigator, "clipboard", { value: undefined }),
  );
  await page.goto("/models");
  await page.getByLabel("Search models").fill("not-published");
  await expect(page.getByText(/No matches/)).toBeVisible();
  await page.getByText("Clear", { exact: true }).click();
  await page.getByLabel("Copy qwen3.5-2b").click();
  await expect(page.getByText("Select ID to copy")).toBeVisible();
  inventory.state = "unavailable";
  await page.getByText("Refresh", { exact: true }).click();
  await expect(page.locator(".modelcard [data-state=available]")).toHaveCount(
    0,
  );
  inventory.models = [];
  await page.getByText("Refresh", { exact: true }).click();
  await expect(page.getByText(/No published/)).toBeVisible();
  await page.goto(route + "&evil=1");
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue("");
  expect(posts.length).toBe(0);
});
