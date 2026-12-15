import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { delay, passthrough } from "msw";
import { http, HttpResponse } from "msw/http";
import { expect } from "vitest";
import { page } from "vitest/browser";
import { projectName } from "@/project";
import { createAppRouter } from "@/router";
import { test } from "@/test/extend";
import { renderWithQuery, testQueryClient } from "@/test/render";

async function openHome() {
  const queryClient = testQueryClient();
  const router = createAppRouter(
    queryClient,
    createMemoryHistory({ initialEntries: ["/"] }),
  );
  await renderWithQuery(<RouterProvider router={router} />, queryClient);
}

test("shows the name and Connecting while /healthz is pending", async ({
  network,
}) => {
  network.use(http.get("/healthz", () => delay("infinite")));
  await openHome();
  await expect
    .element(page.getByRole("heading", { level: 1 }))
    .toHaveTextContent(projectName);
  await expect
    .element(page.getByRole("status"))
    .toHaveTextContent("Connecting to API…");
});

test("shows API connected once /healthz answers", async ({ network }) => {
  network.use(http.get("/healthz", () => passthrough()));
  await openHome();
  await expect
    .element(page.getByRole("status"))
    .toHaveTextContent("API connected");
});

test("shows the failure when the API cannot be reached", async ({
  network,
}) => {
  network.use(http.get("/healthz", () => HttpResponse.error()));
  await openHome();
  await expect
    .element(page.getByRole("status"))
    .toHaveTextContent("Couldn’t reach the API");
});

test("the application's router restores scroll positions", () => {
  expect(createAppRouter(testQueryClient()).options.scrollRestoration).toBe(
    true,
  );
});
