import asyncio
import json
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx2
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth.keep_alive import get_refresh_lock
from app.auth.models import FplCredential, VaultKey
from app.auth.vault import Vault, key_fingerprint
from app.fpl.freshness import current_time

KEY = "k" * 32
# FPL's login server, as https://account.premierleague.com/as/.well-known/openid-configuration
# names it: the authority of every sign-in that can be imported.
ISSUER = "https://account.premierleague.com/as"
# Of a stored sign-in. Not FPL's own, so that only the stored authority leads to it.
AUTHORITY = "https://account.premierleague.com/made-up-as"


@pytest.fixture
def master_key(monkeypatch, request):
    """The app starts under the parametrized key, if any: request this before `client`."""
    if request.param is not None:
        monkeypatch.setenv("PREMONITION_MASTER_KEY", request.param)
    return request.param


@pytest.mark.parametrize(
    ("master_key", "status", "fingerprint"),
    [
        (KEY, "READY", key_fingerprint(KEY)),
        (None, "MISSING_KEY", None),
    ],
    indirect=["master_key"],
)
def test_auth_status_reports_the_vault(master_key, client, status, fingerprint):
    response = client.get("/api/auth/status")
    assert response.status_code == 200
    assert response.json() == {
        "vault_status": status,
        "key_fingerprint": fingerprint,
        "entry_id": None,
        "sign_in_status": "NOT_SIGNED_IN",
        "lapsed_at": None,
    }


def test_auth_status_names_the_fpl_entry(client, session_factory):
    with session_factory.begin() as session:
        session.add(FplCredential(id=1, entry_id=1234, updated_at=datetime.now(UTC)))
    assert client.get("/api/auth/status").json()["entry_id"] == 1234


# The access token's expiry says nothing about the sign-in: it runs out between refreshes.
PAST = datetime(2020, 3, 13, 15, 0, tzinfo=UTC)
FUTURE = datetime(2099, 3, 13, 15, 0, tzinfo=UTC)
LAPSED = datetime(2026, 3, 13, 14, 50, tzinfo=UTC)


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    ("tokens", "expires_at", "lapsed_at", "sign_in_status"),
    [
        (False, None, None, "NOT_SIGNED_IN"),
        (True, PAST, None, "SIGNED_IN"),
        (True, FUTURE, LAPSED, "EXPIRED"),
    ],
    ids=["without-tokens", "with-tokens", "lapsed"],
)
def test_auth_status_reports_the_stored_sign_in(
    master_key, client, session_factory, tokens, expires_at, lapsed_at, sign_in_status
):
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=1234,
                access_token=vault.encrypt("made-up-access-token") if tokens else None,
                refresh_token=vault.encrypt("made-up-refresh-token")
                if tokens
                else None,
                expires_at=expires_at,
                lapsed_at=lapsed_at,
                updated_at=datetime.now(UTC),
            )
        )

    body = client.get("/api/auth/status").json()

    assert body["entry_id"] == 1234
    assert body["sign_in_status"] == sign_in_status
    assert (
        body["lapsed_at"] and datetime.fromisoformat(body["lapsed_at"])
    ) == lapsed_at


@pytest.mark.parametrize("master_key", ["b" * 32], indirect=True)
def test_auth_status_reports_the_stored_fingerprint_on_a_key_mismatch(
    master_key, app, session_factory
):
    with session_factory.begin() as session:
        session.add(
            VaultKey(
                id=1,
                key_fingerprint=key_fingerprint("a" * 32),
                created_at=datetime.now(UTC),
            )
        )
    with TestClient(app) as client:
        body = client.get("/api/auth/status").json()
    assert body["vault_status"] == "KEY_MISMATCH"
    assert body["key_fingerprint"] == key_fingerprint("a" * 32)


