import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout } from "node:timers/promises";
import type { TestProject } from "vitest/node";

declare module "vitest" {
  export interface ProvidedContext {
    apiBaseUrl: string;
  }
}

export default async function setup(project: TestProject) {
  const url = project.getProvidedContext().apiBaseUrl;
  const dataDir = mkdtempSync(path.join(tmpdir(), "backend-"));
  const env = {
    ...process.env,
    UVICORN_HOST: "127.0.0.1",
    UVICORN_PORT: new URL(url).port,
    DATABASE_PATH: path.join(dataDir, "app.db"),
    PYTHON_DOTENV_DISABLED: "1",
    // Whatever OTEL_* variables a developer has exported, nothing leaves the test backend.
    OTEL_SDK_DISABLED: "true",
  };
  const server = spawn(
    "uv run alembic upgrade head && uv run uvicorn app.main:create_app --factory",
    {
      cwd: path.resolve(import.meta.dirname, "../../../backend"),
      env,
      stdio: "inherit",
      shell: true,
      detached: true,
    },
  );
  // Nothing of this backend is kept, so its whole process group is killed, as Playwright's webServer does.
  function stop() {
    process.off("exit", stop);
    if (server.exitCode === null && server.signalCode === null)
      process.kill(-server.pid!, "SIGKILL");
    rmSync(dataDir, { recursive: true, force: true });
  }
  // An interrupted Vitest and a failed setup exit without the teardown.
  process.on("exit", stop);

  const deadline = AbortSignal.timeout(60_000);
  while (
    !(await fetch(`${url}/healthz`, { signal: deadline }).then(
      (response) => response.ok,
      () => false,
    ))
  ) {
    if (server.exitCode !== null || deadline.aborted)
      throw new Error(
        `The backend exited or did not answer ${url}/healthz within 60 s`,
      );
    await setTimeout(200);
  }
  return stop;
}
