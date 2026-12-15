import { createFormHook } from "@tanstack/react-form";
import { FormErrors } from "@/components/form-errors";
import { NumberField } from "@/components/number-field";
import { SubmitButton } from "@/components/submit-button";
import { fieldContext, formContext } from "@/hooks/form-context";

export const { useAppForm, withForm } = createFormHook({
  fieldContext,
  formContext,
  fieldComponents: { NumberField },
  formComponents: { FormErrors, SubmitButton },
});