@pytest.mark.parametrize(
    "master_key", [None, "b" * 32], ids=["missing-key", "key-mismatch"], indirect=True
)
@pytest.mark.parametrize(
    ("lapsed_at", "sign_in_status"),
    [(None, "NOT_SIGNED_IN"), (LAPSED, "EXPIRED")],
    ids=["with-tokens", "lapsed"],
)
def test_auth_status_calls_nobody_signed_in_without_the_key_of_the_sign_in(
    master_key, app, session_factory, lapsed_at, sign_in_status
):
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            VaultKey(
                id=1,
                key_fingerprint=key_fingerprint(KEY),
                created_at=datetime.now(UTC),
            )
        )
        session.add(
            FplCredential(
                id=1,
                entry_id=1234,
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=FUTURE,
                lapsed_at=lapsed_at,
                updated_at=datetime.now(UTC),
            )
        )
    before = stored_row(session_factory)

    with TestClient(app) as client:
        body = client.get("/api/auth/status").json()

    # The application then works from public data only. FPL's refusal stays one.
    assert body["sign_in_status"] == sign_in_status
    assert body["entry_id"] == 1234
    # It works again under its own key.
    assert stored_row(session_factory) == before


FPL_API = "https://fantasy.premierleague.com/api/"


def stored_row(session_factory) -> dict | None:
    """Every column of the stored sign-in, or `None` without one."""
    with session_factory() as session:
        credential = session.get(FplCredential, 1)
        return credential and {
            column.key: getattr(credential, column.key)
            for column in FplCredential.__table__.columns
        }


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "lapsed_entry",
    # FPL confirms the imported sign-in as that of entry 90000001.
    [None, 90000001, 1234],
    ids=["first-import", "after-a-lapse", "after-another-entrys-lapse"],
)
def test_importing_a_confirmed_sign_in_connects_its_entry_unless_another_is_stored(
    master_key, logs, client, session_factory, offline_fpl, fpl, lapsed_entry
):
    vault = Vault.from_secrets([KEY])
    if lapsed_entry:
        with session_factory.begin() as session:
            session.add(
                FplCredential(
                    id=1,
                    entry_id=lapsed_entry,
                    oidc_authority="https://account.premierleague.com/earlier-as",
                    oidc_client_id="earlier-client",
                    access_token=vault.encrypt("earlier-access-token"),
                    refresh_token=vault.encrypt("earlier-refresh-token"),
                    expires_at=PAST,
                    lapsed_at=LAPSED,
                    updated_at=LAPSED,
                )
            )
    expires_at = datetime(2027, 3, 13, 23, 0, tzinfo=UTC)
    claims = {
        "iss": ISSUER,
        "sub": "made-up-user",
        "aud": "made-up-audience",
        "client_id": "made-up-client",
        "exp": int(expires_at.timestamp()),
    }
    access_token = jwt.encode(claims, "made-up-signing-key-" * 2, algorithm="HS256")
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
    before = stored_row(session_factory)

    # As `oidc-client-ts` keeps a signed-in user in the browser's storage.
    response = client.post(
        "/api/auth/import",
        json={
            "key": f"oidc.user:{ISSUER}:made-up-client",
            "value": {
                "id_token": "made-up-id-token",
                "session_state": None,
                "access_token": access_token,
                "refresh_token": "made-up-refresh-token",
                "token_type": "Bearer",
                "scope": "openid profile email offline_access",
                "profile": {"sub": "made-up-user"},
                "expires_at": int(expires_at.timestamp()),
            },
        },
    )

    # The user has to disconnect before another entry can be connected.
    if lapsed_entry == 1234:
        assert response.status_code == 409
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["detail"] == "ANOTHER_ENTRY_CONNECTED"
        assert stored_row(session_factory) == before
        shown = response.text + str(logs())
        secrets = ["made-up-id-token", "made-up-refresh-token"]
        for part in [*secrets, *access_token.split(".")]:
            assert part not in shown
        return

    assert response.status_code == 200
    assert response.json()["entry_id"] == 90000001
    assert response.json()["sign_in_status"] == "SIGNED_IN"
    status = client.get("/api/auth/status").json()
    assert status["entry_id"] == 90000001
    assert status["sign_in_status"] == "SIGNED_IN"
    # FPL was asked who holds this token: without it, `me/` names no entry.
    assert any(
        f"Bearer {access_token}"
        in (r.headers.get("authorization"), r.headers.get("x-api-authorization"))
        for r in offline_fpl.requests
        if str(r.url) == f"{FPL_API}me/"
    )
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert credential.oidc_authority == ISSUER
    assert credential.oidc_client_id == "made-up-client"
    assert vault.decrypt(credential.access_token) == access_token
    assert vault.decrypt(credential.refresh_token) == "made-up-refresh-token"
    assert credential.expires_at == expires_at


