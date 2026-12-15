import { formOptions, revalidateLogic } from "@tanstack/react-form";
import { http, HttpResponse } from "msw/http";
import { expect, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { createOwner } from "@/client/sdk.gen";
import type { OwnerCreate } from "@/client/types.gen";
import { zOwnerCreate } from "@/client/zod.gen";
import { useAppForm, withForm } from "@/hooks/form";
import { formErrorsFromProblem } from "@/lib/problem-errors";
import { test } from "@/test/extend";
import { renderWithQuery } from "@/test/render";

const defaultValues: OwnerCreate = {
  name: "Ada",
  pets: [
    { kind: "cat", name: "Tom", lives: 1 },
    { kind: "cat", name: "Kit", lives: 2 },
  ],
};
const catsOptions = formOptions({
  defaultValues,
  validationLogic: revalidateLogic(),
  validators: {
    onDynamic: zOwnerCreate,
    onSubmitAsync: async ({ value, formApi }) => {
      try {
        await createOwner({ body: value, throwOnError: true });
        return null;
      } catch (error) {
        return formErrorsFromProblem(error, formApi);
      }
    },
  },
});

const CatFields = withForm({
  ...catsOptions,
  render: ({ form }) => (
    <>
      <form.AppField name="pets[0].lives">
        {(field) => <field.NumberField label="Tom's lives" />}
      </form.AppField>
      <form.AppField name="pets[1].lives">
        {(field) => <field.NumberField label="Kit's lives" />}
      </form.AppField>
    </>
  ),
});

function CatsForm({ onSaved }: { onSaved: () => void }) {
  const form = useAppForm({ ...catsOptions, onSubmit: onSaved });
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        void form.handleSubmit();
      }}
    >
      <CatFields form={form} />
      <form.AppForm>
        <form.FormErrors />
        <form.SubmitButton label="Add cats" />
      </form.AppForm>
    </form>
  );
}

const toms = page.getByLabelText("Tom's lives");
const kits = page.getByLabelText("Kit's lives");
const submit = page.getByRole("button", { name: "Add cats" });
const alerts = () =>
  page
    .getByRole("alert")
    .elements()
    .map((alert) => alert.textContent);

const saved = () =>
  HttpResponse.json({ id: 1, ...defaultValues }, { status: 201 });

test("a form written with the hook shows each error once, at its field or at form level, and submits once corrected", async ({
  network,
}) => {
  const onSaved = vi.fn();
  const error = (pointer: string, detail: string) => ({
    detail,
    pointer,
    location: "body",
  });
  network.use(
    http.post(
      "/api/owners",
      () =>
        HttpResponse.json(
          {
            title: "Unprocessable Content",
            status: 422,
            errors: [
              error("#/pets/1/lives", "Too many lives"),
              error("#/pets/1/lives", "Lives must be odd"),
              error("#/name", "Name is reserved"),
            ],
          },
          {
            status: 422,
            headers: { "Content-Type": "application/problem+json" },
          },
        ),
      { once: true },
    ),
    http.post("/api/owners", saved),
  );
  await renderWithQuery(<CatsForm onSaved={onSaved} />);
  await expect.element(kits).toHaveAttribute("aria-invalid", "false");

  await toms.fill("10");
  await submit.click();
  await expect.element(toms).toHaveAttribute("aria-invalid", "true");
  await expect
    .element(toms)
    .toHaveAccessibleDescription("Too big: expected number to be <=9");
  expect(alerts()).toEqual(["Too big: expected number to be <=9"]);

  await toms.fill("1");
  await expect.poll(alerts).toEqual([]);
  await submit.click();
  await expect.element(kits).toHaveAttribute("aria-invalid", "true");
  await expect.element(toms).toHaveAttribute("aria-invalid", "false");
  await expect.element(kits).toHaveAccessibleDescription(/Too many lives/);
  await expect.element(kits).toHaveAccessibleDescription(/Lives must be odd/);
  expect(alerts()).toEqual([
    "Too many livesLives must be odd",
    "name: Name is reserved",
  ]);

  await kits.fill("3");
  await expect.element(kits).toHaveAttribute("aria-invalid", "false");
  await submit.click();
  await expect.poll(() => onSaved).toHaveBeenCalledOnce();
  expect(alerts()).toEqual([]);
});

test("the submit button keeps focus and sends nothing more while a request runs", async ({
  network,
}) => {
  let release!: () => void;
  const released = new Promise<void>((resolve) => (release = resolve));
  const respond = vi.fn(async () => {
    await released;
    return saved();
  });
  network.use(http.post("/api/owners", respond));
  const onSaved = vi.fn();
  await renderWithQuery(<CatsForm onSaved={onSaved} />);

  await submit.click();
  await expect.element(submit).toHaveAttribute("data-disabled");
  await expect.element(submit).toHaveFocus();
  await userEvent.keyboard("{Enter}");
  await userEvent.type(toms, "{Enter}");
  release();
  await expect.poll(() => onSaved).toHaveBeenCalledOnce();
  expect(respond).toHaveBeenCalledOnce();
  await expect.element(submit).not.toHaveAttribute("data-disabled");
});

test("the schema's errors on fields the form does not render show at form level, each with its field's name", async () => {
  const defaultValues: OwnerCreate = {
    name: "Ada",
    pets: [
      { kind: "cat", name: "Tom", lives: 10 },
      { kind: "cat", name: "Kit", lives: 10 },
    ],
  };
  function SubmitOnly() {
    const form = useAppForm({
      defaultValues,
      validationLogic: revalidateLogic(),
      validators: { onDynamic: zOwnerCreate },
    });
    return (
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void form.handleSubmit();
        }}
      >
        <form.AppForm>
          <form.FormErrors />
          <form.SubmitButton label="Add cats" />
        </form.AppForm>
      </form>
    );
  }
  await renderWithQuery(<SubmitOnly />);
  await submit.click();
  await expect
    .element(page.getByRole("alert"))
    .toHaveTextContent(
      "pets[0].lives: Too big: expected number to be <=9pets[1].lives: Too big: expected number to be <=9",
    );
});
