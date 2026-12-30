import { test, expect } from "@playwright/test";
import { spawnSync } from "node:child_process";

test("personal owner key and nine rendered clients against managed Central", async ({
  page,
}) => {
  test.setTimeout(110000);
  await page.goto("/console/docs");
  await page.locator("#username").fill("xy");
  await page.locator("#password").fill(process.env.OWNIO_FIXTURE_PASSWORD!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.locator("h1")).toHaveText("Integration guide");
  await page.getByText("Back to API keys").click();
  await page.getByText("Create key", { exact: true }).click();
  await page.locator("#label").fill("Local integration");
  const response = page.waitForResponse("**/browser/key-create");
  await page.locator("#days").fill("1");
  await page.locator("#days").press("Enter");
  const { secret, id } = await (await response).json();
  await expect(page.getByText("Save your secret once")).toBeVisible();
  await page.getByText("I stored it securely").click();
  const row = page.locator("article").first();
  await row.getByText("Rename").click();
  await page.locator("#label").fill("Renamed client");
  await page.locator("#label").press("Enter");
  await expect(row).toContainText("Renamed client");
  await page.getByText("Integration guide").click();
  function run(lang: string, code: string, key?: string) {
    const command =
      lang === "Python"
        ? "python"
        : lang === "Node.js"
          ? process.execPath
          : "bash";
    const result = spawnSync(
      command,
      lang === "Node.js" ? ["--input-type=module"] : [],
      {
        input: code,
        encoding: "utf8",
        timeout: 18000,
        env: { PATH: process.env.PATH, OWNIO_API_KEY: key },
      },
    );
    expect(result.signal === null && !result.error).toBe(true);
    expect((result.stdout + result.stderr).includes(secret)).toBe(false);
    return { ok: result.status === 0, text: result.stdout };
  }
  let list = "";
  for (const lang of ["cURL", "Python", "Node.js"]) {
    await page.getByRole("button", { name: lang, exact: true }).click();
    const snippets = await page.locator("section pre").allTextContents();
    expect(snippets.length).toBe(3);
    for (const [i, code] of snippets.entries()) {
      expect(code.includes(secret)).toBe(false);
      expect(run(lang, code).ok).toBe(false);
      expect(run(lang, code, "invalid").ok).toBe(false);
      const result = run(lang, code, secret);
      expect(result.ok, lang + " " + i).toBe(true);
      expect(
        result.text.includes(
          i === 0 ? "qwen3.5-2b" : i === 1 ? "finish_reason" : "private answer",
        ) && result.text.trim().length > 0,
      ).toBe(true);
      if (i === 0 && lang === "cURL") list = code;
    }
  }
  await page.getByText("Mark guide reviewed").click();
  await page.getByText("Back to API keys").click();
  await page.getByText("First integration", { exact: true }).click();
  await expect(page.getByText(/6 successful/)).toBeVisible();
  await expect(row).not.toContainText("No record");
  const usage = page.waitForRequest("**/browser/analytics");
  await row.getByText("Usage").click();
  expect((await usage).postDataJSON()).toEqual({
    key_id: id,
    period: "7d",
    source: "api",
  });
  await expect(page.locator("dd")).toHaveText(["6", "30", "6", "30", "6"]);
  await page.getByText("Open key analytics").click();
  await expect(page.locator(".report-metrics strong").first()).toHaveText("6");
  await expect(page.locator(".report-scope")).toContainText("Renamed client");
  await page.getByText("View history").click();
  await expect(page.locator("button.history-row")).toHaveCount(6);
  const download = page.waitForEvent("download");
  await page.getByText("Export CSV").click();
  const bytes = await (
    await import("node:fs/promises")
  ).readFile(await (await download).path(), "utf8");
  expect(bytes.includes(secret)).toBe(false);
  expect(bytes.includes("private answer")).toBe(false);
  expect(bytes.trim().split("\n")).toHaveLength(7);
  await page.getByRole("link", { name: "API keys", exact: true }).click();
  await row.getByText("Usage").click();
  await page.keyboard.press("Escape");
  await row.getByText("Revoke").click();
  await page.getByText("Revoke key", { exact: true }).last().click();
  await expect(row).toContainText("Revoked");
  await expect(page.getByText("0 / 5 active")).toBeVisible();
  expect(run("cURL", list, secret).ok).toBe(false);
});