def made_up_jwt() -> str:
    claims = {"sub": "made-up-user", "aud": "made-up-audience"}
    return jwt.encode(claims, "made-up-signing-key-" * 2, algorithm="HS256")


def sign_in_payload(access_token: str) -> dict:
    return {
        "key": f"oidc.user:{ISSUER}:made-up-client",
        "value": {
            "id_token": "leaked-id-token",
            "access_token": access_token,
            "refresh_token": "leaked-refresh-token",
            "token_type": "Bearer",
            "expires_at": 1804978800,
        },
    }


def with_key(key):
    return lambda payload: payload.update(key=key)


def with_value(**fields):
    return lambda payload: payload["value"].update(fields)


def without(field):
    return lambda payload: payload["value"].pop(field)


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    ("spoil", "pointer", "fpl_stays_unasked"),
    [
        (with_key(f"oidc.other:{ISSUER}:made-up-client"), "#/key", False),
        (with_key(f"oidc.user:{ISSUER}"), "#/key", False),
        (with_key(f"oidc.user:{ISSUER}:"), "#/key", False),
        (with_key("oidc.user:made-up-client"), "#/key", False),
        (without("access_token"), None, False),
        (without("refresh_token"), None, False),
        (without("expires_at"), None, False),
        (with_value(access_token=[made_up_jwt()]), None, False),
        (with_value(refresh_token=["leaked-refresh-token"]), None, False),
        (with_value(expires_at="leaked-expiry"), None, False),
        (with_value(access_token=made_up_jwt() + "\n"), None, True),
        (with_value(access_token="leaked-not-a-jwt"), None, True),
    ],
    ids=[
        "key-of-another-kind",
        "key-without-a-client-id",
        "key-with-an-empty-client-id",
        "key-without-an-authority",
        "no-access-token",
        "no-refresh-token",
        "no-expiry",
        "access-token-not-a-string",
        "refresh-token-not-a-string",
        "expiry-not-a-number",
        "access-token-ending-in-a-line-break",
        "access-token-not-a-jwt",
    ],
)
def test_a_refused_import_is_a_validation_error_that_leaks_no_token(
    master_key, app, offline_fpl, fpl, logs, spoil, pointer, fpl_stays_unasked
):
    access_token = made_up_jwt()
    payload = sign_in_payload(access_token)
    spoil(payload)
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))

    # An unhandled exception is then answered and logged, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/import", json=payload)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    if pointer:
        assert pointer in [error["pointer"] for error in response.json()["errors"]]
    if fpl_stays_unasked:
        assert offline_fpl.requests == []
    shown = response.text + str(logs())
    for part in ["leaked-", *access_token.split(".")]:
        assert part not in shown


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "authority",
    [
        "https://login.example.test/as",
        "https://account.premierleague.com.example.test/as",
        "http://account.premierleague.com/as",
        "https://account.premierleague.com/other-as",
        "https://account.premierleague.com/as/",
        # A host that the application knows, but not to sign in at.
        "https://fantasy.premierleague.com/as",
    ],
)
def test_an_import_from_another_login_server_than_fpls_is_refused(
    master_key, client, session_factory, offline_fpl, fpl, authority
):
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
    payload = sign_in_payload(made_up_jwt())
    with_key(f"oidc.user:{authority}:made-up-client")(payload)

    response = client.post("/api/auth/import", json=payload)

    # Its refresh token would be sent to that server, which could never renew it.
    assert response.status_code == 422
    assert [error["pointer"] for error in response.json()["errors"]] == ["#/key"]
    assert offline_fpl.requests == []
    assert stored_row(session_factory) is None


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "refresh_token",
    ["", "leaked-\n", "leaked-é", "leaked-\ud800"],
    ids=["empty", "line-break", "not-ascii", "no-character"],
)
def test_an_import_with_a_refresh_token_that_no_server_issues_is_refused(
    master_key, app, session_factory, offline_fpl, fpl, logs, refresh_token
):
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
    payload = sign_in_payload(made_up_jwt())
    with_value(refresh_token=refresh_token)(payload)

    # An unhandled exception is then answered and logged, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/auth/import",
            # JSON's escapes can write half of a surrogate pair, which UTF-8 cannot.
            content=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )

    # It would be refused at the first refresh, and not as a lapse.
    assert response.status_code == 422
    pointers = [error["pointer"] for error in response.json()["errors"]]
    assert pointers == ["#/value/refresh_token"]
    assert offline_fpl.requests == []
    assert stored_row(session_factory) is None
    assert "leaked-" not in response.text + str(logs())


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "expires_at",
    # Valid dates, but not ten minutes earlier or not in UTC.
    ["0001-01-01T00:05:00Z", "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"],
)
def test_an_import_with_an_expiry_that_cannot_be_reckoned_with_is_refused(
    master_key, app, session_factory, offline_fpl, fpl, expires_at
):
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
    payload = sign_in_payload(made_up_jwt())
    with_value(expires_at=expires_at)(payload)

    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/import", json=payload)

    assert response.status_code == 422
    pointers = [error["pointer"] for error in response.json()["errors"]]
    assert pointers == ["#/value/expires_at"]
    assert offline_fpl.requests == []
    assert stored_row(session_factory) is None


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "browsers_error", [timedelta(minutes=50), timedelta(days=9000)], ids=str
)
def test_an_imported_access_token_never_outlives_its_own_expiry(
    master_key, client, session_factory, offline_fpl, fpl, browsers_error
):
    expiry = datetime(2027, 3, 13, 23, 0, tzinfo=UTC)
    claims = {"sub": "made-up-user", "exp": int(expiry.timestamp())}
    access_token = jwt.encode(claims, "made-up-signing-key-" * 2, algorithm="HS256")
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
    payload = sign_in_payload(access_token)
    # The browser reckons this by its own clock, which is fast.
    with_value(expires_at=int((expiry + browsers_error).timestamp()))(payload)

    response = client.post("/api/auth/import", json=payload)

    assert response.status_code == 200
    # Else it would come due for a refresh only after FPL has stopped accepting it.
    with session_factory() as session:
        assert session.get_one(FplCredential, 1).expires_at == expiry


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
def test_the_refusal_of_an_access_token_that_is_no_jwt_says_why(master_key, client):
    response = client.post("/api/auth/import", json=sign_in_payload("leaked-not-a-jwt"))

    [error] = response.json()["errors"]
    assert error["pointer"] == "#/value/access_token"
    # What the user reads, so whole: it names the value and repeats nothing of it.
    assert error["detail"] == "The access token is not a JSON Web Token (JWT)."


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    ("sub", "aud", "refused"),
    [
        ("leaked-client", "leaked-client", True),
        ("leaked-client", ["leaked-client"], True),
        ("leaked-client", ["made-up-audience", "leaked-client"], True),
        ("made-up-user", "made-up-user-audience", False),
        ("made-up-user", ["made-up-user-audience", "made-up-audience"], False),
        # Both claims are optional: without them, `me/` is left to decide.
        (None, None, False),
        ("made-up-user", None, False),
        (None, "made-up-audience", False),
    ],
    ids=[
        "audience-is-the-subject",
        "only-audience-is-the-subject",
        "one-audience-is-the-subject",
        "subject-within-the-audience",
        "subject-within-one-audience",
        "neither-subject-nor-audience",
        "no-audience",
        "no-subject",
    ],
)
def test_an_import_of_a_token_issued_to_its_own_audience_is_refused(
    master_key, client, session_factory, offline_fpl, fpl, logs, sub, aud, refused
):
    # A claim given as `None` is left out of the token.
    named = {"sub": sub, "aud": aud}
    claims = {"client_id": "made-up-client"}
    claims |= {name: value for name, value in named.items() if value is not None}
    access_token = jwt.encode(claims, "made-up-signing-key-" * 2, algorithm="HS256")
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))

    response = client.post("/api/auth/import", json=sign_in_payload(access_token))

    assert response.status_code == (422 if refused else 200)
    if refused:
        [error] = response.json()["errors"]
        assert error["pointer"] == "#/value/access_token"
        assert (
            error["detail"] == "The access token does not belong to a signed-in user."
        )
        assert offline_fpl.requests == []
        with session_factory() as session:
            assert session.get(FplCredential, 1) is None
        shown = response.text + str(logs())
        for part in ["leaked-", *access_token.split(".")]:
            assert part not in shown


