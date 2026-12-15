import { ErrorsInstrumentation } from "@opentelemetry/browser-instrumentation/experimental/errors";
import { FetchInstrumentation } from "@opentelemetry/browser-instrumentation/experimental/fetch";
import { startBrowserSdk } from "@opentelemetry/browser-sdk";
import { redactUrl } from "./redact";

type TelemetryConfig = {
  logsEndpoint: string | null;
  tracesEndpoint: string | null;
  serviceName: string;
};

declare global {
  interface Window {
    __RUNTIME_CONFIG__?: { telemetry?: TelemetryConfig };
  }
}

export function startTelemetry(config: TelemetryConfig | undefined) {
  if (!config?.logsEndpoint && !config?.tracesEndpoint) return undefined;
  const { logsEndpoint, tracesEndpoint, serviceName } = config;
  return startBrowserSdk({
    serviceName,
    logs: logsEndpoint ? { exportConfig: { url: logsEndpoint } } : undefined,
    traces: tracesEndpoint
      ? { exportConfig: { url: tracesEndpoint } }
      : undefined,
    instrumentations: [
      new ErrorsInstrumentation(),
      new FetchInstrumentation({ sanitizeUrl: redactUrl }),
    ],
  });
}

startTelemetry(window.__RUNTIME_CONFIG__?.telemetry);
