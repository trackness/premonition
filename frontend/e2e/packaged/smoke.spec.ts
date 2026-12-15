import { expect, test } from "@playwright/test";
import { projectName } from "../../src/project";

test("the packaged SPA shows the name and reaches the API", async ({
  page,
  request,
}) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(projectName);
  await expect(page.getByRole("status")).toHaveText("API connected");
  await expect(page.getByRole("button", { name: /devtools/i })).toHaveCount(0);
  expect(
    (await request.get("/favicon.svg")).headers()["content-type"],
  ).toContain("image/svg+xml");
});

test("a direct link to a nested route returns the SPA", async ({ page }) => {
  const direct = await page.goto("/nested/route");
  expect(direct?.status()).toBe(200);
  await expect(
    page.getByRole("heading", { name: "Page not found" }),
  ).toBeVisible();
});