@pytest.mark.parametrize(
    "master_key", [None, "b" * 32], ids=["missing-key", "key-mismatch"], indirect=True
)
def test_an_import_without_a_ready_vault_answers_a_problem_and_stores_nothing(
    master_key, app, session_factory, offline_fpl, fpl
):
    with session_factory.begin() as session:
        session.add(
            VaultKey(
                id=1,
                key_fingerprint=key_fingerprint(KEY),
                created_at=datetime.now(UTC),
            )
        )
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))

    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/import", json=sign_in_payload(made_up_jwt()))

    # The vault is locked until the server is started with its key.
    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    with session_factory() as session:
        assert session.get(FplCredential, 1) is None


class WatchedLock(asyncio.Lock):
    """Tells when someone has to wait for it."""

    def __init__(self):
        super().__init__()
        self.waited_for = Future()

    async def acquire(self):
        if self.locked() and not self.waited_for.done():
            self.waited_for.set_result(None)
        return await super().acquire()


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "refresh_answer",
    [
        httpx2.Response(
            200,
            json={
                "access_token": "made-up-next-access-token",
                "expires_in": 28800,
                "refresh_token": "made-up-next-refresh-token",
            },
        ),
        httpx2.Response(400, json={"error": "invalid_grant"}),
    ],
    ids=["refreshed", "refused"],
)
def test_an_import_during_a_refresh_is_what_stays_stored(
    master_key, app, session_factory, offline_fpl, fpl, refresh_answer
):
    due = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: due
    lock = WatchedLock()

    async def watched_lock():
        yield lock

    app.dependency_overrides[get_refresh_lock] = watched_lock
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=due,
                updated_at=due - timedelta(hours=8),
            )
        )
    access_token = made_up_jwt()
    offline_fpl.answer(f"{AUTHORITY}/token", refresh_answer, method="POST")
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
    refresh_hold = offline_fpl.hold(f"{AUTHORITY}/token", "POST")
    me_hold = offline_fpl.hold(f"{FPL_API}me/")

    with TestClient(app) as client, ThreadPoolExecutor() as threads:
        try:
            refresh = threads.submit(client.post, "/api/auth/refresh")
            assert refresh_hold.arrived.wait(5)
            imported = threads.submit(
                client.post, "/api/auth/import", json=sign_in_payload(access_token)
            )
            # FPL is asked while the refresh is still in flight: before the lock is taken.
            assert me_hold.arrived.wait(5)
            me_hold.release()
            # The import now waits for the refresh, or has stored without waiting.
            assert wait(
                [imported, lock.waited_for], timeout=5, return_when=FIRST_COMPLETED
            ).done
        finally:
            me_hold.release()
            refresh_hold.release()
        refresh.result(5)
        response = imported.result(5)
        status = client.get("/api/auth/status").json()

    assert response.status_code == 200
    assert status["sign_in_status"] == "SIGNED_IN"
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert vault.decrypt(credential.access_token) == access_token
    assert vault.decrypt(credential.refresh_token) == "leaked-refresh-token"


