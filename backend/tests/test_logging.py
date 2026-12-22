import copy
import io
import json
import logging

import httpx2
import pytest
import structlog

from app.logging import configure_logging

LOG_KEYS = {"event", "level", "logger", "timestamp"}


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_application_and_library_records_share_one_shape(logs):
    structlog.get_logger("app.example").info("squad synced", entry_id=3)
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "203.0.113.7:0", "GET", "/healthz", "1.1", 200
    )
    records = {record["logger"]: record for record in logs()}
    assert (records["app.example"]["event"], records["app.example"]["entry_id"]) == (
        "squad synced",
        3,
    )
    assert (
        records["uvicorn.access"]["event"]
        == '203.0.113.7:0 - "GET /healthz HTTP/1.1" 200'
    )
    assert LOG_KEYS <= records["app.example"].keys()
    assert LOG_KEYS <= records["uvicorn.access"].keys()


def test_level_applies_to_every_logger():
    stream = io.StringIO()
    configure_logging("WARNING", stream)
    structlog.get_logger("app.example").info("hidden")
    logging.getLogger("uvicorn.error").info("hidden")
    logging.getLogger("uvicorn.error").warning("shown")
    assert [json.loads(line)["event"] for line in stream.getvalue().splitlines()] == [
        "shown"
    ]


def test_a_terminal_gets_console_output_instead_of_json():
    stream = Terminal()
    configure_logging("INFO", stream)
    structlog.get_logger("app.example").info("squad synced")
    output = stream.getvalue()
    assert "squad synced" in output
    with pytest.raises(ValueError):
        json.loads(output)


def test_stack_info_gives_the_callers_stack(logs):
    structlog.get_logger("app.example").info("here", stack_info=True)
    logging.getLogger("library").info("there", stack_info=True)
    ours, library = logs()
    assert 'info("here", stack_info=True)' in ours["stack"]
    assert 'info("there", stack_info=True)' in library["stack_info"]


def test_a_field_keeps_a_name_that_records_use(logs):
    structlog.get_logger("app.example").info("uploaded", filename="a.txt", size=3)
    (record,) = logs()
    assert (record["filename"], record["size"]) == ("a.txt", 3)


def test_bytes_that_are_not_utf_8_in_the_place_of_a_name_are_logged_as_they_are(logs):
    # Without the byte that does not decode, this is a credential's name.
    name = b"cookie\xff"

    def log(**fields):
        fields["authorization"] = "Bearer SENTINEL"
        structlog.get_logger("app.example").info("header read", **fields)
        logging.getLogger("library").info("header read", extra=fields)

    log(pair=[name, 1])
    assert [
        (record["pair"], record["authorization"])
        for record in logs()
        if record["logger"] in ("app.example", "library")
    ] == [(["b'cookie\\xff'", 1], "REDACTED")] * 2

    # JSON has no keys of bytes, so only a terminal can show such a mapping.
    terminal = Terminal()
    configure_logging("INFO", terminal)
    log(pair=[name, 1], mapping={name: 2})
    output = terminal.getvalue()
    assert output.count("[b'cookie\\xff', 1]") == 2
    assert output.count("{b'cookie\\xff': 2}") == 2
    assert "SENTINEL" not in output


def test_a_terminal_keeps_the_kind_of_a_logged_list_tuple_and_pair():
    stream = Terminal()
    configure_logging("INFO", stream)
    fields = {
        "picks": [1, 2],
        "chips": (3, 4),
        "history": {"weeks": [(5,)]},
        "header": ("cookie", "SENTINEL"),
        "headers": [("set-cookie", "SENTINEL")],
        "scope_header": ["authorization", "SENTINEL"],
    }
    structlog.get_logger("app.example").info("squad synced", **fields)
    logging.getLogger("library").info("squad synced", extra=fields)
    output = stream.getvalue()
    for value in (
        "[1, 2]",
        "(3, 4)",
        "{'weeks': [(5,)]}",
        "('cookie', 'REDACTED')",
        "[('set-cookie', 'REDACTED')]",
        "['authorization', 'REDACTED']",
    ):
        assert output.count(value) == 2
    assert "SENTINEL" not in output


def test_an_exception_logged_outside_its_except_block_keeps_its_traceback(logs):
    def refuse():
        raise ValueError("token refused")

    try:
        refuse()
    except ValueError as error:
        caught = error

    def log_exception():
        logging.getLogger("library").error("sync failed", exc_info=caught)
        structlog.get_logger("app.example").error(
            "sync failed", exc_info=(type(caught), caught, caught.__traceback__)
        )

    log_exception()
    library, ours = [
        record.get("exception", "")
        for record in logs()
        if record["logger"] in ("app.example", "library")
    ]
    for exception in (library, ours):
        assert "in refuse" in exception
        assert exception.endswith("ValueError: token refused")

    terminal = Terminal()
    configure_logging("INFO", terminal)
    log_exception()
    output = terminal.getvalue()
    assert output.count("in refuse") == 2
    assert output.count("ValueError: token refused") == 2


