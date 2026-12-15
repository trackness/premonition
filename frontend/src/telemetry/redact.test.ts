import { expect, test } from "vitest";
import { redactUrl } from "./redact";

const origin = "https://app.test";

test.each([
  [
    "/auth/callback?code=abc&state=xyz&next=%2Fowners",
    "/auth/callback?code=REDACTED&state=REDACTED&next=%2Fowners",
  ],
  [
    "/t?session_state=s&id_token=i&access_token=a&refresh_token=r&client_secret=c",
    "/t?session_state=REDACTED&id_token=REDACTED&access_token=REDACTED&refresh_token=REDACTED&client_secret=REDACTED",
  ],
  [
    "/s3?X-Amz-Credential=a&X-Amz-Security-Token=b&X-Amz-Signature=c",
    "/s3?X-Amz-Credential=REDACTED&X-Amz-Security-Token=REDACTED&X-Amz-Signature=REDACTED",
  ],
  [
    "/signed?AWSAccessKeyId=a&Signature=b&X-Goog-Signature=c&sig=d",
    "/signed?AWSAccessKeyId=REDACTED&Signature=REDACTED&X-Goog-Signature=REDACTED&sig=REDACTED",
  ],
  ["/x?co%64e=abc&code=def", "/x?code=REDACTED"],
  ["/x?codes=1&mode=dark&%E0%A4%A=1", "/x?codes=1&mode=dark&%E0%A4%A=1"],
])("%s becomes %s", (url, redacted) => {
  expect(redactUrl(origin + url)).toBe(origin + redacted);
});
