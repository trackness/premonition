def test_the_health_check_follows_the_served_health_endpoint(start_server, run_module):
    server = start_server()
    port = server.url.rsplit(":", 1)[1]
    assert (
        run_module(
            "app.healthcheck", UVICORN_PORT=port, HTTP_PROXY="http://127.0.0.1:9"
        ).returncode
        == 0
    )
    server.stop()
    assert run_module("app.healthcheck", UVICORN_PORT=port).returncode == 1
