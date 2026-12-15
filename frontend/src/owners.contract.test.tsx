import { expect, test } from "vitest";
import { page } from "vitest/browser";
import { PetsForm } from "@/test/pets-form";
import { renderWithQuery, testQueryClient } from "@/test/render";

const unique = (prefix: string) => `${prefix} ${crypto.randomUUID()}`;

test("the generated zOwnerCreate rejects lives 10 before the request", async () => {
  const name = unique("Zed");
  const queryClient = testQueryClient();
  await renderWithQuery(<PetsForm clientValidation name={name} />, queryClient);
  await page.getByLabelText("Lives").fill("10");
  await page.getByRole("button", { name: "Save" }).click();
  await expect.element(page.getByRole("alert")).toBeVisible();
  await expect
    .element(page.getByRole("alert"))
    .not.toHaveTextContent("Input should be less than or equal to 9");
  expect(queryClient.getMutationCache().getAll()).toHaveLength(0);
});

test("FastAPI’s message lands on pets[0].lives", async () => {
  await renderWithQuery(
    <PetsForm clientValidation={false} name={unique("Kai")} />,
  );
  await page.getByLabelText("Lives").fill("10");
  await page.getByRole("button", { name: "Save" }).click();
  await expect
    .element(page.getByRole("alert"))
    .toHaveTextContent("Input should be less than or equal to 9");
  await expect
    .element(page.getByLabelText("Lives"))
    .toHaveAttribute("aria-invalid", "true");
  await expect
    .element(page.getByLabelText("Lives"))
    .toHaveAccessibleDescription("Input should be less than or equal to 9");
});

test("the backend's 409 detail shows as the form error", async () => {
  const queryClient = testQueryClient();
  await renderWithQuery(
    <PetsForm clientValidation name={unique("Mo")} />,
    queryClient,
  );
  await page.getByRole("button", { name: "Save" }).click();
  await expect
    .poll(() => queryClient.getMutationCache().getAll()[0]?.state.status)
    .toBe("success");
  await page.getByRole("button", { name: "Save" }).click();
  await expect
    .element(page.getByRole("alert"))
    .toHaveTextContent("An owner with this name already exists.");
});