def test_credentials_in_fields_are_redacted_at_any_depth(logs):
    fields = {
        "authorization": "Bearer SENTINEL",
        "COOKIE": "session=SENTINEL",
        "x_api_authorization": "Bearer SENTINEL",
        "headers": httpx2.Headers(
            [
                ("Set-Cookie", "session=SENTINEL"),
                ("Set-Cookie", "csrf=SENTINEL"),
                ("X-API-Authorization", "Bearer SENTINEL"),
                ("Content-Type", "application/json"),
            ]
        ),
        "responses": (
            {
                "body": {
                    "access_token": {"value": "SENTINEL"},
                    "Refresh-Token": "SENTINEL",
                    "id_token": "SENTINEL",
                    "token_type": "Bearer",
                    "access_token_expires_in": 28800,
                    "detail": "no authorization header",
                }
            },
        ),
        "attempts": [{"Authorization": "Bearer SENTINEL"}],
        "by_status": {
            200: 3,
            "cookie": "session=SENTINEL",
            401: {"refresh_token": "SENTINEL"},
        },
    }
    original = copy.deepcopy(fields)
    with structlog.contextvars.bound_contextvars(set_cookie="session=SENTINEL"):
        structlog.get_logger("app.example").bind(Id_Token="SENTINEL").info(
            "token refused", **fields
        )
        logging.getLogger("library").info("token refused", extra=fields)
    redacted = {
        "set_cookie": "REDACTED",
        "authorization": "REDACTED",
        "COOKIE": "REDACTED",
        "x_api_authorization": "REDACTED",
        "headers": {
            "set-cookie": "REDACTED",
            "x-api-authorization": "REDACTED",
            "content-type": "application/json",
        },
        "responses": [
            {
                "body": {
                    "access_token": "REDACTED",
                    "Refresh-Token": "REDACTED",
                    "id_token": "REDACTED",
                    "token_type": "Bearer",
                    "access_token_expires_in": 28800,
                    "detail": "no authorization header",
                }
            }
        ],
        "attempts": [{"Authorization": "REDACTED"}],
        "by_status": {
            "200": 3,
            "cookie": "REDACTED",
            "401": {"refresh_token": "REDACTED"},
        },
    }
    # The instrumented application adds these to records.
    standard_keys = LOG_KEYS | {
        "otelTraceID",
        "otelSpanID",
        "otelServiceName",
        "otelTraceSampled",
    }
    # OpenTelemetry also warns about a key that is not a string.
    ours, library = [
        {name: value for name, value in record.items() if name not in standard_keys}
        for record in logs()
        if record["logger"] in ("app.example", "library")
    ]
    assert ours == {**redacted, "Id_Token": "REDACTED"}
    assert library == redacted
    # What the caller logged, such as the headers of a request, is still in use.
    assert fields == original


def test_credentials_in_name_value_pairs_are_redacted_in_json_and_on_a_terminal(logs):
    headers = httpx2.Headers(
        [
            ("Authorization", "Bearer SENTINEL"),
            ("Set-Cookie", "session=SENTINEL"),
            ("Set-Cookie", "csrf=SENTINEL"),
            ("Content-Type", "application/json"),
        ]
    )
    # The list forms of headers in httpx2, Starlette and ASGI.
    fields = {
        "authorization": "Bearer SENTINEL",
        "multi_items": headers.multi_items(),
        "items": list(
            httpx2.Headers(
                [("X-API-Authorization", "Bearer SENTINEL"), ("Accept", "text/html")]
            ).items()
        ),
        "raw": headers.raw,
        "scope": {
            "type": "http",
            "headers": [[b"cookie", b"session=SENTINEL"], [b"host", b"app.test"]],
        },
        # Names that are not paired with a value.
        "field_names": ["cookie", "authorization", "id_token"],
    }

    def log_fields():
        structlog.get_logger("app.example").info("token refused", **fields)
        logging.getLogger("library").info("token refused", extra=fields)

    log_fields()
    expected = {
        "authorization": "REDACTED",
        "multi_items": [
            ["authorization", "REDACTED"],
            ["set-cookie", "REDACTED"],
            ["set-cookie", "REDACTED"],
            ["content-type", "application/json"],
        ],
        "items": [["x-api-authorization", "REDACTED"], ["accept", "text/html"]],
        "raw": [
            ["b'Authorization'", "REDACTED"],
            ["b'Set-Cookie'", "REDACTED"],
            ["b'Set-Cookie'", "REDACTED"],
            ["b'Content-Type'", "b'application/json'"],
        ],
        "scope": {
            "type": "http",
            "headers": [["b'cookie'", "REDACTED"], ["b'host'", "b'app.test'"]],
        },
        "field_names": ["cookie", "authorization", "id_token"],
    }
    ours, library = [
        {name: record[name] for name in fields}
        for record in logs()
        if record["logger"] in ("app.example", "library")
    ]
    assert ours == expected
    assert library == expected

    terminal = Terminal()
    configure_logging("INFO", terminal)
    log_fields()
    output = terminal.getvalue()
    assert "SENTINEL" not in output
    # Nine credentials in each of the two records.
    assert output.count("REDACTED") == 18
    assert "application/json" in output
