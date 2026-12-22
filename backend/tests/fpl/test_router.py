from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import ANY

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select

from app.db import get_read_engine
from app.fpl.freshness import Collection, current_time
from app.fpl.models import Gameweek
from app.leagues.models import League, LeagueType
from app.settings import SettingsDep
from app.sync.models import CollectorSnapshot, CollectorStatus


@contextmanager
def reversed_read_engine(settings: SettingsDep):
    """The read engine, with SQLite reversing any row order a query does not state."""
    with get_read_engine(settings) as engine:

        @event.listens_for(engine, "connect")
        def reverse(dbapi_connection, connection_record):
            dbapi_connection.execute("PRAGMA reverse_unordered_selects=ON")

        yield engine


class SomeNote:
    """Equal to any note: text that is not blank."""

    __hash__ = None

    def __eq__(self, other: object) -> bool:
        return isinstance(other, str) and bool(other.strip())

    def __repr__(self) -> str:
        return "<some note>"


def test_gameweeks_are_empty_before_the_first_sync(client):
    response = client.get("/api/fpl/gameweeks")
    assert response.status_code == 200
    assert response.json() == {
        "state": "not_synced",
        "items": [],
        "fetched_at": None,
        "stale": False,
        "note": None,
    }


def test_gameweeks_are_not_synced_when_no_collector_has_fetched(
    client, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            CollectorSnapshot(
                name=name,
                fetched_at=None,
                expires_at=None,
                status=status,
                detail=None,
            )
            for name, status in [
                ("bootstrap-static", CollectorStatus.FAILED),
                ("fixtures", CollectorStatus.PAUSED),
            ]
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "not_synced",
        "items": [],
        "fetched_at": None,
        "stale": False,
        "note": SomeNote(),
    }


def test_gameweeks_report_provisional_until_data_is_checked(client, session_factory):
    deadline = datetime(2026, 8, 22, 10, 0, tzinfo=UTC)
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=deadline,
                is_current=False,
                is_next=False,
                finished=True,
                data_checked=data_checked,
            )
            for id, data_checked in [(2, True), (1, False)]
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=datetime(2026, 8, 23, 9, 30, tzinfo=UTC),
                expires_at=None,
                status=CollectorStatus.OK,
                detail=None,
            )
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "ok",
        "items": [
            {
                "id": 1,
                "name": "Gameweek 1",
                "deadline_time": "2026-08-22T10:00:00Z",
                "finished": True,
                "data_checked": False,
                "status": "PROVISIONAL",
            },
            {
                "id": 2,
                "name": "Gameweek 2",
                "deadline_time": "2026-08-22T10:00:00Z",
                "finished": True,
                "data_checked": True,
                "status": "FINALIZED",
            },
        ],
        "fetched_at": "2026-08-23T09:30:00Z",
        "stale": ANY,
        "note": None,
    }


def test_gameweeks_are_listed_in_id_order_whatever_order_the_database_returns(
    app, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, 8, day, 10, 0, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
            # By name or by deadline, the order differs from the order by id.
            for id, day in [(10, 1), (1, 15), (2, 22)]
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=datetime(2026, 8, 23, 9, 30, tzinfo=UTC),
                expires_at=None,
                status=CollectorStatus.OK,
                detail=None,
            )
        )
    app.dependency_overrides[get_read_engine] = reversed_read_engine
    with TestClient(app) as client:
        items = client.get("/api/fpl/gameweeks").json()["items"]
    assert [gameweek["id"] for gameweek in items] == [1, 2, 10]


def test_gameweeks_have_no_items_while_nothing_has_been_synced(client, session_factory):
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=datetime(2026, 8, 15, 17, 30, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=None,
                expires_at=None,
                status=CollectorStatus.FAILED,
                detail=None,
            )
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "not_synced",
        "items": [],
        "fetched_at": None,
        "stale": False,
        "note": SomeNote(),
    }


