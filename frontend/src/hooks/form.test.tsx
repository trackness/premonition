import { expect } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-react";
import { test } from "@/test/extend";
import { TransferForm } from "@/test/transfer-form";

function problem(
  errors?: { location: string; pointer: string; detail: string }[],
) {
  return {
    type: "about:blank",
    title: "Unprocessable Content",
    status: 422,
    detail: "Request validation failed.",
    errors,
  };
}

// The generated client with throwOnError rejects with the problem body, not an Error.
function rejectWith(body: unknown): Promise<never> {
  // eslint-disable-next-line @typescript-eslint/prefer-promise-reject-errors -- the body is what the client throws
  return Promise.reject(body);
}

test("a server error shows at its field", async () => {
  await render(
    <TransferForm
      submit={() =>
        rejectWith(
          problem([
            {
              location: "body",
              pointer: "#/transfers/0/selling_price",
              detail: "Selling price is above the purchase price",
            },
          ]),
        )
      }
    />,
  );
  await page.getByRole("button", { name: "Save" }).click();
  await expect
    .element(page.getByLabelText("Selling price"))
    .toHaveAccessibleDescription("Selling price is above the purchase price");
});

test("a form-level server error shows in the form errors", async () => {
  await render(
    <TransferForm
      submit={() =>
        rejectWith({
          type: "about:blank",
          title: "Conflict",
          status: 409,
          detail: "The deadline has passed.",
        })
      }
    />,
  );
  await page.getByRole("button", { name: "Save" }).click();
  await expect
    .element(page.getByRole("alert"))
    .toHaveTextContent("The deadline has passed.");
});

test("the submit button is disabled while the request is pending", async () => {
  let resolve!: (value: null) => void;
  const promise = new Promise<null>((done) => {
    resolve = done;
  });
  await render(<TransferForm submit={() => promise} />);
  const save = page.getByRole("button", { name: "Save" });
  await save.click();
  await expect.element(save).toHaveAttribute("aria-disabled", "true");
  resolve(null);
  await expect.element(save).toHaveAttribute("aria-disabled", "false");
});

test("a client error shows at its labelled field", async () => {
  await render(<TransferForm submit={() => Promise.resolve(null)} />);
  await page.getByLabelText("Selling price").fill("0");
  await page.getByRole("button", { name: "Save" }).click();
  const field = page.getByLabelText("Selling price");
  const error = page.getByRole("alert");
  await expect.element(field).toHaveAttribute("aria-invalid", "true");
  await expect.element(error).not.toBeEmptyDOMElement();
  await expect
    .element(field)
    .toHaveAccessibleDescription(error.element().textContent);
});