class HandingOverLock(WatchedLock):
    """Holds up its first holder, after the release, until `next_holder` is done."""

    next_holder: Future

    def __init__(self):
        super().__init__()
        self.handed_over = False

    async def __aexit__(self, exc_type, exc, tb):
        await super().__aexit__(exc_type, exc, tb)
        if not self.handed_over:
            self.handed_over = True
            await asyncio.wait([asyncio.wrap_future(self.next_holder)], timeout=5)


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
def test_a_refresh_that_a_disconnect_overtakes_answers_that_nobody_is_signed_in(
    master_key, app, session_factory, offline_fpl
):
    due = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: due
    lock = HandingOverLock()

    async def handing_over_lock():
        yield lock

    app.dependency_overrides[get_refresh_lock] = handing_over_lock
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                entry_id=90000001,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=due,
                updated_at=due - timedelta(hours=8),
            )
        )
    offline_fpl.answer(
        f"{AUTHORITY}/token",
        httpx2.Response(
            200,
            json={
                "access_token": "made-up-next-access-token",
                "expires_in": 28800,
                "refresh_token": "made-up-next-refresh-token",
            },
        ),
        method="POST",
    )
    hold = offline_fpl.hold(f"{AUTHORITY}/token", "POST")

    # An unhandled exception is then answered, as a server does it.
    with (
        TestClient(app, raise_server_exceptions=False) as client,
        ThreadPoolExecutor() as threads,
    ):
        try:
            refresh = threads.submit(client.post, "/api/auth/refresh")
            assert hold.arrived.wait(5)
            lock.next_holder = threads.submit(client.post, "/api/auth/disconnect")
            assert wait([lock.waited_for], timeout=5).done
        finally:
            hold.release()
        response = refresh.result(10)
        disconnected = lock.next_holder.result(5)

    assert disconnected.status_code == 204
    assert stored_row(session_factory) is None
    assert response.status_code == 409
    assert response.json()["detail"] == "NOT_SIGNED_IN"


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    ("before_expiry", "due"),
    [(timedelta(minutes=10), True), (timedelta(minutes=10, seconds=1), False)],
    ids=["due", "not-yet-due"],
)
def test_a_manual_refresh_rotates_the_tokens_once_the_access_token_is_due(
    master_key, app, client, session_factory, offline_fpl, before_expiry, due
):
    expiry = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    now = expiry - before_expiry
    app.dependency_overrides[current_time] = lambda: now
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=expiry,
                updated_at=expiry - timedelta(hours=8),
            )
        )
        # Refuses a write that stores one of the three without the others.
        session.execute(
            text(
                "CREATE TRIGGER rotated_together BEFORE UPDATE ON fpl_credential "
                "WHEN (NEW.access_token IS NOT OLD.access_token) "
                "+ (NEW.refresh_token IS NOT OLD.refresh_token) "
                "+ (NEW.expires_at IS NOT OLD.expires_at) NOT IN (0, 3) "
                "BEGIN SELECT RAISE(ABORT, 'rotated apart'); END"
            )
        )
        # Notes a write that moves the time of the update without the tokens, or them without it.
        session.execute(text("CREATE TABLE dated_apart (credential INTEGER)"))
        session.execute(
            text(
                "CREATE TRIGGER dated_together AFTER UPDATE ON fpl_credential "
                "WHEN (NEW.updated_at IS NOT OLD.updated_at) "
                "<> (NEW.refresh_token IS NOT OLD.refresh_token) "
                "BEGIN INSERT INTO dated_apart VALUES (NEW.id); END"
            )
        )
    offline_fpl.answer(
        f"{AUTHORITY}/token",
        httpx2.Response(
            200,
            json={
                "access_token": "made-up-next-access-token",
                "token_type": "Bearer",
                "expires_in": 28800,
                "refresh_token": "made-up-next-refresh-token",
            },
        ),
        method="POST",
    )

    response = client.post("/api/auth/refresh")

    new_expiry = now + timedelta(seconds=28800) if due else expiry
    assert response.status_code == 200
    assert response.json() is not None
    assert datetime.fromisoformat(response.json()["expires_at"]) == new_expiry
    grant = {
        "grant_type": ["refresh_token"],
        "refresh_token": ["made-up-refresh-token"],
        "client_id": ["made-up-client"],
    }
    assert [parse_qs(r.content.decode()) for r in offline_fpl.requests] == (
        [grant] if due else []
    )
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
        dated_apart = session.scalar(text("SELECT count(*) FROM dated_apart"))
    kept = "made-up-next" if due else "made-up"
    assert vault.decrypt(credential.access_token) == f"{kept}-access-token"
    assert vault.decrypt(credential.refresh_token) == f"{kept}-refresh-token"
    assert credential.expires_at == new_expiry
    assert credential.updated_at == (now if due else expiry - timedelta(hours=8))
    assert dated_apart == 0