def test_gameweeks_are_not_collected_when_only_another_collection_has_been_fetched(
    client, session_factory
):
    with session_factory.begin() as session:
        session.add(
            Gameweek(
                id=1,
                name="Gameweek 1",
                deadline_time=datetime(2026, 8, 15, 17, 30, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
        )
        session.add_all(
            [
                CollectorSnapshot(
                    name="bootstrap-static",
                    fetched_at=None,
                    expires_at=None,
                    status=CollectorStatus.FAILED,
                    detail=None,
                ),
                # A collector that has since failed has still synced something.
                CollectorSnapshot(
                    name="set-piece-notes",
                    fetched_at=datetime(2026, 8, 14, 9, 30, tzinfo=UTC),
                    expires_at=None,
                    status=CollectorStatus.FAILED,
                    detail=None,
                ),
            ]
        )
    assert client.get("/api/fpl/gameweeks").json() == {
        "state": "not_collected",
        "items": [],
        "fetched_at": None,
        "stale": False,
        "note": SomeNote(),
    }


def test_gameweeks_past_their_ttl_are_still_listed_marked_stale(
    app, client, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, month, day, hour, minute, tzinfo=UTC),
                is_current=id == 2,
                is_next=id == 3,
                finished=finished,
                data_checked=data_checked,
            )
            for id, month, day, hour, minute, finished, data_checked in [
                (4, 9, 5, 10, 45, False, False),
                (2, 8, 22, 10, 0, True, True),
                (1, 8, 15, 17, 30, True, True),
                (3, 8, 29, 12, 15, False, False),
            ]
        )

    def fetched(at):
        with session_factory.begin() as session:
            for name, fetched_at in [
                ("bootstrap-static", at),
                ("fixtures", at + timedelta(minutes=1)),
            ]:
                session.merge(
                    CollectorSnapshot(
                        name=name,
                        fetched_at=fetched_at,
                        expires_at=fetched_at + timedelta(minutes=30),
                        status=CollectorStatus.OK,
                        detail=None,
                    )
                )

    def answer_at(now):
        app.dependency_overrides[current_time] = lambda: now
        return client.get("/api/fpl/gameweeks").json()

    items = [
        {
            "id": id,
            "name": f"Gameweek {id}",
            "deadline_time": deadline_time,
            "finished": finished,
            "data_checked": data_checked,
            "status": status,
        }
        for id, deadline_time, finished, data_checked, status in [
            (1, "2026-08-15T17:30:00Z", True, True, "FINALIZED"),
            (2, "2026-08-22T10:00:00Z", True, True, "FINALIZED"),
            (3, "2026-08-29T12:15:00Z", False, False, "PROVISIONAL"),
            (4, "2026-09-05T10:45:00Z", False, False, "PROVISIONAL"),
        ]
    ]
    second = timedelta(seconds=1)

    # A day before the next deadline the TTL is 30 minutes.
    day_before = datetime(2026, 8, 28, 9, 40, tzinfo=UTC)
    fetched(day_before)
    answers = [
        answer_at(day_before + timedelta(minutes=30)),
        answer_at(day_before + timedelta(minutes=30) + second),
    ]
    # The TTL is 5 minutes from two hours before gameweek 3's deadline, not earlier.
    deadline = datetime(2026, 8, 29, 12, 15, tzinfo=UTC)
    window_start = deadline - timedelta(hours=2)
    fetched(window_start - timedelta(minutes=30))
    answers += [
        answer_at(window_start - second),
        answer_at(window_start),
    ]
    # Fetched a minute before the two hours to the deadline: the TTL is then 5 minutes.
    before_window = datetime(2026, 8, 29, 10, 14, tzinfo=UTC)
    fetched(before_window)
    answers += [
        answer_at(before_window + timedelta(minutes=5)),
        answer_at(before_window + timedelta(minutes=5) + second),
    ]
    # The 5 minutes end at the deadline: the next one is then a week away.
    fetched(deadline - timedelta(minutes=6))
    answers += [
        answer_at(deadline - second),
        answer_at(deadline + second),
    ]

    assert answers == [
        {
            "state": "ok",
            "items": items,
            "fetched_at": fetched_at,
            "stale": stale,
            "note": None,
        }
        for fetched_at, stale in [
            ("2026-08-28T09:40:00Z", False),
            ("2026-08-28T09:40:00Z", True),
            ("2026-08-29T09:45:00Z", False),
            ("2026-08-29T09:45:00Z", True),
            ("2026-08-29T10:14:00Z", False),
            ("2026-08-29T10:14:00Z", True),
            ("2026-08-29T12:09:00Z", True),
            ("2026-08-29T12:09:00Z", False),
        ]
    ]


