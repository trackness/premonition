import contextlib
import json
import socket
from urllib.parse import urlsplit

import httpx2
import pytest

from app.project import PROJECT_SLUG


@pytest.fixture
def telemetry_app(start_server):
    return lambda **env: start_server(
        app="tests.telemetry_app:create_app_with_routes", **env
    )


def test_one_endpoint_receives_every_signal(telemetry_app, otlp_receiver):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    callers_trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    httpx2.get(
        f"{server.url}/api/test/queries",
        headers={"traceparent": f"00-{callers_trace}-00f067aa0ba902b7-01"},
    )
    for path in ("log", "plain", "error", "outbound"):
        httpx2.get(
            f"{server.url}/api/test/{path}",
            headers={"url": f"{server.url}/healthz?Signature=SENTINEL"},
        )
    stdout = server.stop()

    spans = {span.name: span for span in otlp_receiver.spans()}
    queries = [
        span
        for span in otlp_receiver.spans()
        if otlp_receiver.attributes(span.attributes).get("db.query.text")
        in ("select 1", "select 2")
    ]
    assert spans["GET /api/test/queries"].trace_id.hex() == callers_trace
    assert [span.trace_id.hex() for span in queries] == [callers_trace] * 2
    outbound = otlp_receiver.attributes(spans["GET"].attributes)
    assert spans["GET"].trace_id == spans["GET /api/test/outbound"].trace_id
    assert str(outbound["url.full"]).endswith("/healthz?Signature=REDACTED")

    assert "{'state': 'ready'}" in [
        record.body.string_value for record in otlp_receiver.log_records()
    ]
    (created,) = [
        record
        for record in otlp_receiver.log_records()
        if "squad synced" in record.body.string_value
    ]
    assert otlp_receiver.attributes(created.attributes) == {
        "entry_id": 3,
        "entry_name": "Premonition XI",
        "tenant": "t1",
    }
    (line,) = [line for line in stdout if line["event"] == "squad synced"]
    assert (line["entry_name"], line["tenant"]) == ("Premonition XI", "t1")
    assert (
        line["otelTraceID"]
        == created.trace_id.hex()
        == spans["GET /api/test/log"].trace_id.hex()
    )
    (failure,) = [
        record
        for record in otlp_receiver.log_records()
        if otlp_receiver.attributes(record.attributes).get("exception.message")
        == "boom"
    ]
    assert failure.trace_id == spans["GET /api/test/error"].trace_id
    assert otlp_receiver.attributes(failure.attributes)["tenant"] == "t1"
    (line,) = [line for line in stdout if "boom" in line.get("exception", "")]
    assert line["event"] == "unhandled exception"
    assert line["otelTraceID"] == failure.trace_id.hex()

    assert {"http.server.request.duration", "db.client.connection.count"} <= (
        otlp_receiver.metric_names()
    )
    traces = next(r for r in otlp_receiver.requests if r.path == "/v1/traces")
    resource = traces.message.resource_spans[0].resource
    assert otlp_receiver.attributes(resource.attributes)["service.name"] == PROJECT_SLUG


def test_without_a_destination_log_lines_still_carry_their_trace(telemetry_app):
    server = telemetry_app()
    httpx2.get(f"{server.url}/api/test/log")
    httpx2.get(f"{server.url}/api/test/plain")
    stdout = server.stop()
    first, second = (
        line["otelTraceID"]
        for line in stdout
        if line["event"] in ("squad synced", "plain")
    )
    assert len(first) == len(second) == 32
    assert first != second
    assert not [line for line in stdout if line["level"] in ("warning", "error")]


def test_bound_fields_stay_with_their_request_on_a_pipelined_connection(telemetry_app):
    server = telemetry_app()
    address = urlsplit(server.url)
    with socket.create_connection((address.hostname, address.port)) as connection:
        connection.sendall(
            b"GET /api/test/log HTTP/1.1\r\nHost: test\r\n\r\n"
            b"GET /api/test/plain HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n"
        )
        while connection.recv(4096):
            pass
    lines = {line["event"]: line for line in server.stop()}
    assert lines["squad synced"]["tenant"] == "t1"
    assert "tenant" not in lines["plain"]