@pytest.mark.parametrize(
    "master_key", [None, "b" * 32], ids=["missing-key", "key-mismatch"], indirect=True
)
def test_a_manual_refresh_without_a_ready_vault_answers_a_declared_problem(
    master_key, app, session_factory
):
    expiry = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: expiry
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            VaultKey(id=1, key_fingerprint=key_fingerprint(KEY), created_at=expiry)
        )
        session.add(
            FplCredential(
                id=1,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=expiry,
                updated_at=expiry - timedelta(hours=8),
            )
        )

    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/refresh")

    # The vault is locked until the server is started with its key: unavailable, not a bad answer.
    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    declared = app.openapi()["paths"]["/api/auth/refresh"]["post"]["responses"]
    assert "503" in declared


@pytest.mark.parametrize(
    "master_key", [None, "b" * 32], ids=["missing-key", "key-mismatch"], indirect=True
)
@pytest.mark.parametrize(
    ("stored", "detail"),
    [
        (None, "NOT_SIGNED_IN"),
        ("entry", "NOT_SIGNED_IN"),
        ("lapsed", "SIGN_IN_EXPIRED"),
    ],
    ids=["no-row", "entry-without-tokens", "lapsed"],
)
def test_a_manual_refresh_with_nothing_to_refresh_says_why_without_a_ready_vault(
    master_key, app, session_factory, offline_fpl, stored, detail
):
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        # An installation that has never had a key has no fingerprint of one.
        if master_key or stored == "lapsed":
            session.add(
                VaultKey(id=1, key_fingerprint=key_fingerprint(KEY), created_at=LAPSED)
            )
        if stored == "entry":
            # Connected by its public ID only.
            session.add(FplCredential(id=1, entry_id=1234, updated_at=LAPSED))
        if stored == "lapsed":
            session.add(
                FplCredential(
                    id=1,
                    entry_id=1234,
                    oidc_authority=AUTHORITY,
                    oidc_client_id="made-up-client",
                    access_token=vault.encrypt("made-up-access-token"),
                    refresh_token=vault.encrypt("made-up-refresh-token"),
                    expires_at=LAPSED + timedelta(minutes=10),
                    lapsed_at=LAPSED,
                    updated_at=LAPSED,
                )
            )

    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/refresh")

    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["detail"] == detail
    declared = app.openapi()["paths"]["/api/auth/refresh"]["post"]["responses"]
    assert "409" in declared
    assert not offline_fpl.requests


