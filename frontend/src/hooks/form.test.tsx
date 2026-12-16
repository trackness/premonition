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
