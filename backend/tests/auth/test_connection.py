from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta

import httpx2
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.keep_alive import get_refresh_lock
from app.auth.models import FplCredential, VaultKey
from app.auth.vault import Vault, key_fingerprint
from app.fpl.freshness import Collection, current_time
from app.fpl.models import Gameweek, SquadSnapshot, SquadSource
from app.leagues.models import League, LeagueType, Rival
from app.sync.models import CollectorSnapshot, CollectorStatus
from tests.auth.sign_ins import (
    AUTHORITY,
    FPL_API,
    ISSUER,
    KEY,
    WatchedLock,
    made_up_jwt,
    sign_in_payload,
    stored_row,
)


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "lapsed_entry",
    # FPL confirms the imported sign-in as that of entry 90000001.
    [None, 90000001, 1234],
    ids=["first-import", "after-a-lapse", "after-another-entrys-lapse"],
)
def test_importing_a_confirmed_sign_in_connects_its_entry_unless_another_is_stored(
    logs, client, session_factory, offline_fpl, fpl, lapsed_entry
):
    vault = Vault.from_secrets([KEY])
    if lapsed_entry:
        lapsed = datetime(2026, 3, 13, 14, 50, tzinfo=UTC)
        with session_factory.begin() as session:
            session.add(
                FplCredential(
                    id=1,
                    entry_id=lapsed_entry,
                    oidc_authority="https://account.premierleague.com/earlier-as",
                    oidc_client_id="earlier-client",
                    access_token=vault.encrypt("earlier-access-token"),
                    refresh_token=vault.encrypt("earlier-refresh-token"),
                    expires_at=datetime(2020, 3, 13, 15, 0, tzinfo=UTC),
                    lapsed_at=lapsed,
                    updated_at=lapsed,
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


@pytest.mark.usefixtures("master_key")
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
    app, session_factory, offline_fpl, fpl, refresh_answer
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
                entry_id=90000001,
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


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    ("stored_entry", "tokens", "refused"),
    # FPL confirms the imported sign-in as that of entry 90000001.
    [(1234, True, True), (1234, False, False), (None, True, False)],
    ids=["working-sign-in", "entry-without-tokens", "tokens-without-an-entry"],
)
def test_only_a_stored_sign_in_of_another_entry_refuses_an_import(
    client, session_factory, offline_fpl, fpl, stored_entry, tokens, refused
):
    vault = Vault.from_secrets([KEY])
    moment = datetime(2026, 3, 13, 14, 50, tzinfo=UTC)
    with session_factory.begin() as session:
        earlier = FplCredential(id=1, entry_id=stored_entry, updated_at=moment)
        # Without tokens, the entry was connected by its public ID only.
        if tokens:
            earlier.oidc_authority = "https://account.premierleague.com/earlier-as"
            earlier.oidc_client_id = "earlier-client"
            earlier.access_token = vault.encrypt("earlier-access-token")
            earlier.refresh_token = vault.encrypt("earlier-refresh-token")
            earlier.expires_at = moment
        session.add(earlier)
    before = stored_row(session_factory)
    access_token = made_up_jwt()
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))

    response = client.post("/api/auth/import", json=sign_in_payload(access_token))

    if refused:
        assert response.status_code == 409
        assert response.json()["detail"] == "ANOTHER_ENTRY_CONNECTED"
        assert stored_row(session_factory) == before
        return
    assert response.status_code == 200
    status = client.get("/api/auth/status").json()
    assert status["entry_id"] == 90000001
    assert status["sign_in_status"] == "SIGNED_IN"
    with session_factory() as session:
        credential = session.get_one(FplCredential, 1)
    assert vault.decrypt(credential.access_token) == access_token


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "read_only", [False, True], ids=["first-import", "connected-read-only"]
)
def test_an_import_stores_the_private_classic_leagues_of_the_entry(
    app, client, session_factory, offline_fpl, fpl, read_only
):
    now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    # Connected by its public ID, with two of its leagues stored and one of them chosen.
    if read_only:
        with session_factory.begin() as session:
            session.add(FplCredential(id=1, entry_id=90000001, updated_at=now))
            session.add_all(
                League(
                    id=league_id,
                    name="Earlier name",
                    league_type=LeagueType.CLASSIC,
                    selected=league_id == 80000003,
                )
                for league_id in (80000003, 80000005)
            )
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))

    response = client.post(
        "/api/auth/import", json=sign_in_payload(made_up_jwt())
    ).raise_for_status()

    assert response.json()["entry_id"] == 90000001
    leagues = client.get("/api/fpl/leagues").json()
    assert leagues["state"] == "ok"
    assert datetime.fromisoformat(leagues["fetched_at"]) == now
    # The recorded entry is in public leagues too: these are its private Classic ones.
    private = {
        league["id"]: league["name"]
        for league in fpl("entry-90000001")["leagues"]["classic"]
        if league["id"] in range(80000001, 80000017)
    }
    assert {item["id"]: item["name"] for item in leagues["items"]} == private
    selected = [item["id"] for item in leagues["items"] if item["selected"]]
    assert selected == ([80000003] if read_only else [])


