import httpx2

LOG_KEYS = {"event", "level", "logger", "timestamp"}


def test_reload_mode_serves_requests(start_server):
    server = start_server("--reload")
    response = httpx2.get(f"{server.url}/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert '"logger": "uvicorn.access"' in server.log.read_text()


def test_server_log_lines_share_the_application_shape(start_server):
    server = start_server()
    httpx2.get(f"{server.url}/healthz")
    records = server.stop()
    assert {"uvicorn.access", "uvicorn.error"} <= {
        record["logger"] for record in records
    }
    assert all(LOG_KEYS <= record.keys() for record in records)
