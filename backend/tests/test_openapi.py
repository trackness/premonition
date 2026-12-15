from fastapi import APIRouter

from app.problems import error_responses

items = APIRouter(tags=["items"])


@items.get("/items/{item_id}", responses=error_responses(422))
def read_item(item_id: int) -> None: ...


def operations(schema):
    return [
        (path, method, operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
    ]


def test_every_documented_error_is_problem_details(app):
    app.include_router(items)
    schema = app.openapi()
    for _, _, operation in operations(schema):
        responses = operation["responses"]
        assert "500" in responses
        if "parameters" in operation or "requestBody" in operation:
            assert "422" in responses
        for status, response in responses.items():
            if int(status) >= 400:
                name = "ValidationProblem" if status == "422" else "Problem"
                assert response["content"] == {
                    "application/problem+json": {
                        "schema": {"$ref": f"#/components/schemas/{name}"}
                    }
                }
    components = schema["components"]["schemas"]
    assert {"Problem", "ValidationProblem", "FieldError"} <= components.keys()
    assert "HTTPValidationError" not in components


def test_operation_ids_are_unique_function_names_and_every_operation_is_tagged(app):
    ids = [operation["operationId"] for _, _, operation in operations(app.openapi())]
    assert len(ids) == len(set(ids))
    assert "healthz" in ids
    assert all(operation.get("tags") for _, _, operation in operations(app.openapi()))


def test_owners_operations_are_named_after_their_functions(app):
    by_id = {
        operation["operationId"]: operation
        for _, _, operation in operations(app.openapi())
    }
    assert {"create_owner", "list_owners"} <= by_id.keys()
    assert {"201", "409", "422", "500"} == by_id["create_owner"]["responses"].keys()


def test_schema_follows_routes_added_after_the_first_call(app):
    app.openapi()
    router = APIRouter(tags=["late"])

    @router.get("/late")
    def late() -> None: ...

    app.include_router(router)
    schema = app.openapi()
    assert "/late" in schema["paths"]
    assert {"Problem", "ValidationProblem", "FieldError"} <= schema["components"][
        "schemas"
    ].keys()


def test_the_schema_is_served_under_the_api_prefix_only(client):
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    assert {"/healthz", "/api/owners"} <= response.json()["paths"].keys()
    assert client.get("/openapi.json").status_code == 404
