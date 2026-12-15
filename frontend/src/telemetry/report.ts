import { isNotFound } from "@tanstack/react-router";
import type { RootOptions } from "react-dom/client";

// ErrorsInstrumentation records what reaches reportError, where React already sends uncaught errors.
export const productionErrorHandlers: RootOptions = {
  onCaughtError(error) {
    if (!isNotFound(error)) reportError(error);
  },
  // React wraps some recoverable errors; the original is in `cause`.
  onRecoverableError(error) {
    reportError(error instanceof Error && error.cause ? error.cause : error);
  },
};
