// A test-only fixture for the nested validation contract tests.
import { revalidateLogic } from "@tanstack/react-form";
import { useMutation } from "@tanstack/react-query";
import type { OwnerCreate } from "@/client/types.gen";
import { createOwnerMutation } from "@/client/@tanstack/react-query.gen";
import { zOwnerCreate } from "@/client/zod.gen";
import { useAppForm } from "@/hooks/form";
import { formErrorsFromProblem } from "@/lib/problem-errors";

export function PetsForm({
  clientValidation,
  name,
}: {
  clientValidation: boolean;
  name: string;
}) {
  const createOwner = useMutation(createOwnerMutation());
  const defaultValues: OwnerCreate = {
    name,
    pets: [{ kind: "cat", name: "Tom", lives: 1 }],
  };
  const form = useAppForm({
    defaultValues,
    validationLogic: revalidateLogic(),
    validators: {
      onDynamic: clientValidation ? zOwnerCreate : undefined,
      onSubmitAsync: async ({ value, formApi }) => {
        try {
          await createOwner.mutateAsync({ body: value });
          return null;
        } catch (error) {
          return formErrorsFromProblem(error, formApi);
        }
      },
    },
  });

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        void form.handleSubmit();
      }}
    >
      <form.AppField name="pets[0].lives">
        {(field) => <field.NumberField label="Lives" />}
      </form.AppField>
      <form.AppForm>
        <form.FormErrors />
        <form.SubmitButton label="Save" />
      </form.AppForm>
    </form>
  );
}