@pytest.mark.parametrize("conventions", ["http,database", "http/dup"])
def test_sign_in_parameters_never_leave_the_application(
    telemetry_app, otlp_receiver, conventions
):
    server = telemetry_app(
        OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url,
        OTEL_SEMCONV_STABILITY_OPT_IN=conventions,
    )
    secrets = "code=SENTINEL&state=SENTINEL&AWSAccessKeyId=SENTINEL&keep=1"
    httpx2.get(f"{server.url}/healthz?{secrets}")
    httpx2.get(f"{server.url}/healthz%3Faccess_token=SENTINEL")
    handshake = {
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version": "13",
    }
    refused = httpx2.get(f"{server.url}/ws?{secrets}", headers=handshake)
    assert refused.status_code == 403
    httpx2.get(
        f"{server.url}/api/test/outbound",
        headers={"url": f"{server.url}/healthz?{secrets}"},
    )
    stdout = server.stop()
    attributes = [
        otlp_receiver.attributes(span.attributes) for span in otlp_receiver.spans()
    ]
    redacted = "code=REDACTED&state=REDACTED&AWSAccessKeyId=REDACTED&keep=1"
    assert redacted in [span.get("url.query") for span in attributes]
    assert "/healthz?access_token=REDACTED" in [
        span.get("url.path") for span in attributes
    ]
    assert f"{server.url}/healthz?{redacted}" in [
        span.get("url.full") for span in attributes
    ]
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert [line for line in stdout if '"WebSocket /ws?' in line["event"]]
    assert not [line for line in stdout if "SENTINEL" in str(line)]


def test_captured_headers_of_outbound_requests_carry_no_credentials(
    telemetry_app, otlp_receiver, monkeypatch
):
    monkeypatch.delenv(
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS", raising=False
    )
    server = telemetry_app(
        OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url,
        OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_REQUEST=".*",
        OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_RESPONSE=".*",
    )
    httpx2.get(
        f"{server.url}/api/test/send-credentials",
        headers={"url": f"{server.url}/api/test/issue-credentials"},
    )
    stdout = server.stop()

    (outbound,) = [
        attributes
        for span in otlp_receiver.spans()
        if str(
            (attributes := otlp_receiver.attributes(span.attributes)).get("url.full")
        ).endswith("/api/test/issue-credentials")
    ]
    headers = {
        name.removeprefix("http."): [item.string_value for item in value.values]
        for name, value in outbound.items()
        if name.startswith(("http.request.header.", "http.response.header."))
    }
    names = (
        "authorization",
        "x_api_authorization",
        "cookie",
        "set_cookie",
        "access_token",
        "refresh_token",
        "id_token",
    )
    for header in [
        f"{direction}.header.{name}"
        for direction in ("request", "response")
        for name in names
    ]:
        assert set(headers[header]) in ({"REDACTED"}, {"[REDACTED]"}), header
    # Names that only contain one of those keep their values.
    assert headers["request.header.cookie_policy"] == ["strict"]
    assert headers["request.header.x_has_cookie"] == ["yes"]
    assert headers["response.header.set_cookie_count"] == ["2"]
    assert headers["response.header.x_has_cookie"] == ["yes"]
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert not [line for line in stdout if "SENTINEL" in str(line)]


@pytest.mark.parametrize(
    "operators", ["X-Session-Key,x-debug-.*", ""], ids=["expressions", "empty"]
)
def test_the_operators_header_expressions_stay_in_force_beside_the_credentials(
    telemetry_app, otlp_receiver, operators
):
    server = telemetry_app(
        OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url,
        OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_REQUEST=".*",
        OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_RESPONSE=".*",
        OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS=operators,
    )
    httpx2.get(
        f"{server.url}/api/test/send-credentials",
        headers={"url": f"{server.url}/api/test/issue-credentials"},
    )
    server.stop()

    (outbound,) = [
        attributes
        for span in otlp_receiver.spans()
        if str(
            (attributes := otlp_receiver.attributes(span.attributes)).get("url.full")
        ).endswith("/api/test/issue-credentials")
    ]
    headers = {
        name.removeprefix("http."): [item.string_value for item in value.values]
        for name, value in outbound.items()
        if name.startswith(("http.request.header.", "http.response.header."))
    }
    redacted = ({"REDACTED"}, {"[REDACTED]"})
    for direction in ("request", "response"):
        for name in (
            "authorization",
            "x_api_authorization",
            "cookie",
            "set_cookie",
            "access_token",
            "refresh_token",
            "id_token",
        ):
            header = f"{direction}.header.{name}"
            assert set(headers[header]) in redacted, header
        for name in ("x_session_key", "x_debug_dump"):
            header = f"{direction}.header.{name}"
            if operators:
                assert set(headers[header]) in redacted, header
            else:
                assert headers[header] == ["operator-secret"], header
        assert headers[f"{direction}.header.x_has_cookie"] == ["yes"]


