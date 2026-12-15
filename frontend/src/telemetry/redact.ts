// The same names as the backend's app.logging.
export const SENSITIVE_QUERY_PARAMETERS: ReadonlySet<string> = new Set([
  "code",
  "state",
  "session_state",
  "id_token",
  "access_token",
  "refresh_token",
  "client_secret",
  // The keys of signed URLs that OpenTelemetry's HTTP conventions list.
  "AWSAccessKeyId",
  "Signature",
  "X-Amz-Credential",
  "X-Amz-Security-Token",
  "X-Amz-Signature",
  "X-Goog-Signature",
  "sig",
]);

export function redactUrl(url: string): string {
  const redacted = new URL(url);
  for (const name of SENSITIVE_QUERY_PARAMETERS) {
    if (redacted.searchParams.has(name))
      redacted.searchParams.set(name, "REDACTED");
  }
  return redacted.href;
}