def test_the_current_and_next_gameweeks_move_when_a_deadline_passes_without_a_sync(
    app, client, session_factory
):
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, month, day, hour, minute, tzinfo=UTC),
                # As the last sync, between the deadlines of 2 and 3, left them.
                is_current=id == 2,
                is_next=id == 3,
                finished=id <= 2,
                data_checked=id == 1,
            )
            for id, month, day, hour, minute in [
                (1, 8, 15, 17, 30),
                (2, 8, 22, 10, 0),
                (3, 8, 29, 12, 15),
                (4, 9, 5, 10, 45),
            ]
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=datetime(2026, 8, 24, 9, 30, tzinfo=UTC),
                expires_at=None,
                status=CollectorStatus.OK,
                detail=None,
            )
        )

    def answer_at(now):
        app.dependency_overrides[current_time] = lambda: now
        items = client.get("/api/fpl/gameweeks/current-and-next").json()["items"]
        return sorted(
            (item["which"], item["id"], item["deadline_time"], item["status"])
            for item in items
        )

    deadline = datetime(2026, 8, 29, 12, 15, tzinfo=UTC)
    second_before = deadline - timedelta(seconds=1)
    answers = [answer_at(second_before)]
    # Finished is not final: the status changes only once the data is checked.
    with session_factory.begin() as session:
        session.get_one(Gameweek, 2).data_checked = True
    answers += [answer_at(second_before), answer_at(deadline)]

    third = ("next", 3, "2026-08-29T12:15:00Z", "PROVISIONAL")
    assert answers == [
        [("current", 2, "2026-08-22T10:00:00Z", "PROVISIONAL"), third],
        [("current", 2, "2026-08-22T10:00:00Z", "FINALIZED"), third],
        [
            ("current", 3, "2026-08-29T12:15:00Z", "PROVISIONAL"),
            ("next", 4, "2026-09-05T10:45:00Z", "PROVISIONAL"),
        ],
    ]


def test_the_current_and_next_gameweeks_are_chosen_by_deadline_not_by_id(
    app, client, session_factory
):
    app.dependency_overrides[current_time] = lambda: datetime(
        2026, 8, 25, 9, 0, tzinfo=UTC
    )
    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, month, day, 10, 0, tzinfo=UTC),
                is_current=False,
                is_next=False,
                finished=False,
                data_checked=False,
            )
            # Rescheduled: on each side of now, the deadlines run against the ids.
            for id, month, day in [(1, 8, 22), (2, 8, 15), (3, 9, 5), (4, 8, 29)]
        )
        session.add(
            CollectorSnapshot(
                name="bootstrap-static",
                fetched_at=datetime(2026, 8, 24, 9, 30, tzinfo=UTC),
                expires_at=None,
                status=CollectorStatus.OK,
                detail=None,
            )
        )
    items = client.get("/api/fpl/gameweeks/current-and-next").json()["items"]
    assert sorted((item["which"], item["id"]) for item in items) == [
        ("current", 1),
        ("next", 4),
    ]


