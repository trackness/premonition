// First, so that telemetry runs before any other library.
import "./telemetry/start";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ReactQueryDevtools } from "@tanstack/react-query-devtools";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { createAppRouter } from "./router";
import { productionErrorHandlers } from "./telemetry/report";

const queryClient = new QueryClient();
const router = createAppRouter(queryClient);

// In development React's own handlers also log the component stack.
createRoot(
  document.getElementById("root")!,
  import.meta.env.PROD ? productionErrorHandlers : undefined,
).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
      <ReactQueryDevtools initialIsOpen={false} />
    </QueryClientProvider>
  </StrictMode>,
);
