import { defineConfig } from "@playwright/test";
import base from "./playwright.ui.config";
const port = Number(process.env.OWNIO_UI_PORT ?? 8018);
const baseURL = "http://127.0.0.1:" + port;
export default defineConfig({
  ...base,
  testMatch: ["task024*.spec.ts", "task025*.spec.ts"],
  timeout: 90000,
  expect: { timeout: 15000 },
  use: { ...base.use, baseURL, actionTimeout: 15000 },
  webServer: {
    command: "node tests/task024-fixture-server.mjs",
    url: baseURL,
    reuseExistingServer: false,
    timeout: 30000,
  },
});
