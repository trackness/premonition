import pytest

from app.settings import get_settings

HTML = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
}  # a browser navigation
ANY = {"Accept": "*/*"}  # how a browser loads a script


@pytest.fixture
def settings(settings, tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text(
        "<!doctype html><title>SPA</title>", encoding="utf-8"
    )
    (static / "assets/index-abc123.js").write_text("export {}", encoding="utf-8")
    (static / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    monkeypatch.setenv("STATIC_DIR", str(static))
    get_settings.cache_clear()
    return get_settings()


@pytest.mark.parametrize(
    "path",
    ["/", "/nested/route", "/owners/ada.lovelace", "/assets/gone"],
    ids=["root", "nested", "dotted", "under-assets"],
)
def test_navigations_get_the_entry_html_with_no_cache(client, path):
    response = client.get(path, headers=HTML)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-cache"
    assert "<title>SPA</title>" in response.text


def test_hashed_assets_are_served_without_no_cache(client):
    response = client.get("/assets/index-abc123.js", headers=ANY)
    assert response.status_code == 200
    assert "cache-control" not in response.headers


def test_a_file_without_a_hash_in_its_name_is_revalidated(client):
    response = client.get("/favicon.svg", headers=ANY)
    assert (response.status_code, response.headers["cache-control"]) == (
        200,
        "no-cache",
    )


def test_a_missing_asset_is_a_problem_404(client):
    response = client.get("/assets/does-not-exist.js", headers=ANY)
    assert (response.status_code, response.headers["content-type"]) == (
        404,
        "application/problem+json",
    )


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_a_navigation_to_an_unknown_api_path_gets_the_api_404(client, method):
    response = client.request(method, "/api/does-not-exist", headers=HTML)
    assert (response.status_code, response.headers["content-type"]) == (
        404,
        "application/problem+json",
    )


def test_docs_is_the_api_documentation_and_loads_the_schema_from_api(client):
    response = client.get("/docs", headers=HTML)
    assert response.status_code == 200
    assert "/api/openapi.json" in response.text
