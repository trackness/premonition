import type { AnyFormApi, StandardSchemaV1Issue } from "@tanstack/react-form";
import { FieldError } from "@/components/ui/field";
import { useFormContext } from "@/hooks/form-context";

type ErrorMap = {
  onDynamic?: Record<string, StandardSchemaV1Issue[]>;
  onSubmit?: string;
};

// The errors no rendered field shows: the schema's, then the server's.
export function FormErrors() {
  const form = useFormContext();
  const { fieldInfo }: AnyFormApi = form;
  return (
    <form.Subscribe selector={(state) => state.errorMap as ErrorMap}>
      {({ onDynamic, onSubmit }) => (
        <>
          <FieldError
            errors={Object.entries(onDynamic ?? {})
              .filter(([name]) => !fieldInfo[name]?.instance)
              .flatMap(([name, issues]) =>
                issues.map(({ message }) => ({
                  message: name ? `${name}: ${message}` : message,
                })),
              )}
          />
          <FieldError>{onSubmit}</FieldError>
        </>
      )}
    </form.Subscribe>
  );
}
