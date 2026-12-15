import { useSelector } from "@tanstack/react-form";
import { Field, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { useFieldContext } from "@/hooks/form-context";

export function NumberField({ label }: { label: string }) {
  const field = useFieldContext<number>();
  const { isTouched, isValid, errors } = useSelector(
    field.store,
    (state) => state.meta,
  );
  const isInvalid = isTouched && !isValid;
  const errorId = `${field.name}-error`;
  return (
    <Field data-invalid={isInvalid}>
      <FieldLabel htmlFor={field.name}>{label}</FieldLabel>
      <Input
        id={field.name}
        name={field.name}
        type="number"
        value={Number.isNaN(field.state.value) ? "" : field.state.value}
        aria-invalid={isInvalid}
        aria-describedby={isInvalid ? errorId : undefined}
        onBlur={field.handleBlur}
        onChange={(event) => field.handleChange(event.target.valueAsNumber)}
      />
      {isInvalid && <FieldError id={errorId} errors={errors} />}
    </Field>
  );
}
