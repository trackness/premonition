from datetime import UTC, datetime

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.auth.models import FplCredential
from app.auth.vault import Vault
from tests.auth.test_router import (
    FPL_API,
    KEY,
    made_up_jwt,
    master_key,  # noqa: F401 (a fixture, requested by name)
    sign_in_payload,
)


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "me_answer",
    [
        httpx2.Response(401, json={"detail": "Made-up refusal"}),
        httpx2.Response(403, json={"detail": "Made-up refusal"}),
        httpx2.Response(200, json={"player": None, "watched": []}),
        httpx2.Response(200, json={"player": {"entry": None}, "watched": []}),
    ],
    ids=["unauthorized", "forbidden", "no-player", "no-entry"],
)
@pytest.mark.parametrize("earlier", [False, True], ids=["first-import", "signed-in"])
def test_an_import_that_fpl_does_not_confirm_is_refused_and_stores_nothing(
    app, session_factory, offline_fpl, logs, me_answer, earlier
):
    def stored() -> dict | None:
        with session_factory() as session:
            credential = session.get(FplCredential, 1)
            return credential and {
                column.key: getattr(credential, column.key)
                for column in FplCredential.__table__.columns
            }

    if earlier:
        vault = Vault.from_secrets([KEY])
        moment = datetime(2026, 3, 13, 14, 50, tzinfo=UTC)
        with session_factory.begin() as session:
            session.add(
                FplCredential(
                    id=1,
                    entry_id=90000001,
                    oidc_authority="https://account.premierleague.com/earlier-as",
                    oidc_client_id="earlier-client",
                    access_token=vault.encrypt("earlier-access-token"),
                    refresh_token=vault.encrypt("earlier-refresh-token"),
                    expires_at=moment,
                    lapsed_at=moment,
                    updated_at=moment,
                )
            )
    before = stored()
    access_token = made_up_jwt()
    offline_fpl.answer(f"{FPL_API}me/", me_answer)

    # An unhandled exception is then answered and logged, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/import", json=sign_in_payload(access_token))

    # A conflict with what FPL holds, not a fault of this server or of FPL.
    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["detail"] == "SIGN_IN_REFUSED"
    assert "409" in app.openapi()["paths"]["/api/auth/import"]["post"]["responses"]
    assert stored() == before
    shown = response.text + str(logs())
    for part in ["leaked-", *access_token.split(".")]:
        assert part not in shown


# 402 is right between the statuses that refuse the user.
@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize("status", [400, 402, 404])
def test_an_import_that_fpl_answers_with_another_client_error_fails_as_fpls(
    app, session_factory, offline_fpl, logs, status
):
    access_token = made_up_jwt()
    offline_fpl.answer(
        f"{FPL_API}me/", httpx2.Response(status, json={"detail": "Made-up failure"})
    )

    # An unhandled exception is then answered and logged, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/import", json=sign_in_payload(access_token))

    assert response.status_code == 502
    assert response.headers["content-type"] == "application/problem+json"
    with session_factory() as session:
        assert session.get(FplCredential, 1) is None
    shown = response.text + str(logs())
    for part in ["leaked-", *access_token.split(".")]:
        assert part not in shown


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
# Each answer holds something about the user, marked "private".
@pytest.mark.parametrize(
    "me_answer",
    [
        # Not HTML, which would say that the game is being updated.
        httpx2.Response(200, text="private-text"),
        httpx2.Response(200, json={"first_name": "private", "watched": []}),
        httpx2.Response(200, json={"player": {"entry": "private-entry"}}),
    ],
    ids=["not-json", "no-player-field", "entry-not-a-number"],
)
def test_an_import_that_fpl_answers_in_an_unexpected_shape_fails_as_fpls(
    app, session_factory, offline_fpl, logs, me_answer
):
    access_token = made_up_jwt()
    offline_fpl.answer(f"{FPL_API}me/", me_answer)

    # An unhandled exception is then answered and logged, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/import", json=sign_in_payload(access_token))

    assert response.status_code == 502
    assert response.headers["content-type"] == "application/problem+json"
    with session_factory() as session:
        assert session.get(FplCredential, 1) is None
    shown = response.text + str(logs())
    for part in ["leaked-", "private", *access_token.split(".")]:
        assert part not in shown
    # The logged error's own message, at the end of its traceback: not that of a cause.
    messages = [
        record["exception"].splitlines()[-1].partition(": ")[2]
        for record in logs()
        if "exception" in record
    ]
    assert "the me answer failed validation" in messages
