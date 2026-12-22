---
paths:
  - "frontend/**/*"
---

# Frontend

- Call the backend only through the generated client, never a hand-written `fetch`.
- Queries are `useQuery(<operation>Options())`.
- Mutations come from `<operation>Mutation()`. On success, one invalidates the `<operation>QueryKey()` of each query whose answer it changes: a mutation has no query key of its own.
- A route that preloads data does it in its loader with `context.queryClient.query({ ...<operation>Options(), staleTime: "static" })` and reads it in its component with `useSuspenseQuery(<operation>Options())`.
- A form is `useAppForm` from `@/hooks/form` with its fields in `form.AppField` and `<form.FormErrors />` and `<form.SubmitButton label="…" />` in `form.AppForm` ([form composition](https://tanstack.com/form/latest/docs/framework/react/guides/form-composition)). They render labels, errors, accessibility attributes and the submit state; a form renders none of these itself.
- For another kind of field, write a component like `frontend/src/components/number-field.tsx` around shadcn's `Field` and add it to `fieldComponents` in `frontend/src/hooks/form.ts`.
- A form split with `withForm` keeps all its validators in the shared `formOptions`, with `onSubmitAsync` calling the operation from `@/client/sdk.gen` with `throwOnError: true`; otherwise the types do not match. Its `onSubmit` invalidates the same query keys as a mutation would.
- FastAPI stays the authority on a form's values.
- A form's client-side validator is the schema itself: `onDynamic` with `validationLogic: revalidateLogic()` ([dynamic validation](https://tanstack.com/form/latest/docs/framework/react/guides/dynamic-validation)) and a generated `z*` schema, with any form-only rules composed locally. As `onSubmit`, a schema error on a field the form does not render, on the whole value or corrected through another field locks the form.
- A form sends its request in `onSubmitAsync`, which puts the server's errors on fields ([validation](https://tanstack.com/form/latest/docs/framework/react/guides/validation)).
- `onSubmitAsync` returns `null` on success and `formErrorsFromProblem(error, formApi)`, from `@/lib/problem-errors`, on failure.
- A form's `onSubmit` holds only what follows success, such as navigation.
- Any route that reads URL search parameters validates them with a Zod schema through the route's `validateSearch`.
- Add shadcn components with `pnpm dlx shadcn@latest add <name>` in `frontend/`, then run `task format`.
- Test placement: `*.test.ts` run in Node, `*.test.tsx` in Chromium, `*.contract.test.tsx` against the real backend, and Playwright tests in `frontend/e2e/`.
- Nothing under `src/routes/` is a test, because every file there becomes a route.
- A module's tests sit beside it, named after it: `src/lib/x.ts` is tested in `src/lib/x.test.ts`. A route's tests, which can't sit under `src/routes/`, sit in `src/`, named after the route.
- The SPA never defines routes at `/docs`, `/docs/oauth2-redirect` or `/redoc`, which FastAPI answers in the image (see [Deployment](../../README.md#deployment)): under `task dev` Vite does not proxy them, so such a route works in development and shows the API documentation in the image.

## Telemetry

- Never log credentials, tokens, cookies or form values. A new sensitive query parameter goes into both `SENSITIVE_QUERY_PARAMETERS` lists, in `backend/app/logging.py` and `frontend/src/telemetry/redact.ts`.
- `productionErrorHandlers` in `frontend/src/telemetry/report.ts` reports the errors that React or router boundaries catch and those React recovers from; error components must not report or log them again.
- Add no frontend metrics SDK, metric exporter or web-vitals instrumentation.