def test_the_current_and_next_gameweeks_say_how_far_the_gameweeks_are_collected(
    app, client, session_factory
):
    def stored(name, fetched_at, status=CollectorStatus.OK):
        with session_factory.begin() as session:
            session.merge(
                CollectorSnapshot(
                    name=name,
                    fetched_at=fetched_at,
                    expires_at=None,
                    status=status,
                    detail=None,
                )
            )

    def answer_at(now):
        app.dependency_overrides[current_time] = lambda: now
        answer = client.get("/api/fpl/gameweeks/current-and-next").json()
        return (
            answer["state"],
            sorted((item["which"], item["id"]) for item in answer["items"]),
            answer["fetched_at"],
            answer["stale"],
            answer["note"],
        )

    def list_note():
        return client.get("/api/fpl/gameweeks").json()["note"]

    minute = timedelta(minutes=1)
    fetched_at = datetime(2026, 8, 20, 9, 0, tzinfo=UTC)
    answers = [answer_at(fetched_at)]
    stored("set-piece-notes", datetime(2026, 8, 19, 9, 0, tzinfo=UTC))
    answers.append(answer_at(fetched_at))

    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, 8, day, 10, 0, tzinfo=UTC),
                is_current=id == 1,
                is_next=id == 2,
                finished=id == 1,
                data_checked=id == 1,
            )
            for id, day in [(1, 15), (2, 22)]
        )
    stored("bootstrap-static", fetched_at)
    answers += [
        answer_at(fetched_at + 20 * minute),
        answer_at(fetched_at + 31 * minute),
    ]
    # Within two hours of gameweek 2's deadline the TTL is 5 minutes.
    refetched_at = datetime(2026, 8, 22, 8, 30, tzinfo=UTC)
    stored("bootstrap-static", refetched_at)
    answers.append(answer_at(refetched_at + 6 * minute))
    stored("bootstrap-static", refetched_at, CollectorStatus.FAILED)
    answers.append(answer_at(refetched_at + minute))
    failed_note = list_note()
    stored("bootstrap-static", refetched_at, CollectorStatus.PAUSED)
    answers.append(answer_at(refetched_at + minute))
    paused_note = list_note()

    items = [("current", 1), ("next", 2)]
    first, second = "2026-08-20T09:00:00Z", "2026-08-22T08:30:00Z"
    assert answers == [
        ("not_synced", [], None, False, None),
        ("not_collected", [], None, False, None),
        ("ok", items, first, False, None),
        ("ok", items, first, True, None),
        ("ok", items, second, True, None),
        ("ok", items, second, False, failed_note),
        ("ok", items, second, False, paused_note),
    ]


