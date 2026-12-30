import { test, expect } from "@playwright/test";
import { fixture } from "./fixtures";
for (const [width, height] of [
  [1440, 900],
  [768, 1024],
  [390, 844],
  [320, 800],
]) {
  test("visual " + width, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.name));
    page.on("request", (req) => {
      if (new URL(req.url()).origin !== "http://127.0.0.1:8000")
        errors.push("external");
    });
    page.on("response", (r) => {
      if (
        ["font", "script", "stylesheet"].includes(r.request().resourceType()) &&
        !r.ok()
      )
        errors.push("asset");
    });
    const data = await fixture(page);
    await page.setViewportSize({ width, height });
    for (const theme of ["graphite", "porcelain"]) {
      await page.goto("/about");
      await page.evaluate((t) => localStorage.setItem("ownio.theme", t), theme);
      for (const [name, path] of Object.entries({
        home: "/",
        login: "/login",
        register: "/register",
        pending: "/pending",
        overview: "/console/",
        settings: "/console/settings",
        offline: "/console/",
      })) {
        const saved = { ...data };
        if (name === "offline") {
          data.catalog = {
            state: "offline",
            as_of: new Date().toISOString(),
            models: [],
          };
          data.analytics = {
            ...(data.analytics as object),
            days: [],
            totals: { requests: 0, total_tokens: null, measured_samples: 0 },
          };
          data.requests = { partial: false, items: [] };
          data.usage = {
            ...(data.usage as object),
            used: {
              rpm: 0,
              daily: 0,
              tokens: 0,
              keys: 0,
              reset_utc:
                new Date(Date.now() + 86400000).toISOString().slice(0, 10) +
                "T00:00:00Z",
            },
            remaining: { rpm: 5, daily: 100, tokens: 75000, keys: 5 },
          };
        }
        await page.goto(path);
        await expect(page.locator("html")).toHaveCSS(
          "color-scheme",
          theme === "graphite" ? "dark" : "light",
        );
        await expect(page.locator("h1")).toBeVisible();
        if (name === "overview")
          await expect(page.getByText("224", { exact: true })).toBeVisible();
        if (name === "offline")
          await expect(page.getByText(/No recorded requests/)).toBeVisible();
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(120);
        expect(
          await page.evaluate(() => document.documentElement.scrollWidth),
          name,
        ).toBeLessThanOrEqual(width);
        if (process.env.OWNIO_EVIDENCE)
          await page.screenshot({
            fullPage: true,
            path:
              process.env.OWNIO_EVIDENCE +
              "/" +
              name +
              "-" +
              width +
              "-" +
              theme +
              ".png",
          });
        Object.assign(data, saved);
      }
    }
    expect(errors).toEqual([]);
  });
}
test("header vectors, favicon sizes and text contrast", async ({ page }) => {
  await fixture(page);
  await page.goto("/");
  await expect(page.locator("link[rel=icon]")).toHaveAttribute(
    "href",
    "/ui-assets/favicon.svg",
  );
  for (const theme of ["graphite", "porcelain"]) {
    const contrast = await page.evaluate((t) => {
      document.documentElement.dataset.theme = t;
      const style = getComputedStyle(document.documentElement);
      function luminance(name: string) {
        const ctx = document.createElement("canvas").getContext("2d")!;
        ctx.fillStyle = style.getPropertyValue("--" + name).trim();
        const hex = ctx.fillStyle.slice(1);
        return [0.2126, 0.7152, 0.0722].reduce((s, v, i) => {
          const c = parseInt(hex.slice(2 * i, 2 * i + 2), 16) / 255;
          return (
            s + v * (c < 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
          );
        }, 0.05);
      }
      return Math.min(
        ...["text", "muted", "danger", "warning", "success"].flatMap((f) =>
          ["canvas", "sidebar", "panel", "raised"].map((b) =>
            Math.max(luminance(f) / luminance(b), luminance(b) / luminance(f)),
          ),
        ),
      );
    }, theme);
    expect(contrast).toBeGreaterThanOrEqual(4.5);
  }
  await page.evaluate(() => {
    const original = document.querySelector("header .brand svg")!;
    const proof = document.createElement("div");
    proof.id = "proof";
    proof.style.width = "620px";
    for (const dark of [true, false]) {
      const row = document.createElement("div");
      row.style.cssText =
        "padding:24px;display:flex;gap:22px;align-items:center;background:" +
        (dark ? "#141414;color:#f5f5f5" : "#f5f5f3;color:#181818");
      for (const width of [400, 114]) {
        const logo = original.cloneNode(true) as SVGElement;
        logo.style.width = width + "px";
        row.append(logo);
      }
      proof.append(row);
      const sizes = document.createElement("div");
      sizes.style.cssText = row.style.cssText;
      for (const width of [16, 24, 32, 40]) {
        const icon = new Image(width, width);
        icon.src = "/ui-assets/favicon.svg";
        sizes.append(icon);
        const svg = original.cloneNode(true) as SVGElement;
        svg.querySelector("g")!.remove();
        svg.setAttribute("viewBox", "0 0 273 258");
        svg.style.width = width + "px";
        sizes.append(svg);
      }
      proof.append(sizes);
    }
    document.body.replaceChildren(proof);
  });
  await page.evaluate(() =>
    Promise.all(Array.from(document.images, (i) => i.decode())),
  );
  if (process.env.OWNIO_EVIDENCE)
    await page
      .locator("#proof")
      .screenshot({ path: process.env.OWNIO_EVIDENCE + "/logo.png" });
});
