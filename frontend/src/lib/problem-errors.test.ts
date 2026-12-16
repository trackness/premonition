import type { AnyFormApi } from "@tanstack/react-form";
import { describe, expect, test } from "vitest";
import { formErrorsFromProblem, GENERIC_ERROR } from "./problem-errors";

const validation = (errors: unknown[]) => ({
  type: "about:blank",
  title: "Unprocessable Content",
  status: 422,
  detail: "Request validation failed.",
  errors,
});

const rendered = (...names: string[]) =>
  ({
    fieldInfo: Object.fromEntries(
      names.map((name) => [name, { instance: {} }]),
    ),
  }) as unknown as AnyFormApi;

describe("formErrorsFromProblem", () => {
  test("every error on one field is kept", () => {
    const problem = validation([
      { detail: "Too long", pointer: "#/name", location: "body" },
      { detail: "Not a name", pointer: "#/name", location: "body" },
    ]);
    expect(formErrorsFromProblem(problem, rendered("name"))).toEqual({
      fields: { name: [{ message: "Too long" }, { message: "Not a name" }] },
    });
  });

  test("errors that name no form field become the form error", () => {
    const problem = validation([
      { detail: "JSON decode error", pointer: "#", location: "body" },
      { detail: "Field required", pointer: "#/a~1b~0c", location: "body" },
      { detail: "Field required", pointer: "#/name", location: "query" },
      { detail: "Field required", pointer: "#/item_id", location: "path" },
      { detail: "Field required", pointer: "#/x-token", location: "header" },
      { detail: "Field required", pointer: "#/session", location: "cookie" },
    ]);
    expect(
      formErrorsFromProblem(problem, rendered("transfers[0].selling_price")),
    ).toEqual({
      form: "JSON decode error; a/b~c: Field required; name: Field required; item_id: Field required; x-token: Field required; session: Field required",
      fields: {},
    });
  });

  test("a query error never lands on a field of the same name", () => {
    const problem = validation([
      { detail: "Field required", pointer: "#/name", location: "query" },
    ]);
    expect(formErrorsFromProblem(problem, rendered("name"))).toEqual({
      form: "name: Field required",
      fields: {},
    });
  });

  test("a body error on a field the form does not render becomes the form error", () => {
    const problem = validation([
      {
        detail: "Unable to extract tag",
        pointer: "#/transfers/0",
        location: "body",
      },
      {
        detail: "Selling price must be positive",
        pointer: "#/transfers/0/selling_price",
        location: "body",
      },
    ]);
    expect(
      formErrorsFromProblem(problem, rendered("transfers[0].selling_price")),
    ).toEqual({
      form: "transfers[0]: Unable to extract tag",
      fields: {
        "transfers[0].selling_price": [
          { message: "Selling price must be positive" },
        ],
      },
    });
  });

  test("another problem shows its detail", () => {
    const problem = {
      type: "about:blank",
      title: "Conflict",
      status: 409,
      detail: "An item with this name already exists.",
    };
    expect(
      formErrorsFromProblem(problem, rendered("transfers[0].selling_price")),
    ).toEqual({
      form: "An item with this name already exists.",
      fields: {},
    });
  });

  test.each([
    [new TypeError("Failed to fetch")],
    [{ type: "about:blank", title: "Internal Server Error", status: 500 }],
    ["<html>Bad Gateway</html>"],
  ])("anything else is a generic form error", (error) => {
    expect(
      formErrorsFromProblem(error, rendered("transfers[0].selling_price")),
    ).toEqual({
      form: GENERIC_ERROR,
      fields: {},
    });
  });
});