def test_gameweeks_note_only_their_own_failed_refresh_and_keep_their_last_good_items(
    app, client, session_factory
):
    fetched_at = datetime(2026, 8, 23, 9, 30, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: fetched_at + timedelta(minutes=1)

    def answer_with(*rows):
        with session_factory.begin() as session:
            session.execute(delete(CollectorSnapshot))
            session.add_all(
                CollectorSnapshot(
                    name=name,
                    fetched_at=at,
                    expires_at=at and at + timedelta(minutes=30),
                    status=status,
                    detail=detail,
                )
                for name, at, status, detail in rows
            )
        return client.get("/api/fpl/gameweeks").json()

    url = "https://fantasy.premierleague.com/api/bootstrap-static/"
    unauthorized = (
        f"Client error '401 Unauthorized' for url '{url}?access_token=s3cr3t' "
        "(Authorization: Bearer t0ken)"
    )
    unavailable = f"Server error '503 Service Unavailable' for url '{url}'"

    def gameweeks(status, detail=None, at=fetched_at):
        return ("bootstrap-static", at, status, detail)

    failed = gameweeks(CollectorStatus.FAILED, unauthorized)
    paused = gameweeks(CollectorStatus.PAUSED, unavailable)
    never_failed = gameweeks(CollectorStatus.FAILED, unauthorized, at=None)
    never_paused = gameweeks(CollectorStatus.PAUSED, unavailable, at=None)
    other_fetched = ("set-piece-notes", fetched_at, CollectorStatus.OK, None)
    other_failed = ("fixtures", None, CollectorStatus.FAILED, "Connection timed out")

    # Before the gameweeks are first fetched there are none to hold.
    answers = [
        answer_with(never_failed),
        answer_with(never_paused),
        answer_with(never_failed, other_fetched),
        answer_with(never_paused, other_fetched),
        # Another collection's failure is not the gameweeks'.
        answer_with(other_failed),
        answer_with(other_failed, other_fetched),
    ]

    with session_factory.begin() as session:
        session.add_all(
            Gameweek(
                id=id,
                name=f"Gameweek {id}",
                deadline_time=datetime(2026, 8, day, 10, 0, tzinfo=UTC),
                is_current=id == 1,
                is_next=id == 2,
                finished=id == 1,
                data_checked=id == 1,
            )
            for id, day in [(1, 22), (2, 29)]
        )

    answers += [
        answer_with(gameweeks(CollectorStatus.OK)),
        answer_with(gameweeks(CollectorStatus.STALE, "Older than its TTL")),
        answer_with(failed),
        answer_with(paused),
        answer_with(gameweeks(CollectorStatus.OK), other_failed),
    ]

    items = [
        {
            "id": id,
            "name": f"Gameweek {id}",
            "deadline_time": deadline_time,
            "finished": finished,
            "data_checked": data_checked,
            "status": status,
        }
        for id, deadline_time, finished, data_checked, status in [
            (1, "2026-08-22T10:00:00Z", True, True, "FINALIZED"),
            (2, "2026-08-29T10:00:00Z", False, False, "PROVISIONAL"),
        ]
    ]
    # The user reads this: it says what failed and holds nothing of the reason.
    failure = "The last refresh from FPL failed."
    never_fetched = [
        {
            "state": state,
            "items": [],
            "fetched_at": None,
            "stale": False,
            "note": note,
        }
        for state, note in [
            ("not_synced", failure),
            ("not_synced", failure),
            ("not_collected", failure),
            ("not_collected", failure),
            ("not_synced", None),
            ("not_collected", None),
        ]
    ]
    once_fetched = [
        {
            "state": "ok",
            "items": items,
            "fetched_at": "2026-08-23T09:30:00Z",
            "stale": False,
            "note": note,
        }
        for note in [None, None, failure, failure, None]
    ]
    assert answers == never_fetched + once_fetched


def test_selecting_a_listed_league_makes_it_the_only_selected_one(app, session_factory):
    listed = [80_000_001, 80_000_002, 80_000_003]
    with session_factory.begin() as session:
        session.add_all(
            League(
                id=id,
                name=name,
                league_type=LeagueType.CLASSIC,
                selected=False,
                member_count=20,
                entry_rank=3,
            )
            # By name, the order differs from the order by id, which is the listed one.
            for id, name in zip(listed, ["Work", "Family", "Pub"], strict=True)
        )
    app.dependency_overrides[get_read_engine] = reversed_read_engine

    every_row = set(Collection)
    # The standings and rival chips are those of the selected league: there are none
    # while no league is selected.
    other_rows = every_row - {Collection.LEAGUE_STANDINGS, Collection.RIVAL_CHIPS}

    def select_over_the_rows(league_id):
        """Select over the rows there can be, and say what is selected and left."""
        with session_factory.begin() as session:
            selected = session.scalar(select(League.id).where(League.selected))
            for name in every_row if selected else other_rows:
                session.merge(
                    CollectorSnapshot(
                        name=name,
                        fetched_at=datetime(2026, 12, 23, 9, 0, tzinfo=UTC),
                        expires_at=None,
                        status=CollectorStatus.OK,
                        detail=None,
                    )
                )
        response = client.put(f"/api/fpl/leagues/{league_id}/selected")
        items = client.get("/api/fpl/leagues").json()["items"]
        with session_factory() as session:
            rows = set(session.scalars(select(CollectorSnapshot.name)))
        return (
            "done" if response.is_success else response.status_code,
            [(item["id"], item["selected"]) for item in items],
            rows,
        )

    def only(selected):
        return [(id, id == selected) for id in listed]

    with TestClient(app) as client:
        first = ("done", only(80_000_002), other_rows)
        assert select_over_the_rows(80_000_002) == first
        # The same again, then another in its place.
        same = ("done", only(80_000_002), every_row)
        assert select_over_the_rows(80_000_002) == same
        other = ("done", only(80_000_003), other_rows)
        assert select_over_the_rows(80_000_003) == other
        # A public league of the entry, which is not in the list.
        assert select_over_the_rows(80_000_017) == (404, only(80_000_003), every_row)

    path = app.openapi()["paths"]["/api/fpl/leagues/{league_id}/selected"]
    assert "404" in path["put"]["responses"]


def test_a_league_id_beyond_what_the_database_can_hold_is_not_listed(app):
    # An unhandled exception is then answered, as a server does it.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.put(f"/api/fpl/leagues/{2**63}/selected")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
