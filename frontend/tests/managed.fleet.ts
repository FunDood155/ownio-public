import { expect, test } from "@playwright/test";
test("cookie-only zero-key JSON, SSE, reservation and disconnect", async ({
  page,
}) => {
  const dispatched: string[] = [];
  page.on("request", (req) => {
    if (req.url().endsWith("/browser/playground")) {
      expect(req.headers().authorization).toBeUndefined();
      expect(req.headers()["x-ownio-csrf"]).toBe("1");
      dispatched.push(req.postDataJSON().stream ? "sse" : "json");
    }
  });
  await page.goto("/models");
  await page
    .locator(".modelcard")
    .first()
    .getByText("Open in Playground")
    .click();
  await page.locator("#username").fill("seconddev");
  await page.locator("#password").fill(process.env.OWNIO_FIXTURE_PASSWORD!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const field = page.getByLabel("Message", { exact: true });
  await expect(field).toBeVisible();
  const account = (op: string, body = {}) =>
    page.evaluate(
      async ({ op, body }) =>
        (
          await fetch("/account/browser/" + op, {
            method: "POST",
            headers: {
              "X-Ownio-CSRF": "1",
              "Content-Type": "application/json",
            },
            body: JSON.stringify(body),
          })
        ).json(),
      { op, body },
    );
  expect(await account("keys")).toEqual([]);
  expect((await account("usage")).used).toMatchObject({
    tokens: 0,
    daily: 0,
    keys: 0,
  });
  const send = page.getByRole("button", { name: "Send", exact: true });
  for (const stream of [false, true]) {
    await page.getByLabel("Generation controls", { exact: true }).click();
    await page.getByLabel("Stream response").setChecked(stream);
    await page.keyboard.press("Escape");
    await field.fill(stream ? "Second example" : "First example");
    const reply = page.waitForResponse("**/browser/playground");
    await send.click();
    await expect
      .poll(async () => (await account("usage")).outstanding?.charged)
      .toBe(5120);
    const r = await reply;
    expect(r.status()).toBe(200);
    const id = r.headers()["x-request-id"];
    await expect(page.locator(".rich")).toHaveCount(stream ? 2 : 1);
    await expect(page.getByText(/Request completed/)).toBeVisible();
    expect(await account("request", { id })).toMatchObject({
      key_id: null,
      model: "qwen3.5-2b",
      source: "playground",
      outcome: "completed",
      charged: 5,
      total_tokens: 5,
    });
    await page.locator(".pair summary").last().click();
    await expect(page.locator(".stats").last()).toContainText("measured");
  }
  expect((await account("usage")).used).toMatchObject({ daily: 2, tokens: 10 });
  await field.fill("Stop this synthetic turn");
  await send.click();
  await expect
    .poll(async () => (await account("usage")).outstanding?.outcome)
    .toBe("running");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByText(/Stopped locally/)).toBeVisible();
  await expect
    .poll(async () => (await account("usage")).outstanding)
    .toBeNull();
  const usage = await account("usage"),
    row = (await account("requests", { period: "7d" })).items[0];
  expect(row).toMatchObject({
    outcome: "cancelled",
    source: "playground",
    key_id: null,
  });
  expect(usage.used.daily).toBe(3);
  expect(usage.used.tokens).toBe(10 + row.charged);
  expect(await account("keys")).toEqual([]);
  expect(dispatched).toEqual(["json", "sse", "sse"]);
  await page.locator(".stats a").last().click();
  await expect(page.locator(".request-detail dl")).toContainText("Playground");
  await page.keyboard.press("Escape");
  await page.getByRole("link", { name: "Overview" }).click();
  await page
    .getByRole("link", { name: "Analytics", exact: true })
    .last()
    .click();
  await expect(page.locator(".report-metrics strong").nth(0)).toHaveText("3");
  await expect(page.locator(".report-metrics strong").nth(1)).toHaveText("10");
  await expect(page.locator(".report-metrics strong").nth(2)).toHaveText(
    usage.used.tokens.toLocaleString("en-US"),
  );
  await expect(page.locator(".breakdown").nth(1)).toContainText("No key");
  console.log(
    "Synthetic totals",
    usage.used.daily,
    usage.used.tokens,
    row.outcome,
    row.charged,
    row.provenance,
  );
});
