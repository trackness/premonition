import { useSuspenseQuery } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRouteWithContext,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { expect, test } from "vitest";
import { page } from "vitest/browser";
import { projectName } from "@/project";
import { createAppRouter, routerDefaults } from "@/router";
import type { RouterContext } from "@/routes/__root";
import { renderWithQuery, testQueryClient } from "@/test/render";

let failuresLeft = 0;
const flakyQuery = {
  queryKey: ["flaky"],
  queryFn: () =>
    failuresLeft-- > 0
      ? Promise.reject(new Error("transient"))
      : Promise.resolve("Recovered"),
};

function Flaky() {
  return <p>{useSuspenseQuery(flakyQuery).data}</p>;
}

const root = createRootRouteWithContext<RouterContext>()({ component: Outlet });
const home = createRoute({
  getParentRoute: () => root,
  path: "/",
  component: () => <p>Home</p>,
});
const slow = createRoute({
  getParentRoute: () => root,
  path: "/slow",
  loader: () => new Promise((resolve) => setTimeout(resolve, 2500)),
  component: () => <p>Slow page</p>,
});
const flaky = createRoute({
  getParentRoute: () => root,
  path: "/flaky",
  loader: ({ context }) =>
    context.queryClient.query({ ...flakyQuery, staleTime: "static" }),
  component: Flaky,
});
const flakyWithoutLoader = createRoute({
  getParentRoute: () => root,
  path: "/flaky-without-loader",
  component: Flaky,
});

async function open(path: string) {
  const queryClient = testQueryClient();
  const history = createMemoryHistory({ initialEntries: [path] });
  const router = createRouter({
    routeTree: root.addChildren([home, slow, flaky, flakyWithoutLoader]),
    context: { queryClient },
    history,
    ...routerDefaults,
  });
  await renderWithQuery(<RouterProvider router={router} />, queryClient);
}

test("the page is titled with the project's name", async () => {
  const queryClient = testQueryClient();
  const history = createMemoryHistory();
  await renderWithQuery(
    <RouterProvider router={createAppRouter(queryClient, history)} />,
    queryClient,
  );
  await expect.poll(() => document.title, { timeout: 5000 }).toBe(projectName);
});

test("a slow navigation shows the loading status after the default delay", async () => {
  await open("/slow");
  expect(page.getByRole("status").query()).toBeNull();
  await expect
    .element(page.getByRole("status"), { timeout: 2000 })
    .toHaveTextContent("Loading…");
  await expect
    .element(page.getByText("Slow page"), { timeout: 5000 })
    .toBeVisible();
});

test("an unknown route shows not found with a link home", async () => {
  await open("/does-not-exist");
  await expect
    .element(page.getByRole("heading", { name: "Page not found" }))
    .toBeVisible();
  await page.getByRole("link", { name: "Go to the home page" }).click();
  await expect.element(page.getByText("Home")).toBeVisible();
});

test("Try again recovers after a transient failure", async () => {
  failuresLeft = 1;
  await open("/flaky");
  await expect
    .element(page.getByRole("status"))
    .toHaveTextContent("Something went wrong.");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect.element(page.getByText("Recovered")).toBeVisible();
});

test("Try again refetches a failed query that no loader reads", async () => {
  failuresLeft = 1;
  await open("/flaky-without-loader");
  await expect
    .element(page.getByRole("status"))
    .toHaveTextContent("Something went wrong.");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect.element(page.getByText("Recovered")).toBeVisible();
});
