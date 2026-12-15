import type { AnyFormApi } from "@tanstack/react-form";
import { zProblem, zValidationProblem } from "@/client/zod.gen";

export const GENERIC_ERROR = "The request could not be completed. Try again.";

// "#/pets/0/lives" is TanStack Form's field "pets[0].lives".
function pointerToFieldName(pointer: string): string {
  return pointer
    .slice(2)
    .replace(/\/(\d+)(?=\/|$)/g, "[$1]")
    .replaceAll("/", ".")
    .replaceAll("~1", "/")
    .replaceAll("~0", "~");
}

export function formErrorsFromProblem(
  error: unknown,
  formApi: Pick<AnyFormApi, "fieldInfo">,
) {
  const fields: Record<string, { message: string }[]> = {};
  const validation = zValidationProblem.safeParse(error);
  if (!validation.success) {
    const problem = zProblem.safeParse(error);
    return {
      form: (problem.success && problem.data.detail) || GENERIC_ERROR,
      fields,
    };
  }
  const other: string[] = [];
  for (const { detail, pointer, location } of validation.data.errors) {
    const name = pointerToFieldName(pointer);
    // Nothing shows or clears an error under an unrendered name in `fields`, so it would block every later submit.
    if (location === "body" && formApi.fieldInfo[name]?.instance)
      (fields[name] ??= []).push({ message: detail });
    else other.push(name ? `${name}: ${detail}` : detail);
  }
  return { form: other.join("; ") || undefined, fields };
}
