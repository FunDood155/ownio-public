/* global URL, console */
import assert from "node:assert/strict";
import process from "node:process";
import { chromium } from "@playwright/test";

const origin = "http://127.0.0.1:8000";
const browser = await chromium.launch({
  executablePath: process.env.OWNIO_CHROMIUM,
});
try {
  let password = "";
  for await (const chunk of process.stdin) password += chunk;
  const page = await browser.newPage();
  const issues = [];
  page.on("pageerror", () => issues.push("page error"));
  page.on("request", (r) => {
    if (new URL(r.url()).origin !== origin || r.headers().authorization)
      issues.push("unexpected transport");
  });
  assert((await page.goto(origin + "/login")).ok());
  await page.locator("#username").fill("developer1");
  await page.locator("#password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await page.waitForURL(/\/console\//);
  await page.goto(origin + "/console/playground");
  await page.getByLabel("Model", { exact: true }).selectOption("qwen3.5-2b");
  await page.getByLabel("Message", { exact: true }).fill("Test prompt");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await page.getByText("synthetic", { exact: true }).first().waitFor();
  await page
    .getByText(/9 charged tokens · measured/)
    .first()
    .waitFor();
  assert.deepEqual(issues, []);
  console.log(
    "PASS Chromium Playground session, streaming and measured settlement",
  );
} finally {
  await browser.close();
}
