import logging
from collections.abc import Mapping, Sequence
from http.client import responses
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from fastapi.utils import is_body_allowed_for_status_code
from pydantic import BaseModel, TypeAdapter
from pydantic.json_schema import models_json_schema
from starlette.exceptions import HTTPException

# FastAPI, Starlette and pydantic have no RFC 9457 support.
PROBLEM_MEDIA_TYPE = "application/problem+json"
_DEFS = "#/$defs/"


class Problem(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None


class FieldError(BaseModel):
    detail: str
    pointer: str
    location: Literal["body", "query", "path", "header", "cookie"]


class ValidationProblem(Problem):
    errors: list[FieldError]


def _title(status: int) -> str:
    return responses.get(status, "Client Error" if status < 500 else "Server Error")


def problem(
    status: int, detail: str | None = None, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    body = Problem(title=_title(status), status=status, detail=detail)
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        headers=headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )


def error_responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {
        status: {
            "description": _title(status),
            "content": {
                PROBLEM_MEDIA_TYPE: {
                    "schema": {
                        "$ref": "#/components/schemas/"
                        + ("ValidationProblem" if status == 422 else "Problem")
                    }
                }
            },
        }
        for status in statuses
    }


def _json_pointer(root: dict[str, Any], path: Sequence[int | str]) -> str:
    # Walk the schema alongside `loc` so discriminator tags never reach the pointer.
    def resolve(node: dict[str, Any]) -> dict[str, Any]:
        ref = node.get("$ref", "")
        return root["$defs"][ref.removeprefix(_DEFS)] if ref.startswith(_DEFS) else node

    node, tokens = resolve(root), []
    for element in path:
        match node.get("anyOf"):
            case [schema, {"type": "null"}] | [{"type": "null"}, schema]:
                node = resolve(schema)
        mapping = node.get("discriminator", {}).get("mapping", {})
        if element in mapping:
            node = resolve({"$ref": mapping[element]})
            continue
        tokens.append(str(element).replace("~", "~0").replace("/", "~1"))
        if isinstance(element, int):
            child = node.get("items")
        elif element in node.get("properties", {}):
            child = node["properties"][element]
        else:
            child = node.get("additionalProperties")  # a dict's value schema
        node = resolve(child if isinstance(child, dict) else {})
    return "#" + "".join(f"/{token}" for token in tokens)


def _field_error(error: Mapping[str, Any], body_schema: dict[str, Any]) -> FieldError:
    location, *path = error["loc"]
    if error["type"] == "json_invalid":
        pointer = "#"
    else:
        pointer = _json_pointer(body_schema if location == "body" else {}, path)
    return FieldError(detail=error["msg"], pointer=pointer, location=location)


async def _validation_problem(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = exc.errors()
    body_schema: dict[str, Any] = {}
    # Only an APIRoute has a body field; a frontend route is not in the scope at all.
    route = request.scope.get("route")
    # shortcut: body parameters contributed by include-time dependencies, and a route body combined with them, are walked without their effective schema, so their discriminator tags are not stripped; upgrade when FastAPI exposes the effective body field publicly.
    body_field = route.body_field if isinstance(route, APIRoute) else None
    if body_field and any(error["loc"][0] == "body" for error in errors):
        # The full FieldInfo keeps a discriminator declared on the parameter itself.
        info = body_field.field_info
        body_schema = TypeAdapter(Annotated[info.annotation, info]).json_schema()
    body = ValidationProblem(
        title=_title(422),
        status=422,
        detail="Request validation failed.",
        errors=[_field_error(error, body_schema) for error in errors],
    )
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=422,
        media_type=PROBLEM_MEDIA_TYPE,
    )


async def _http_problem(request: Request, exc: HTTPException) -> Response:
    if not is_body_allowed_for_status_code(exc.status_code):
        return Response(status_code=exc.status_code, headers=exc.headers)
    # Starlette's detail for an unregistered code is "", which says nothing.
    detail = (
        exc.detail
        if isinstance(exc.detail, str) and exc.detail and exc.status_code < 500
        else None
    )
    return problem(exc.status_code, detail, exc.headers)


async def _unexpected_problem(request: Request, exc: Exception) -> JSONResponse:
    # Exceptions cannot be weakly referenced, so the mark is an attribute.
    exc.problem_logged = True  # ty: ignore[missing-attribute]
    # Not structlog: skip_logged_exception sees only `logging`'s records, and FastAPI exports the exception itself.
    logging.getLogger(__name__).error("unhandled exception", exc_info=exc)
    return problem(500)


def skip_logged_exception(record: logging.LogRecord) -> bool:
    # Starlette re-raises after the 500 handler, and Uvicorn would log the traceback again.
    return not (
        record.exc_info and getattr(record.exc_info[1], "problem_logged", False)
    )


def add_problem_details(app: FastAPI) -> None:
    app.exception_handler(RequestValidationError)(_validation_problem)
    app.exception_handler(HTTPException)(_http_problem)
    app.exception_handler(Exception)(_unexpected_problem)
    logging.getLogger("uvicorn.error").addFilter(skip_logged_exception)
    build_openapi = app.openapi
    problems = models_json_schema(
        [(Problem, "serialization"), (ValidationProblem, "serialization")],
        ref_template="#/components/schemas/{model}",
    )[1]["$defs"]

    def openapi() -> dict[str, Any]:
        # FastAPI caches the schema and rebuilds it when routes change; the merge is idempotent.
        schema = build_openapi()
        schema.setdefault("components", {}).setdefault("schemas", {}).update(problems)
        return schema

    app.openapi = openapi