def plain(value):
    """An OTLP value as Python data, with either redaction marker read as `REDACTED`."""
    match value.WhichOneof("value"):
        case "kvlist_value":
            return {item.key: plain(item.value) for item in value.kvlist_value.values}
        case "array_value":
            return [plain(item) for item in value.array_value.values]
        case "string_value" if value.string_value == "[REDACTED]":
            return "REDACTED"
        case kind:
            return getattr(value, kind)


def test_exported_log_records_carry_no_credentials(telemetry_app, otlp_receiver):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    httpx2.get(f"{server.url}/api/test/log-credentials")
    stdout = server.stop()

    ours, library = [
        {item.key: plain(item.value) for item in record.attributes}
        for record in otlp_receiver.log_records()
        if record.body.string_value == "token refused"
    ]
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
                    "access_token_expires_in": 28800,
                    "detail": "no authorization header",
                }
            }
        ],
        "pairs": [["Authorization", "REDACTED"], ["Accept", "text/html"]],
        "raw": [[b"cookie", "REDACTED"], [b"host", b"app.test"]],
    }
    assert ours == {**redacted, "Id_Token": "REDACTED"}
    assert library == redacted
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert not [line for line in stdout if "SENTINEL" in str(line)]


def as_text(value):
    """Logged data with bytes, and the `b'...'` that stands for them, read as text."""
    match value:
        case dict():
            return {as_text(name): as_text(item) for name, item in value.items()}
        case list():
            return [as_text(item) for item in value]
        case bytes():
            return value.decode()
        case str() if value.startswith("b'") and value.endswith("'"):
            return value[2:-1]
        case _:
            return value


def test_credentials_under_names_of_bytes_are_redacted_in_every_log(
    telemetry_app, otlp_receiver
):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    httpx2.get(f"{server.url}/api/test/log-byte-names")
    # A line that is not JSON must reach the assertions below; the server has stopped by then.
    with contextlib.suppress(json.JSONDecodeError):
        server.stop()
    output = server.log.read_text()

    redacted = {
        "entry_id": 3,
        "headers": {
            "host": "app.test",
            "cookie": "REDACTED",
            "authorization": "REDACTED",
        },
        "responses": [{"Set-Cookie": "REDACTED", "X-API-Authorization": "REDACTED"}],
    }
    assert [
        as_text({item.key: plain(item.value) for item in record.attributes})
        for record in otlp_receiver.log_records()
        if record.body.string_value == "headers read"
    ] == [redacted] * 2
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert "SENTINEL" not in output
    lines = [json.loads(line) for line in output.splitlines()]
    assert [
        as_text({name: line.get(name) for name in redacted})
        for line in lines
        if line["event"] == "headers read"
    ] == [redacted] * 2


def test_credentials_in_an_event_that_is_a_mapping_are_redacted(
    telemetry_app, otlp_receiver
):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    httpx2.get(f"{server.url}/api/test/log-mapping-event")
    stdout = server.stop()

    assert [
        plain(record.body)
        for record in otlp_receiver.log_records()
        if record.body.WhichOneof("value") == "kvlist_value"
    ] == [
        {
            "probe": "event mapping",
            "access_token": "REDACTED",
            "responses": [{"Set-Cookie": "REDACTED", "status": 200}],
        }
    ]
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert not [line for line in stdout if "SENTINEL" in str(line)]


