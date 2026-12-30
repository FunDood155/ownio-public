import { defineConfig } from "@playwright/test";
// Synthetic browser suites only. No gateway, database, or real inference.
const port = Number(process.env.OWNIO_UI_PORT ?? 8000);
const baseURL = "http://127.0.0.1:" + port;
export default defineConfig({
  testDir: "tests",
  testMatch: [
    "task023*.spec.ts",
    "visual.spec.ts",
    "failure.spec.ts",
    "keys.spec.ts",
    "play.spec.ts",
  ],
  workers: 1,
  timeout: 90000,
  use: {
    baseURL,
    launchOptions: {
      executablePath: process.env.OWNIO_CHROMIUM,
      args: ["--no-sandbox"],
    },
    reducedMotion: "reduce",
    trace: "off",
  },
  webServer: {
    command: `npm exec -- vite ${process.env.OWNIO_UI_DEV === "1" ? "" : "preview"} --host 127.0.0.1 --port ${port} --strictPort`,
    url: baseURL,
    reuseExistingServer: false,
    timeout: 30000,
  },
});
