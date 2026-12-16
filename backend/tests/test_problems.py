import logging
from http import HTTPStatus
from typing import Annotated, Literal

import pytest
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

router = APIRouter(prefix="/test")
raised: list[Exception] = []


class Starts(BaseModel):
    kind: Literal["starts"]
    player_id: int
    minutes: Annotated[int, Field(ge=60, le=90)]


class Cameo(BaseModel):
    kind: Literal["cameo"]
    player_id: int
    minutes: Annotated[int, Field(ge=1, le=59)]


class LeakReport(BaseModel):
    overrides: list[Annotated[Starts | Cameo, Field(discriminator="kind")]] | None = (
        None
    )
    labels: dict[str, int] = Field(default_factory=dict)


class LeakMap(BaseModel):
    overrides: dict[str, Annotated[Starts | Cameo, Field(discriminator="kind")]]


@router.post("/leak-reports")
def accept_leak_report(report: LeakReport) -> None: ...


@router.post("/leak-maps")
def accept_leak_map(leak_map: LeakMap) -> None: ...


@router.post("/overrides/by-field")
def accept_override_by_field(
    override: Annotated[Starts | Cameo, Field(discriminator="kind")],
) -> None: ...


@router.post("/overrides/by-body")
def accept_override_by_body(
    override: Annotated[Starts | Cameo, Body(discriminator="kind")],
) -> None: ...


@router.get("/items/{item_id}")
def read_item(
    item_id: int, tags: Annotated[list[int] | None, Query()] = None
) -> None: ...


@router.get("/boom")
def boom() -> None:
    error = RuntimeError("secret detail")
    raised.append(error)
    raise error


@router.get("/unauthorized")
def unauthorized() -> None:
    raise HTTPException(401, "Sign in first.", headers={"WWW-Authenticate": "Bearer"})


@router.get("/not-modified")
def not_modified() -> None:
    raise HTTPException(304)


@router.get("/client-closed")
def client_closed() -> None:
    raise HTTPException(499, "Client closed request.")


@router.get("/unnamed")
def unnamed() -> None:
    raise HTTPException(499)


def require_token(token: Annotated[str, Body()]) -> None: ...


guarded = APIRouter(prefix="/guarded")


@guarded.post("/action")
def guarded_action() -> None: ...


@pytest.fixture
def problems(app):
    app.include_router(router)
    app.include_router(guarded, dependencies=[Depends(require_token)])
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def problem_body(response, status):
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert (body["type"], body["title"], body["status"]) == (
        "about:blank",
        HTTPStatus(status).phrase,
        status,
    )
    return body


def test_optional_discriminated_list_points_at_the_field(problems):
    body = problem_body(
        problems.post(
            "/test/leak-reports",
            json={"overrides": [{"kind": "starts", "player_id": 1, "minutes": 95}]},
        ),
        422,
    )
    assert body["detail"] == "Request validation failed."
    assert body["errors"] == [
        {
            "detail": "Input should be less than or equal to 90",
            "pointer": "#/overrides/0/minutes",
            "location": "body",
        }
    ]


@pytest.mark.parametrize(
    "path", ["/test/overrides/by-field", "/test/overrides/by-body"]
)
def test_discriminated_body_parameter_points_at_the_field(problems, path):
    body = problem_body(
        problems.post(path, json={"kind": "starts", "player_id": 1, "minutes": 95}),
        422,
    )
    assert [error["pointer"] for error in body["errors"]] == ["#/minutes"]


def test_discriminated_dict_value_points_at_the_field(problems):
    overrides = {"a/b": {"kind": "starts", "player_id": 1, "minutes": 95}}
    body = problem_body(
        problems.post("/test/leak-maps", json={"overrides": overrides}), 422
    )
    assert [error["pointer"] for error in body["errors"]] == [
        "#/overrides/a~1b/minutes"
    ]


def test_body_declared_by_an_include_dependency_is_still_a_422(problems):
    body = problem_body(problems.post("/guarded/action", json=5), 422)
    assert [(e["location"], e["pointer"]) for e in body["errors"]] == [("body", "#")]


def test_pointer_escapes_json_pointer_characters(problems):
    body = problem_body(
        problems.post("/test/leak-reports", json={"labels": {"a/b~c": "x"}}), 422
    )
    assert [error["pointer"] for error in body["errors"]] == ["#/labels/a~1b~0c"]


def test_malformed_json_points_at_the_whole_body(problems):
    response = problems.post(
        "/test/leak-reports",
        content=b'{"overrides": ',
        headers={"content-type": "application/json"},
    )
    assert [
        (e["location"], e["pointer"]) for e in problem_body(response, 422)["errors"]
    ] == [("body", "#")]


def test_path_and_query_errors_carry_their_location(problems):
    body = problem_body(
        problems.get("/test/items/x", params=[("tags", "1"), ("tags", "y")]), 422
    )
    assert {(e["location"], e["pointer"]) for e in body["errors"]} == {
        ("path", "#/item_id"),
        ("query", "#/tags/1"),
    }


def test_invalid_input_to_a_frontend_dependency_is_still_a_422(app, tmp_path):
    def read_version(version: int) -> None: ...

    (tmp_path / "index.html").touch()
    frontend = APIRouter(dependencies=[Depends(read_version)])
    frontend.frontend("/", directory=tmp_path)
    app.include_router(frontend)
    with TestClient(app, raise_server_exceptions=False) as client:
        body = problem_body(client.get("/", params={"version": "x"}), 422)
    assert [(e["location"], e["pointer"]) for e in body["errors"]] == [
        ("query", "#/version")
    ]


def test_unknown_path_is_a_404_problem(problems):
    assert problem_body(problems.get("/no/such/path"), 404)["detail"] == "Not Found"


def test_http_exception_keeps_its_detail_and_headers(problems):
    response = problems.get("/test/unauthorized")
    assert problem_body(response, 401)["detail"] == "Sign in first."
    assert response.headers["www-authenticate"] == "Bearer"


def test_status_without_a_body_gets_no_problem_body(problems):
    response = problems.get("/test/not-modified")
    assert response.status_code == 304
    assert response.content == b""
    assert "content-type" not in response.headers


def test_unregistered_status_keeps_its_code_and_takes_its_class_as_title(
    problems, logs
):
    response = problems.get("/test/client-closed")
    assert response.status_code == 499
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": "Client Error",
        "status": 499,
        "detail": "Client closed request.",
    }
    assert not [record for record in logs() if "exception" in record]


def test_empty_detail_is_omitted(problems):
    assert problems.get("/test/unnamed").json() == {
        "type": "about:blank",
        "title": "Client Error",
        "status": 499,
    }


def test_unexpected_exception_is_a_safe_500_with_its_traceback_logged_once(
    problems, logs
):
    body = problem_body(problems.get("/test/boom"), 500)
    assert body == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
    }
    traced = [record for record in logs() if "exception" in record]
    assert len(traced) == 1
    assert "RuntimeError: secret detail" in traced[0]["exception"]


def test_uvicorn_does_not_log_a_handled_exception_again(problems):
    problems.get("/test/boom")
    uvicorn_error = logging.getLogger("uvicorn.error")

    def reraised(error):
        return uvicorn_error.makeRecord(
            "uvicorn.error",
            logging.ERROR,
            __file__,
            0,
            "Exception in ASGI application\n",
            (),
            (type(error), error, error.__traceback__),
        )

    assert not uvicorn_error.filter(reraised(raised[-1]))
    assert uvicorn_error.filter(reraised(RuntimeError("never handled")))
