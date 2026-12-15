import { rmSync } from "node:fs";
import { createServer } from "node:net";
import { playwright } from "@vitest/browser-playwright";
import { defineConfig, mergeConfig } from "vitest/config";
import viteConfig, { backendProxy } from "./vite.config.ts";

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as { port: number };
      server.close(() => resolve(port));
    });
  });
}

// src/test/backend.ts starts the backend the contract tests call here.
const apiBaseUrl = `http://127.0.0.1:${await freePort()}`;

// Overlapping runs rebuild a shared optimizer cache under each other and fail, so each process gets its own, removed on exit.
const cacheDir = `node_modules/.vite/browser-${process.pid}`;
process.on("exit", () => rmSync(cacheDir, { recursive: true, force: true }));

export default mergeConfig(
  viteConfig,
  defineConfig({
    test: {
      coverage: {
        include: ["src/**/*.{ts,tsx}"],
        exclude: [
          "src/client/**",
          "src/routeTree.gen.ts",
          "src/test/**",
          "src/**/*.test.{ts,tsx}",
        ],
      },
      projects: [
        {
          test: {
            name: "unit",
            include: ["src/**/*.test.ts"],
          },
        },
        {
          server: { proxy: backendProxy(apiBaseUrl) },
          cacheDir,
          test: {
            name: "browser",
            include: ["src/**/*.test.tsx"],
            provide: { apiBaseUrl },
            globalSetup: ["src/test/backend.ts"],
            browser: {
              enabled: true,
              headless: true,
              provider: playwright(),
              instances: [{ browser: "chromium" }],
            },
          },
        },
      ],
    },
  }),
);
