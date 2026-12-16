import { formOptions, revalidateLogic } from "@tanstack/react-form";
import { z } from "zod";
import { useAppForm, withForm } from "@/hooks/form";
import { formErrorsFromProblem } from "@/lib/problem-errors";

const transferSchema = z.object({
  transfers: z.array(z.object({ selling_price: z.number().int().positive() })),
});

export const transferFormOptions = (submit: () => Promise<unknown>) =>
  formOptions({
    defaultValues: { transfers: [{ selling_price: 55 }] },
    validationLogic: revalidateLogic(),
    validators: {
      onDynamic: transferSchema,
      onSubmitAsync: async ({ formApi }) => {
        try {
          await submit();
          return null;
        } catch (error) {
          return formErrorsFromProblem(error, formApi);
        }
      },
    },
  });

export const TransferFields = withForm({
  ...transferFormOptions(() => Promise.resolve()),
  render: ({ form }) => (
    <form.AppField name="transfers[0].selling_price">
      {(field) => <field.NumberField label="Selling price" />}
    </form.AppField>
  ),
});

export function TransferForm({ submit }: { submit: () => Promise<unknown> }) {
  const form = useAppForm(transferFormOptions(submit));
  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        void form.handleSubmit();
      }}
    >
      <TransferFields form={form} />
      <form.AppForm>
        <form.FormErrors />
        <form.SubmitButton label="Save" />
      </form.AppForm>
    </form>
  );
}