def test_connecting_the_same_public_entry_again_keeps_the_chosen_league(
    app, session_factory
):
    entry = {"entry_id": 90000001}
    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        client.post("/api/auth/connect", json=entry).raise_for_status()
        client.put("/api/fpl/leagues/80000003/selected").raise_for_status()

        response = client.post("/api/auth/connect", json=entry)

        assert response.status_code == 200
        leagues = client.get("/api/fpl/leagues").json()["items"]
    with session_factory() as session:
        assert session.scalars(select(FplCredential.entry_id)).all() == [90000001]
    assert {item["id"] for item in leagues} == set(range(80000001, 80000017))
    assert [item["id"] for item in leagues if item["selected"]] == [80000003]


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    ("selected", "left"),
    # The new entry is in league 80000001 and not in league 70000001.
    [(80000001, None), (70000001, None), (None, "Left League")],
    ids=["chose-a-shared-league", "chose-its-own-league", "had-left-a-league"],
)
@pytest.mark.parametrize("by_import", [True, False], ids=["import", "public-id"])
def test_connecting_another_entry_replaces_the_read_only_one(
    app, client, session_factory, offline_fpl, fpl, by_import, selected, left
):
    earlier = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
    now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    of_previous = (
        Collection.MY_TEAM,
        Collection.LEAGUE_STANDINGS,
        Collection.RIVAL_CHIPS,
    )
    of_no_entry = (
        Collection.BOOTSTRAP_STATIC,
        Collection.FIXTURES,
        Collection.LIVE_POINTS,
        Collection.SET_PIECE_NOTES,
    )
    with session_factory.begin() as session:
        session.add(
            FplCredential(
                id=1, entry_id=1234, cleared_league_name=left, updated_at=earlier
            )
        )
        for league_id in (80000001, 70000001):
            session.add(
                League(
                    id=league_id,
                    name="Earlier name",
                    league_type=LeagueType.CLASSIC,
                    selected=league_id == selected,
                )
            )
        session.flush()
        for league_id in (80000001, 70000001):
            session.add(
                Rival(
                    league_id=league_id,
                    entry_id=5678,
                    player_name="Made-up Rival",
                    entry_name="Made-up Side",
                    rank=1,
                    total=900,
                    event_total=50,
                    pinned=True,
                    chips_used=[],
                    fetched_at=earlier,
                )
            )
        stored = [Collection.MY_TEAM, Collection.ENTRY_LEAGUES, *of_no_entry]
        # These two are collected of the selected league, so only where there is one.
        if selected:
            stored += [Collection.LEAGUE_STANDINGS, Collection.RIVAL_CHIPS]
        for name in stored:
            session.add(
                CollectorSnapshot(
                    name=name, fetched_at=earlier, status=CollectorStatus.OK
                )
            )

    def rows_of_no_entry():
        with session_factory() as session:
            return session.execute(
                select(*CollectorSnapshot.__table__.columns)
                .where(CollectorSnapshot.name.in_(of_no_entry))
                .order_by(CollectorSnapshot.name)
            ).all()

    before = rows_of_no_entry()
    offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))

    if by_import:
        route, body = "/api/auth/import", sign_in_payload(made_up_jwt())
    else:
        route, body = "/api/auth/connect", {"entry_id": 90000001}
    response = client.post(route, json=body).raise_for_status()

    assert response.json()["entry_id"] == 90000001
    status = "SIGNED_IN" if by_import else "NOT_SIGNED_IN"
    assert response.json()["sign_in_status"] == status
    leagues = client.get("/api/fpl/leagues").json()
    assert datetime.fromisoformat(leagues["fetched_at"]) == now
    assert leagues["cleared_league_name"] is None
    assert {item["id"] for item in leagues["items"]} == set(range(80000001, 80000017))
    assert [item["id"] for item in leagues["items"] if item["selected"]] == []
    with session_factory() as session:
        assert session.scalars(select(Rival)).all() == []
        assert [session.get(CollectorSnapshot, name) for name in of_previous] == [
            None
        ] * 3
    # What is collected of no entry in particular stays as it was.
    assert rows_of_no_entry() == before


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize(
    ("master_key", "stored_entry", "lapsed"),
    # The public ID connected is 90000001.
    [
        (KEY, 1234, False),
        (KEY, 1234, True),
        ("b" * 32, 1234, False),
        (None, 1234, False),
        (KEY, 90000001, False),
        (KEY, 90000001, True),
        (None, 90000001, False),
    ],
    ids=[
        "other-entry-signed-in",
        "other-entry-lapsed",
        "other-entry-key-mismatch",
        "other-entry-without-a-master-key",
        "own-entry-signed-in",
        "own-entry-lapsed",
        "own-entry-without-a-master-key",
    ],
    indirect=["master_key"],
)
def test_a_public_id_of_another_entry_is_refused_while_a_sign_in_is_stored(
    app, session_factory, logs, stored_entry, lapsed
):
    moment = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
    other = stored_entry != 90000001
    league_id = 70000001 if other else 80000001
    vault = Vault.from_secrets([KEY])
    with session_factory.begin() as session:
        session.add(
            VaultKey(id=1, key_fingerprint=key_fingerprint(KEY), created_at=moment)
        )
        session.add(
            FplCredential(
                id=1,
                entry_id=stored_entry,
                oidc_authority="https://account.premierleague.com/made-up-as",
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=moment,
                lapsed_at=moment if lapsed else None,
                updated_at=moment,
            )
        )
        session.add(
            League(
                id=league_id,
                name="Made-up League",
                league_type=LeagueType.CLASSIC,
                selected=True,
            )
        )
        session.flush()
        session.add(
            Rival(
                league_id=league_id,
                entry_id=5678,
                player_name="Made-up Rival",
                entry_name="Made-up Side",
                rank=1,
                total=900,
                event_total=50,
                pinned=True,
                chips_used=[],
                fetched_at=moment,
            )
        )
        for name in (
            Collection.MY_TEAM,
            Collection.ENTRY_LEAGUES,
            Collection.LEAGUE_STANDINGS,
            Collection.RIVAL_CHIPS,
        ):
            session.add(
                CollectorSnapshot(
                    name=name, fetched_at=moment, status=CollectorStatus.OK
                )
            )

    def kept():
        with session_factory() as session:
            return [
                session.execute(
                    select(*model.__table__.columns).order_by(
                        *model.__table__.primary_key
                    )
                ).all()
                for model in (FplCredential, League, Rival, CollectorSnapshot)
            ]

    before, credential = kept(), stored_row(session_factory)

    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/auth/connect", json={"entry_id": 90000001})
        status = client.get("/api/auth/status").json()

    shown = response.text + str(logs())
    for part in ["access-token", "refresh-token"]:
        assert part not in shown

    if other:
        # Replacing the entry would drop the sign-in without a disconnect.
        assert response.status_code == 409
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["detail"] == "ANOTHER_ENTRY_CONNECTED"
        declared = app.openapi()["paths"]["/api/auth/connect"]["post"]["responses"]
        assert "409" in declared
        assert kept() == before
        return
    assert response.status_code == 200
    assert response.json()["entry_id"] == 90000001
    # Without its key a stored sign-in does not work, though it is kept.
    working = "SIGNED_IN" if status["vault_status"] == "READY" else "NOT_SIGNED_IN"
    sign_in_status = "EXPIRED" if lapsed else working
    assert response.json()["sign_in_status"] == sign_in_status
    assert status["sign_in_status"] == sign_in_status
    # Only the time of the update may differ.
    after = stored_row(session_factory)
    assert credential and after
    assert after == credential | {"updated_at": after["updated_at"]}
    with session_factory() as session:
        chosen = session.scalars(select(League.id).where(League.selected)).all()
    assert chosen == [league_id]


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize(
    ("master_key", "sign_in"),
    # `None` is an entry connected by its public ID only.
    [(KEY, "working"), (None, "lapsed"), (None, None)],
    ids=["signed-in", "lapsed-without-a-master-key", "read-only"],
    indirect=["master_key"],
)
def test_disconnecting_removes_the_entry_and_keeps_what_is_of_no_entry(
    client, session_factory, offline_fpl, fpl, sign_in
):
    moment = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
    # A league the entry has left is named only while no league is selected.
    left = None if sign_in else "Left League"
    of_entry = [
        Collection.ENTRY_LEAGUES,
        Collection.LEAGUE_STANDINGS,
        Collection.RIVAL_CHIPS,
    ]
    if sign_in:
        of_entry.append(Collection.MY_TEAM)
    of_no_entry = (
        Collection.BOOTSTRAP_STATIC,
        Collection.FIXTURES,
        Collection.LIVE_POINTS,
        Collection.SET_PIECE_NOTES,
    )
    with session_factory.begin() as session:
        # With a master key, the app has stored its fingerprint on starting.
        if session.get(VaultKey, 1) is None:
            session.add(
                VaultKey(id=1, key_fingerprint=key_fingerprint(KEY), created_at=moment)
            )
        credential = FplCredential(
            id=1, entry_id=1234, cleared_league_name=left, updated_at=moment
        )
        if sign_in:
            vault = Vault.from_secrets([KEY])
            credential.oidc_authority = "https://account.premierleague.com/made-up-as"
            credential.oidc_client_id = "made-up-client"
            credential.access_token = vault.encrypt("made-up-access-token")
            credential.refresh_token = vault.encrypt("made-up-refresh-token")
            credential.expires_at = moment
            credential.lapsed_at = moment if sign_in == "lapsed" else None
        session.add(credential)
        session.add(
            Gameweek(
                id=17,
                name="Gameweek 17",
                deadline_time=moment,
                is_current=True,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.add(
            League(
                id=70000001,
                name="Made-up League",
                league_type=LeagueType.CLASSIC,
                selected=left is None,
            )
        )
        session.flush()
        session.add(
            Rival(
                league_id=70000001,
                entry_id=5678,
                player_name="Made-up Rival",
                entry_name="Made-up Side",
                rank=1,
                total=900,
                event_total=50,
                pinned=True,
                chips_used=[],
                fetched_at=moment,
            )
        )
        # One is left from an entry that was replaced.
        for entry_id in (1234, 4321):
            session.add(
                SquadSnapshot(
                    entry_id=entry_id,
                    gameweek_id=17,
                    fetched_at=moment,
                    picks=[],
                    state_hash="made-up",
                    source=SquadSource.MY_TEAM if sign_in else SquadSource.PUBLIC,
                )
            )
        for name in (*of_entry, *of_no_entry):
            session.add(
                CollectorSnapshot(
                    name=name, fetched_at=moment, status=CollectorStatus.OK
                )
            )

    def rows(model):
        with session_factory() as session:
            return session.execute(
                select(*model.__table__.columns).order_by(*model.__table__.primary_key)
            ).all()

    def of_no_entry_in_particular():
        collected = [row for row in rows(CollectorSnapshot) if row.name in of_no_entry]
        return collected, rows(Gameweek), rows(VaultKey)

    before = of_no_entry_in_particular()

    response = client.post("/api/auth/disconnect")

    assert response.status_code == 204
    status = client.get("/api/auth/status").json()
    assert status["entry_id"] is None
    assert status["sign_in_status"] == "NOT_SIGNED_IN"
    assert status["lapsed_at"] is None
    leagues = client.get("/api/fpl/leagues").json()
    assert leagues["state"] == "not_collected"
    assert leagues["items"] == []
    assert leagues["cleared_league_name"] is None
    # No token stays stored.
    credential = stored_row(session_factory)
    assert not credential or not (
        credential["access_token"] or credential["refresh_token"]
    )
    assert rows(League) == []
    assert rows(Rival) == []
    assert rows(SquadSnapshot) == []
    assert {row.name for row in rows(CollectorSnapshot)} == set(of_no_entry)
    assert of_no_entry_in_particular() == before
    assert offline_fpl.requests == []
    if sign_in == "working":
        # Another entry's payload was refused until now.
        offline_fpl.answer(f"{FPL_API}me/", httpx2.Response(200, json=fpl("me")))
        imported = client.post("/api/auth/import", json=sign_in_payload(made_up_jwt()))
        assert imported.status_code == 200
        assert imported.json()["entry_id"] == 90000001


@pytest.mark.usefixtures("master_key")
@pytest.mark.parametrize("master_key", [KEY], indirect=True)
@pytest.mark.parametrize(
    "refresh_answer",
    [
        httpx2.Response(
            200,
            json={
                "access_token": "made-up-next-access-token",
                "token_type": "Bearer",
                "expires_in": 28800,
                "refresh_token": "made-up-next-refresh-token",
            },
        ),
        httpx2.Response(400, json={"error": "invalid_grant"}),
    ],
    ids=["refreshed", "refused"],
)
def test_a_disconnect_during_a_refresh_waits_for_it_and_leaves_nothing_stored(
    app, session_factory, offline_fpl, refresh_answer
):
    due = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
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
                entry_id=90000001,
                oidc_authority=AUTHORITY,
                oidc_client_id="made-up-client",
                access_token=vault.encrypt("made-up-access-token"),
                refresh_token=vault.encrypt("made-up-refresh-token"),
                expires_at=due,
                updated_at=due - timedelta(hours=8),
            )
        )
    offline_fpl.answer(f"{AUTHORITY}/token", refresh_answer, method="POST")
    hold = offline_fpl.hold(f"{AUTHORITY}/token", "POST")

    # The refresh's own failure is then answered, as a server does it.
    with (
        TestClient(app, raise_server_exceptions=False) as client,
        ThreadPoolExecutor() as threads,
    ):
        try:
            refresh = threads.submit(client.post, "/api/auth/refresh")
            assert hold.arrived.wait(5)
            disconnected = threads.submit(client.post, "/api/auth/disconnect")
            # The disconnect now waits for the refresh, or is done without waiting.
            assert wait(
                [disconnected, lock.waited_for], timeout=5, return_when=FIRST_COMPLETED
            ).done
            waited = not disconnected.done()
        finally:
            hold.release()
        refresh.result(5)
        response = disconnected.result(5)

    assert waited
    assert response.status_code == 204
    assert stored_row(session_factory) is None


def test_connecting_a_public_entry_id_needs_no_master_key(app, client, fpl):
    now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now

    response = client.post("/api/auth/connect", json={"entry_id": 90000001})

    assert response.status_code == 200
    assert response.json()["entry_id"] == 90000001
    assert response.json()["sign_in_status"] == "NOT_SIGNED_IN"
    status = client.get("/api/auth/status").json()
    assert status["vault_status"] == "MISSING_KEY"
    assert status["entry_id"] == 90000001
    assert status["sign_in_status"] == "NOT_SIGNED_IN"
    leagues = client.get("/api/fpl/leagues").json()
    assert leagues["state"] == "ok"
    assert datetime.fromisoformat(leagues["fetched_at"]) == now
    # The recorded entry is in public leagues too: these are its private Classic ones.
    private = {
        league["id"]: league["name"]
        for league in fpl("entry-90000001")["leagues"]["classic"]
        if league["id"] in range(80000001, 80000017)
    }
    assert {item["id"]: item["name"] for item in leagues["items"]} == private