@pytest.mark.parametrize("master_key", [KEY], indirect=True)
def test_a_token_answer_that_fails_validation_leaks_none_of_its_values(
    master_key, app, session_factory, offline_fpl, logs
):
    expiry = datetime(2027, 3, 13, 15, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: expiry
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=expiry,
                updated_at=expiry - timedelta(hours=8),
            )
        )
    # Every value is of the wrong type, so that a validation error would show each.
    offline_fpl.answer(
        f"{AUTHORITY}/token",
        httpx2.Response(
            200,
            json={
                "access_token": ["leaked-access"],
                "token_type": "Bearer",
                "expires_in": "leaked-expiry",
                "refresh_token": ["leaked-refresh"],
            },
        ),
        method="POST",
    )

    # An unhandled exception is then answered and logged, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/refresh")

    assert offline_fpl.requests
    assert "leaked-" not in response.text + str(logs())
    # A bad answer from FPL, as `app.http_client` answers one.
    assert response.status_code == 502
    # The logged error's own message, at the end of its traceback: not that of a cause.
    messages = [
        record["exception"].splitlines()[-1].partition(": ")[2]
        for record in logs()
        if "exception" in record
    ]
    assert "the token answer failed validation" in messages
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert vault.decrypt(credential.refresh_token) == "made-up-refresh-token"