def test_credentials_in_a_mappings_items_view_are_redacted_in_every_log(
    telemetry_app, otlp_receiver
):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    httpx2.get(f"{server.url}/api/test/log-items-views")
    stdout = server.stop()

    redacted = {
        "headers": [
            ["authorization", "REDACTED"],
            ["set-cookie", "REDACTED"],
            ["content-type", "application/json"],
        ],
        "responses": [
            {"cookies": [["access_token", "REDACTED"], ["theme", "dark"]]},
        ],
        "replies": [["login", {"refresh_token": "REDACTED", "expires_in": 28800}]],
    }
    assert [
        {item.key: plain(item.value) for item in record.attributes}
        for record in otlp_receiver.log_records()
        if record.body.string_value == "items listed"
    ] == [redacted] * 2
    assert [
        {name: line.get(name) for name in redacted}
        for line in stdout
        if line["event"] == "items listed"
    ] == [redacted] * 2
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert not [line for line in stdout if "SENTINEL" in str(line)]


def test_credentials_in_a_bound_items_view_are_redacted_in_every_log(
    telemetry_app, otlp_receiver
):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    answer = httpx2.get(f"{server.url}/api/test/log-bound-items-view")
    assert answer.status_code == 500
    stdout = server.stop()

    redacted = [["authorization", "REDACTED"], ["content-type", "application/json"]]
    for message in (
        "headers noted",
        "headers bound",
        "Unhandled exception in FastAPI request",
        '"GET /api/test/log-bound-items-view HTTP/1.1" 500',
    ):
        (record,) = [
            record
            for record in otlp_receiver.log_records()
            if message in record.body.string_value
        ]
        (headers,) = [
            plain(item.value) for item in record.attributes if item.key == "headers"
        ]
        assert headers == redacted, message
    (line,) = [line for line in stdout if line["event"] == "headers bound"]
    assert line["headers"] == redacted
    assert not [
        request.path
        for request in otlp_receiver.requests
        if b"SENTINEL" in request.message.SerializeToString()
    ]
    assert not [line for line in stdout if "SENTINEL" in str(line)]


def test_redacting_fields_leaves_the_message_of_a_record_as_written(
    telemetry_app, otlp_receiver
):
    server = telemetry_app(OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url)
    httpx2.get(f"{server.url}/api/test/log-messages")
    stdout = server.stop()

    written = ["cookie=ginger", "oatmeal"]
    assert [line["event"] for line in stdout if line["logger"] == "library"] == written
    assert [
        record.body.string_value
        for record in otlp_receiver.log_records()
        if otlp_receiver.attributes(record.attributes).get("probe") == "message"
    ] == written


def test_debug_logs_carry_no_header_of_an_outbound_request(
    telemetry_app, otlp_receiver
):
    server = telemetry_app(
        OTEL_EXPORTER_OTLP_ENDPOINT=otlp_receiver.url, LOG_LEVEL="debug"
    )
    answer = httpx2.get(
        f"{server.url}/api/test/debug-outbound",
        headers={"url": f"{server.url}/api/test/issue-credentials"},
    )
    assert answer.status_code == 200
    stdout = server.stop()

    headers = ("SENTINEL", "operator-secret")
    assert not [line for line in stdout if any(text in str(line) for text in headers)]
    assert not [
        record
        for record in otlp_receiver.log_records()
        if any(text.encode() in record.SerializeToString() for text in headers)
    ]
    # Debug records without headers stay, the HTTP client's own included.
    expected = (
        "application detail",
        "library detail",
        "connect_tcp.started",
        "start_tls.started",
    )
    for messages in (
        [line["event"] for line in stdout],
        [record.body.string_value for record in otlp_receiver.log_records()],
    ):
        for start in expected:
            assert [message for message in messages if message.startswith(start)], start


def test_the_server_stops_when_nothing_listens_at_the_endpoint(telemetry_app):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        server = telemetry_app(
            OTEL_EXPORTER_OTLP_ENDPOINT=f"http://127.0.0.1:{closed.getsockname()[1]}"
        )
        stdout = server.stop()
    assert [line for line in stdout if "opentelemetry.exporter" in line["logger"]]
