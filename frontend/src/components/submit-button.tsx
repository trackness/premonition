import { Button } from "@/components/ui/button";
import { useFormContext } from "@/hooks/form-context";

export function SubmitButton({ label }: { label: string }) {
  const form = useFormContext();
  return (
    <form.Subscribe selector={(state) => state.isSubmitting}>
      {(isSubmitting) => (
        <Button
          type="submit"
          disabled={isSubmitting}
          focusableWhenDisabled
          className="data-disabled:opacity-50"
        >
          {label}
        </Button>
      )}
    </form.Subscribe>
  );
}
