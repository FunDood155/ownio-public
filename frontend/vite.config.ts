import { defineConfig } from "vitest/config";
import { loadEnv } from "vite";
import { readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";
import { tailnetOrigin } from "./src/public-origin";
export default defineConfig(({ mode }) => {
  const info = mode === "public-site";
  const env = loadEnv(mode, process.cwd(), "VITE_");
  if (info || mode === "cloud") {
    const origin = tailnetOrigin(env.VITE_OWNIO_CONSOLE_ORIGIN);
    if (mode === "cloud" && (!/^https:\/\/[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$/.test(origin) || new URL(origin).origin !== origin)) throw Error("Canonical public ingress name required");
    if (mode === "cloud" && process.env.VERCEL === "1") {
      // A separate staged template, not the historical informational preview.
      const config = JSON.parse(readFileSync("vercel.json", "utf8"));
      if (process.env.OWNIO_INGRESS_ORIGIN !== origin + ":8443" ||
          !/^https:\/\/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.vercel\.app$/.test(process.env.OWNIO_WEB_ORIGIN ?? "") ||
          !/^[a-f0-9]{64}$/.test(process.env.OWNIO_BFF_SECRET ?? "") ||
          !config.headers?.some((rule: {headers: {key: string; value: string}[]}) =>
            rule.headers.some(h => h.key === "Content-Security-Policy" &&
              h.value.includes("connect-src 'self' " + origin + ":8443;")))) {
        throw Error("Cloud Vercel configuration is incomplete or inconsistent");
      }
    }
  }
  return {
    plugins: [react(), tailwind()],
    server: { host: "127.0.0.1" },
    build: {
      outDir: info ? "dist-public" : mode === "cloud" ? "dist-cloud" : "dist",
      rollupOptions: info ? { input: "public-site.html" } : { output: { manualChunks: { validation: ["zod"] } } },
      assetsDir: "ui-assets",
      assetsInlineLimit: 0,
    },
    test: { environment: "jsdom", include: ["tests/*.test.tsx"] },
  };
});
