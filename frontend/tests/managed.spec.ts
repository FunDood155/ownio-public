import { test, expect, type Page } from "@playwright/test";
import { randomBytes } from "node:crypto";
const pw = process.env.OWNIO_FIXTURE_PASSWORD!;
async function signIn(page: Page, name: string, password = pw) {
  await page.locator("#username").fill(name);
  await page.locator("#password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}
test("real browser approval gate, deep link, profile, password and session isolation", async ({
  page,
  browser,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.name));
  page.on("request", (r) => {
    if (r.url().includes("/account/")) {
      const headers = r.headers();
      if (
        headers["x-ownio-csrf"] !== "1" ||
        headers.authorization ||
        !r.url().includes("/account/browser/")
      )
        errors.push("transport");
    }
  });
  await page.goto("/");
  await expect(page.getByText(/No published models/)).toBeVisible();
  await page.goto("/docs");
  await expect(page.locator(".swagger-ui .opblock").first()).toBeVisible();
  await page.goto("/register");
  await page.locator("#display_name").fill("Applicant");
  await page.locator("#username").fill("applicant");
  await page.locator("#password").fill(pw);
  await page.locator("#confirmation").fill(pw);
  await page.getByText("Submit request").click();
  await expect(page.locator("h1")).toHaveText("Approval pending");
  await page.getByText("Return to sign in").click();
  await signIn(page, "applicant");
  await expect(page.getByRole("alert")).toContainText("approved");
  await page.goto("/console/settings");
  await expect(page).toHaveURL(/login\?next=/);
  await signIn(page, "firstdev");
  await expect(page.locator("h1")).toHaveText("Settings");
  expect(
    (await page.context().cookies()).some(
      (c) =>
        c.httpOnly && c.path === "/account/browser" && c.sameSite === "Strict",
    ),
  ).toBe(true);
  await page.reload();
  await page.getByText("Edit", { exact: true }).click();
  await page.locator("#display_name").fill("A".repeat(64));
  await page.getByText("Save changes").click();
  await expect(page.getByRole("status")).toContainText("saved");
  const alt = await browser.newPage();
  await alt.goto("http://127.0.0.1:8000/login");
  await signIn(alt, "firstdev");
  await expect(alt.getByText("fixture-small")).toBeVisible();
  const next = randomBytes(23).toString("hex");
  await page.getByText("Change password").click();
  await page.locator("#current").fill(pw);
  await page.locator("#password").fill(next);
  await page.locator("#confirmation").fill(next);
  await page.getByText("Save changes").click();
  await expect(page.getByRole("status")).toContainText("Password changed");
  await alt.reload();
  await expect(alt.locator("#username")).toBeVisible();
  await alt.close();
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page.getByText("fixture-small")).toBeVisible();
  await expect(page.locator(".metrics strong").nth(2)).toHaveText("75");
  await expect(page.locator(".recent .request:not(.headings)")).toContainText(
    "75",
  );
  await expect(page.locator(".trend-head")).toContainText("75 measured tokens");
  await expect(page.getByText("unknown", { exact: true })).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  if (process.env.OWNIO_EVIDENCE)
    await page.screenshot({
      path: process.env.OWNIO_EVIDENCE + "/managed-overview.png",
      fullPage: true,
    });
  await page.goBack();
  await expect(page.locator("h1")).toHaveText("Settings");
  await page.goForward();
  await page.getByText("Sign out").click();
  await expect(page.locator("#username")).toBeVisible();
  expect((await page.context().cookies()).length).toBe(0);
  await page.goBack();
  await expect(page.locator("#username")).toBeVisible();
  await signIn(page, "seconddev");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page.getByText(/No recorded requests/)).toBeVisible();
  await expect(page.getByText("fixture-small")).toHaveCount(0);
  expect(
    await page.evaluate(() =>
      JSON.stringify([localStorage, sessionStorage]).includes("dev"),
    ),
  ).toBe(false);
  await page.getByText("Sign out").click();
  await signIn(page, "firstdev", next);
  await expect(page.getByText("fixture-small")).toBeVisible();
  expect(errors).toEqual([]);
});
test("real owner login, redirect containment, cross-tab sign out and mobile focus", async ({
  page,
  context,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/login?next=//example.invalid");
  await signIn(page, "xy");
  await expect(page).toHaveURL("http://127.0.0.1:8000/console/");
  const trigger = page.getByLabel("Open navigation");
  await trigger.click();
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await trigger.click();
  await page.getByRole("dialog").getByText("Settings", { exact: true }).click();
  await expect(page.locator("h1")).toHaveText("Settings");
  await page.getByText("Porcelain").click();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "porcelain");
  await page.getByText("Change password").click();
  await expect(page.getByText(/13–128/)).toBeVisible();
  await page.getByText("Cancel").click();
  const second = await context.newPage();
  await second.goto("/console/");
  await second.getByText("Sign out").click();
  await expect(page.locator("#username")).toBeVisible();
  await expect(page.getByText("Change password")).toHaveCount(0);
  await second.close();
});
test("wrong current password clears secrets and keeps the session", async ({
  page,
}) => {
  await page.goto("/login?next=%2Fconsole%2Fsettings");
  await signIn(page, "seconddev");
  await page.getByText("Change password").click();
  const generated = randomBytes(20).toString("hex");
  for (const id of ["current", "password", "confirmation"])
    await page.locator("#" + id).fill(generated);
  await page.getByText("Save changes").click();
  await expect(page.getByRole("alert")).toContainText(
    "Current password is incorrect",
  );
  for (const id of ["current", "password", "confirmation"])
    await expect(page.locator("#" + id)).toHaveValue("");
  await page.getByText("Cancel").click();
  await page.getByText("Sign out").click();
  await expect(page.locator("#username")).toBeVisible();
});
