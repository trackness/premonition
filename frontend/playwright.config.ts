import { defineConfig } from "@playwright/test";

const { BASE_URL } = process.env;
const baseURL =
  BASE_URL ?? `http://localhost:${process.env.FRONTEND_PORT || 5173}`;

export default defineConfig({
  testDir: "./e2e",
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  // Below the jobs' 15-minute limit, so Playwright stops first and still writes its report.
  globalTimeout: process.env.CI ? 5 * 60 * 1000 : undefined,
  // Only in CI: after a local failure the HTML reporter serves its report and waits.
  reporter: process.env.CI ? [["failures"], ["html"]] : "list",
  use: {
    baseURL,
    trace: "on-first-retry",
  },
  // BASE_URL names an instance that already runs.
  webServer: BASE_URL
    ? undefined
    : {
        command: "task dev",
        cwd: "..",
        url: `${baseURL}/healthz`,
        reuseExistingServer: !process.env.CI,
        // task dev runs the whole setup first.
        timeout: 120_000,
        // The default, SIGKILL, would skip the application's cleanup.
        gracefulShutdown: { signal: "SIGINT", timeout: 15_000 },
      },
  projects: [
    { name: "dev", testIgnore: ["packaged/**"] },
    { name: "packaged", testDir: "./e2e/packaged" },
  ],
});
