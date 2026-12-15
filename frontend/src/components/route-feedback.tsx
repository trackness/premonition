import { useQueryErrorResetBoundary } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { useEffect } from "react";

export function RoutePending() {
  return <p role="status">Loading…</p>;
}

export function RouteError() {
  const router = useRouter();
  const { reset } = useQueryErrorResetBoundary();
  useEffect(() => {
    reset();
  }, [reset]);
  return (
    <div>
      <p role="status">Something went wrong.</p>
      <button type="button" onClick={() => void router.invalidate()}>
        Try again
      </button>
    </div>
  );
}

export function RouteNotFound() {
  return (
    <>
      <h1>Page not found</h1>
      <Link to="/">Go to the home page</Link>
    </>
  );
}
