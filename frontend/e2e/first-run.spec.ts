import { expect, test } from "@playwright/test";
import { projectName } from "../src/project";

test("the first page shows the project name and a connected API", async ({
  page,
  request,
}) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(projectName);
  await expect(page.getByRole("status")).toHaveText("API connected");
  expect(
    await page.evaluate(
      () => window.__RUNTIME_CONFIG__?.telemetry?.serviceName,
    ),
  ).toBeTruthy();
  await expect(page.getByRole("button", { name: /devtools/i })).toHaveCount(2);
  expect(
    (await request.get("/favicon.svg")).headers()["content-type"],
  ).toContain("image/svg+xml");
});
