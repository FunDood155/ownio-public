import { defineConfig } from "@playwright/test";
import { randomBytes } from "node:crypto";
process.env.OWNIO_FIXTURE_PASSWORD ??= randomBytes(24).toString("hex");
export default defineConfig({
  testDir: "tests",
  testMatch: process.env.OWNIO_FAKE_FLEET === "1" ? "*.fleet.ts" : "*.spec.ts",
  workers: 1,
  retries: 0,
  timeout: 60000,
  use: {
    baseURL: "http://127.0.0.1:8000",
    launchOptions: { executablePath: process.env.OWNIO_CHROMIUM },
    trace: "off",
    screenshot: "off",
    video: "off",
    reducedMotion: "reduce",
  },
  webServer: {
    command: "python -m frontend.tests.server",
    cwd: "..",
    url: "http://127.0.0.1:8000/",
    reuseExistingServer: false,
    timeout: 25000,
  },
});
