import { context, logs, propagation, trace } from "@opentelemetry/api";
import { QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRouteWithContext,
  createRoute,
  createRouter,
  notFound,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { passthrough } from "msw";
import { http, HttpResponse } from "msw/http";
import type { ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, vi } from "vitest";
import { page } from "vitest/browser";
import { routerDefaults } from "@/router";
import type { RouterContext } from "@/routes/__root";
import { test as networkTest } from "@/test/extend";
import { testQueryClient } from "@/test/render";
import { productionErrorHandlers } from "./report";
import { startTelemetry } from "./start";

type Exported = {
  traceId?: string;
  spanId?: string;
  attributes?: { key: string; value: { stringValue?: string } }[];
};
type Traces = { resourceSpans: { scopeSpans: { spans: Exported[] }[] }[] };
type Logs = {
  resourceLogs: { scopeLogs: { logRecords: Exported[] }[] }[];
};

const config = {
  logsEndpoint: "https://otel.test/v1/logs",
  tracesEndpoint: "https://otel.test/v1/traces",
  serviceName: "browser-test",
};
const nativeFetch = globalThis.fetch;
let sdk: ReturnType<typeof startTelemetry>;

// What the browser exported, to whichever address.
const test = networkTest.extend("exported", ({ network }) => {
  const spans: Exported[] = [];
  const exceptions: (string | undefined)[] = [];
  network.use(
    http.post<never, Traces>("*/v1/traces", async ({ request }) => {
      const { resourceSpans } = await request.json();
      spans.push(
        ...resourceSpans.flatMap((r) => r.scopeSpans.flatMap((s) => s.spans)),
      );
      return HttpResponse.json({});
    }),
    http.post<never, Logs>("*/v1/logs", async ({ request }) => {
      const { resourceLogs } = await request.json();
      exceptions.push(
        ...resourceLogs
          .flatMap((r) => r.scopeLogs.flatMap((s) => s.logRecords))
          .map((record) => attribute(record, "exception.message")),
      );
      return HttpResponse.json({});
    }),
  );
  return { spans, exceptions };
});

const attribute = (item: Exported, name: string) =>
  item.attributes?.find(({ key }) => key === name)?.value.stringValue;

async function request(url: string): Promise<void> {
  await (await fetch(url)).text();
  // The fetch instrumentation ends a span after it has read a clone of the response body.
  await new Promise((resolve) => setTimeout(resolve, 100));
}

async function stop(): Promise<void> {
  await sdk?.shutdown();
  sdk = undefined;
}

afterEach(async () => {
  await stop();
  trace.disable();
  context.disable();
  propagation.disable();
  logs.disable();
  vi.restoreAllMocks();
});

const root = createRootRouteWithContext<RouterContext>()({ component: Outlet });
const failing = createRoute({
  getParentRoute: () => root,
  path: "/failing",
  component: function Failing(): never {
    throw new Error("boundary failure");
  },
});
const missing = createRoute({
  getParentRoute: () => root,
  path: "/missing",
  component: function Missing() {
    throw notFound();
  },
  // Only the throwing route's own notFoundComponent catches a notFound() thrown while rendering.
  notFoundComponent: routerDefaults.defaultNotFoundComponent,
});
const routeTree = root.addChildren([failing, missing]);

function render(node: ReactNode): () => void {
  const container = document.body.appendChild(document.createElement("div"));
  const reactRoot = createRoot(container, productionErrorHandlers);
  reactRoot.render(node);
  return () => {
    reactRoot.unmount();
    container.remove();
  };
}

function mount(path: string): () => void {
  const queryClient = testQueryClient();
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: [path] }),
    ...routerDefaults,
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

test("without an address nothing starts", () => {
  expect(startTelemetry(undefined)).toBeUndefined();
  expect(
    startTelemetry({ ...config, logsEndpoint: null, tracesEndpoint: null }),
  ).toBeUndefined();
  expect(globalThis.fetch).toBe(nativeFetch);
});

test.for([
  {
    signal: "logs",
    oneSignal: { ...config, tracesEndpoint: null },
    messages: ["only one"],
    spanCount: 0,
  },
  {
    signal: "traces",
    oneSignal: { ...config, logsEndpoint: null },
    messages: [],
    spanCount: 1,
  },
])(
  "with only an address for $signal the other signal is sent nowhere",
  async ({ oneSignal, messages, spanCount }, { network, exported }) => {
    network.use(http.get("/healthz", () => passthrough()));
    sdk = startTelemetry(oneSignal);
    await request("/healthz");
    reportError(new Error("only one"));
    await stop();
    expect(exported.exceptions).toEqual(messages);
    expect(exported.spans).toHaveLength(spanCount);
  },
);

test("a request gives one span, in the backend's trace, without its secrets", async ({
  network,
  exported,
}) => {
  let traceparent: string | null = null;
  network.use(
    http.get("/api/owners", ({ request }) => {
      traceparent = request.headers.get("traceparent");
      return passthrough();
    }),
  );
  sdk = startTelemetry(config);
  await request("/api/owners?code=SECRET&sig=SECRET&page=1");
  await stop();
  const [span, ...others] = exported.spans;
  expect(others).toEqual([]);
  expect(attribute(span, "url.full")).toBe(
    `${location.origin}/api/owners?code=REDACTED&sig=REDACTED&page=1`,
  );
  expect(traceparent).toBe(`00-${span.traceId}-${span.spanId}-01`);
});

test("an unhandled error and an unhandled rejection are each recorded once", async ({
  exported,
}) => {
  sdk = startTelemetry(config);
  reportError(new TypeError("uncaught failure"));
  void Promise.reject(new Error("unhandled rejection"));
  await new Promise((resolve) => setTimeout(resolve, 100)); // the browser reports a rejection in a later task
  await stop();
  expect(exported.exceptions).toEqual([
    "uncaught failure",
    "unhandled rejection",
  ]);
});

test("an error a boundary catches is recorded once", async ({ exported }) => {
  sdk = startTelemetry(config);
  const unmount = mount("/failing");
  await expect
    .element(page.getByRole("status"))
    .toHaveTextContent("Something went wrong.");
  unmount();
  await stop();
  expect(exported.exceptions).toEqual(["boundary failure"]);
});

test("a page that is not found is no error", async ({ exported }) => {
  sdk = startTelemetry(config);
  const unmount = mount("/missing");
  await expect
    .element(page.getByRole("heading", { name: "Page not found" }))
    .toBeVisible();
  unmount();
  await stop();
  expect(exported.exceptions).toEqual([]);
});

test("an error React recovers from is recorded once, as the original", async ({
  exported,
}) => {
  sdk = startTelemetry(config);
  let calls = 0;
  function FlakyOnce() {
    calls += 1;
    if (calls === 1) throw new Error("first render failed");
    return <p>Recovered</p>;
  }
  const unmount = render(<FlakyOnce />);
  await expect.element(page.getByText("Recovered")).toBeVisible();
  unmount();
  await stop();
  expect(exported.exceptions).toEqual(["first render failed"]);
});
