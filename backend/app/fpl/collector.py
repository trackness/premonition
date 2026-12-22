import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial
from hashlib import sha256
from operator import itemgetter
from typing import Any, ClassVar, Protocol

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keep_alive import (
    NotSignedIn,
    SignInExpired,
    get_access_token,
    stored_credential,
    working_sign_in_status,
)
from app.auth.vault import Vault, VaultUnavailable
from app.db import Base
from app.domain.rules.season_2026_27 import Chip, chip_half
from app.fpl.client import FplClient
from app.fpl.freshness import Collection, mark_collected, stored_current_and_next
from app.fpl.models import (
    Fixture,
    Gameweek,
    Player,
    PlayerPoints,
    SetPieceNote,
    SquadSnapshot,
    SquadSource,
    Team,
)
from app.leagues.models import Rival
from app.leagues.selection import (
    Selection,
    connected_entry_id,
    current_selection,
    fetch_entry_leagues,
    store_entry_leagues,
)

MY_TEAM_URL = "https://fantasy.premierleague.com/api/my-team/{entry_id}/"
PUBLIC_PICKS_URL = (
    "https://fantasy.premierleague.com/api/entry/{entry_id}/event/{gameweek_id}/picks/"
)
STANDINGS_URL = (
    "https://fantasy.premierleague.com/api/leagues-classic/{league_id}/standings/"
)
HISTORY_URL = "https://fantasy.premierleague.com/api/entry/{entry_id}/history/"
BOOTSTRAP_STATIC_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
FIXTURES_URL = "https://fantasy.premierleague.com/api/fixtures/"
LIVE_URL = "https://fantasy.premierleague.com/api/event/{gameweek_id}/live/"
SET_PIECE_NOTES_URL = "https://fantasy.premierleague.com/api/team/set-piece-notes/"


class SignalCollector(Protocol):
    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        """Fetch a signal and store it as collected at `now`.

        It is recorded as expiring at `expires_at`. If that is `None` it never expires,
        except the entry's leagues, which then expire as `store_entry_leagues` says.
        """


class _FplCollector:
    """The shared part of the collectors of FPL data.

    A collector that calls `_mark_collected` names its collection in `_collection`.
    """

    _collection: ClassVar[Collection]

    def __init__(self, fpl: FplClient, session_factory: sessionmaker[Session]) -> None:
        self._fpl = fpl
        self._session_factory = session_factory

    def _mark_collected(
        self, session: Session, now: datetime, expires_at: datetime | None
    ) -> None:
        """Mark the collection as `mark_collected` does."""
        mark_collected(session, self._collection, now, expires_at)


class _RowsCollector(_FplCollector):
    """The shared part of the collectors that store one answer of FPL's as rows.

    The `collect` of a collector calls `_collect_from` with the URL to read and what
    makes rows of the decoded answer. Each row is merged: it updates the stored row
    with its primary key, or is added. Stored rows that the answer no longer has are
    kept. A collector whose rows have no key of FPL's, or must go when FPL drops them,
    also overrides `_delete_replaced`, which runs first, in the same transaction.
    """

    async def _collect_from(
        self,
        url: str,
        rows: Callable[[Any], Iterator[Base]],
        now: datetime,
        expires_at: datetime | None,
    ) -> None:
        """Read `url` and store the `rows` of its answer as collected at `now`.

        Any failure is raised, and leaves what is stored as it was.
        """
        data = await self._fpl.read_json(url)
        await run_in_threadpool(self._store, rows(data), now, expires_at)

    def _delete_replaced(self, session: Session) -> None:
        """Delete the stored rows that the new ones replace rather than update."""

    def _store(
        self, rows: Iterator[Base], now: datetime, expires_at: datetime | None
    ) -> None:
        with self._session_factory.begin() as session:
            self._delete_replaced(session)
            for row in rows:
                session.merge(row)
            self._mark_collected(session, now, expires_at)


def _my_team_gameweek(
    session: Session, now: datetime, signed_in: bool
) -> Gameweek | None:
    """The gameweek that the team is read by at `now`, if there is one.

    Signed in, it is the next one, and otherwise the current one.
    """
    return stored_current_and_next(session, now).get("next" if signed_in else "current")


def has_my_team_gameweek(session: Session, now: datetime, vault: Vault) -> bool:
    """Whether the gameweek that `MyTeamCollector` would read the team by is stored.

    The sign-in is judged as it is stored, without a refresh, so that nothing is
    requested.
    """
    status = working_sign_in_status(stored_credential(session), vault)
    return _my_team_gameweek(session, now, status == "SIGNED_IN") is not None


def _optional_time(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


class BootstrapStaticCollector(_RowsCollector):
    """Collects FPL's gameweeks, clubs and players from `bootstrap-static/`."""

    _collection = Collection.BOOTSTRAP_STATIC

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        await self._collect_from(BOOTSTRAP_STATIC_URL, self._rows, now, expires_at)

    def _rows(self, data: dict[str, Any]) -> Iterator[Base]:
        for event in data["events"]:
            yield Gameweek(
                id=event["id"],
                name=event["name"],
                deadline_time=datetime.fromisoformat(event["deadline_time"]),
                is_current=event["is_current"],
                is_next=event["is_next"],
                finished=event["finished"],
                data_checked=event["data_checked"],
            )
        for team in data["teams"]:
            yield Team(id=team["id"], name=team["name"], short_name=team["short_name"])
        for element in data["elements"]:
            yield Player(
                id=element["id"],
                team_id=element["team"],
                position=element["element_type"],
                web_name=element["web_name"],
                now_cost=element["now_cost"],
                status=element["status"],
                news=element["news"],
                news_added=_optional_time(element["news_added"]),
                yellow_cards=element["yellow_cards"],
            )


class FixturesCollector(_RowsCollector):
    """Collects FPL's fixtures from `fixtures/`."""

    _collection = Collection.FIXTURES

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        await self._collect_from(FIXTURES_URL, self._rows, now, expires_at)

    def _rows(self, data: list[dict[str, Any]]) -> Iterator[Base]:
        for fixture in data:
            yield Fixture(
                id=fixture["id"],
                gameweek_id=fixture["event"],
                team_h_id=fixture["team_h"],
                team_a_id=fixture["team_a"],
                kickoff_time=_optional_time(fixture["kickoff_time"]),
                # FPL sends null while a fixture has no kick-off time.
                started=bool(fixture["started"]),
                finished_provisional=fixture["finished_provisional"],
                finished=fixture["finished"],
            )


class LivePointsCollector(_RowsCollector):
    """Collects the players' points in the current gameweek from `event/{gw}/live/`."""

    _collection = Collection.LIVE_POINTS

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        gameweek, player_ids = await run_in_threadpool(self._read_stored, now)
        if gameweek is None:
            return
        await self._collect_from(
            LIVE_URL.format(gameweek_id=gameweek.id),
            partial(self._rows, gameweek.id, player_ids),
            now,
            expires_at,
        )

    def _rows(
        self, gameweek_id: int, player_ids: set[int], data: dict[str, Any]
    ) -> Iterator[Base]:
        for element in data["elements"]:
            # FPL can list a player before `bootstrap-static/` has been collected
            # with him: his points wait until he is stored.
            if element["id"] in player_ids:
                yield PlayerPoints(
                    player_id=element["id"],
                    gameweek_id=gameweek_id,
                    total_points=element["stats"]["total_points"],
                )

    def _read_stored(self, now: datetime) -> tuple[Gameweek | None, set[int]]:
        """The current gameweek at `now`, and the IDs of the stored players."""
        with self._session_factory.begin() as session:
            gameweek = stored_current_and_next(session, now).get("current")
            player_ids = set(session.scalars(select(Player.id)))
        return gameweek, player_ids


class EntryLeaguesCollector(_FplCollector):
    """Collects the private Classic leagues of the connected entry."""

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        entry_id = await run_in_threadpool(self._entry_id)
        if entry_id is None:
            return
        leagues = await fetch_entry_leagues(self._fpl, entry_id)
        await run_in_threadpool(self._store, entry_id, leagues, now, expires_at)

    def _entry_id(self) -> int | None:
        with self._session_factory.begin() as session:
            return connected_entry_id(session)

    def _store(
        self,
        entry_id: int,
        leagues: list[dict[str, Any]],
        now: datetime,
        expires_at: datetime | None,
    ) -> None:
        with self._session_factory.begin() as session:
            # The entry can be disconnected or replaced while FPL answers.
            if connected_entry_id(session) != entry_id:
                return
            # This marks the collection too, as connecting an entry does.
            store_entry_leagues(session, leagues, now, expires_at)


def _squad_picks(picks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What is stored of `picks`, as FPL lists them, in slot order.

    Only `my-team/{id}/` gives the prices.
    """
    return sorted(
        (
            {
                "element": pick["element"],
                "slot": pick["position"],
                **{
                    price: pick[price]
                    for price in ("purchase_price", "selling_price")
                    if price in pick
                },
                "is_captain": pick["is_captain"],
                "is_vice_captain": pick["is_vice_captain"],
            }
            for pick in picks
        ),
        key=itemgetter("slot"),
    )


def _state_hash(picks: list[dict[str, Any]]) -> str:
    """A hash of stored `picks` that differs when the squad has changed."""
    # FPL moves selling prices with the market, without the squad changing.
    hashed = [{k: v for k, v in pick.items() if k != "selling_price"} for pick in picks]
    return sha256(json.dumps(hashed).encode()).hexdigest()


def _active_and_left(
    chips: list[dict[str, Any]],
) -> tuple[Chip | None, dict[str, list[str]]]:
    """The active chip of `chips`, and those left to play in each half of the season.

    `chips` is as `my-team/{id}/` lists them. Chips of an unknown kind are ignored.
    """
    active = None
    left: dict[str, list[str]] = {"1": [], "2": []}
    for chip in chips:
        if chip.get("name") not in Chip:
            continue
        if chip.get("is_pending") or chip.get("status_for_entry") == "active":
            active = Chip(chip["name"])
        elif (
            chip.get("status_for_entry") != "played"
            and "start_event" in chip
            and "stop_event" in chip
        ):
            left[str(chip_half(chip["stop_event"]))].append(chip["name"])
    return active, left


def _my_team_squad(data: dict[str, Any]) -> SquadSnapshot:
    """The squad of an answer of `my-team/{id}/`."""
    transfers = data["transfers"]
    limit = transfers["limit"]
    active_chip, chips_left = _active_and_left(data["chips"])
    return SquadSnapshot(
        bank=transfers["bank"],
        free_transfers=None if limit is None else max(limit - transfers["made"], 0),
        active_chip=active_chip,
        picks=_squad_picks(data["picks"]),
        chips=chips_left,
        source=SquadSource.MY_TEAM,
    )


def _public_squad(data: dict[str, Any]) -> SquadSnapshot:
    """The squad of an answer of `entry/{id}/event/{gw}/picks/`.

    Its bank is of that gameweek's deadline, so it is left unknown.
    """
    chip = data["active_chip"]
    return SquadSnapshot(
        active_chip=Chip(chip) if chip in Chip else None,
        picks=_squad_picks(data["picks"]),
        source=SquadSource.PUBLIC,
    )


def _with_prices_paid(
    session: Session, entry_id: int, picks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """`picks` with what entry `entry_id` paid for those it is known to have had.

    That is in its last squad collected signed in without a Free Hit.
    """
    last = session.scalar(
        select(SquadSnapshot.picks)
        .where(
            SquadSnapshot.entry_id == entry_id,
            SquadSnapshot.source == SquadSource.MY_TEAM,
            SquadSnapshot.active_chip.is_distinct_from(Chip.FREE_HIT),
        )
        .order_by(SquadSnapshot.fetched_at.desc())
    )
    paid = {pick["element"]: pick.get("purchase_price") for pick in last or []}
    return [
        pick | {"purchase_price": price}
        if (price := paid.get(pick["element"]))
        else pick
        for pick in picks
    ]


class MyTeamCollector(_FplCollector):
    """Collects the connected entry's squad.

    With a working sign-in it is the pending squad of the next gameweek, from
    `my-team/{id}/`. Without one it is the public picks of the current gameweek.
    With an active Free Hit it also holds the squad that returns afterwards.
    """

    _collection = Collection.MY_TEAM

    def __init__(
        self,
        fpl: FplClient,
        session_factory: sessionmaker[Session],
        vault: Vault,
        lock: asyncio.Lock,
    ) -> None:
        super().__init__(fpl, session_factory)
        self._vault = vault
        self._lock = lock

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        try:
            token = await get_access_token(
                self._fpl, self._session_factory, self._vault, self._lock, now
            )
        except NotSignedIn, SignInExpired, VaultUnavailable:
            token = None
        # Read after the token: the sign-in can be removed while it is fetched.
        entry_id, gameweek = await run_in_threadpool(
            self._read_stored, now, token is not None
        )
        if entry_id is None or gameweek is None:
            return
        if token is None:
            squad = await self._read_public_squad(entry_id, gameweek.id)
        else:
            data = await self._fpl.read_json(
                MY_TEAM_URL.format(entry_id=entry_id),
                {"X-Api-Authorization": f"Bearer {token}"},
            )
            squad = _my_team_squad(data)
        if squad is not None:
            squad.entry_id = entry_id
            squad.gameweek_id = gameweek.id
            squad.fetched_at = now
            squad.state_hash = _state_hash(squad.picks)
            if squad.active_chip == Chip.FREE_HIT:
                # The squad of the gameweek before returns after the Free Hit.
                squad.pre_fh_picks = await self._read_public_picks(
                    entry_id, gameweek.id - 1
                )
        await run_in_threadpool(self._store, entry_id, squad, now, expires_at)

    async def _read_public_squad(
        self, entry_id: int, gameweek_id: int
    ) -> SquadSnapshot | None:
        """The public squad of `entry_id` in gameweek `gameweek_id`.

        `None` if the entry joined after that gameweek's deadline.
        """
        data = await self._fpl.read_json_if_any(
            PUBLIC_PICKS_URL.format(entry_id=entry_id, gameweek_id=gameweek_id)
        )
        if data is not None:
            return _public_squad(data)
        entry = await self._fpl.read_entry(entry_id)
        if entry["started_event"] <= gameweek_id:
            raise LookupError(f"no picks of entry {entry_id} in gameweek {gameweek_id}")
        return None

    async def _read_public_picks(
        self, entry_id: int, gameweek_id: int
    ) -> list[dict[str, Any]]:
        """What is stored of the public picks of `entry_id` in gameweek `gameweek_id`."""
        url = PUBLIC_PICKS_URL.format(entry_id=entry_id, gameweek_id=gameweek_id)
        data = await self._fpl.read_json(url)
        return _squad_picks(data["picks"])

    def _read_stored(
        self, now: datetime, signed_in: bool
    ) -> tuple[int | None, Gameweek | None]:
        """The connected entry, and the gameweek that its team is read by at `now`."""
        with self._session_factory.begin() as session:
            entry_id = connected_entry_id(session)
            return entry_id, _my_team_gameweek(session, now, signed_in)

    def _store(
        self,
        entry_id: int,
        squad: SquadSnapshot | None,
        now: datetime,
        expires_at: datetime | None,
    ) -> None:
        """Mark the team as collected, and store `squad` if there is one.

        Without one, the last squad that was stored stays.
        """
        with self._session_factory.begin() as session:
            # The entry can be disconnected or replaced while FPL answers.
            if connected_entry_id(session) != entry_id:
                return
            self._mark_collected(session, now, expires_at)
            if squad is None:
                return
            if squad.pre_fh_picks is not None:
                squad.pre_fh_picks = _with_prices_paid(
                    session, entry_id, squad.pre_fh_picks
                )
            session.add(squad)


def _results_from_entry(entry: dict[str, Any], league_id: int) -> list[dict[str, Any]]:
    """What `entry`, an answer of `entry/{id}/`, says of its place in `league_id`.

    It is in the form of a result of the standings, and left out without a rank.
    """
    return [
        {
            "entry": entry["id"],
            "player_name": (
                f"{entry['player_first_name']} {entry['player_last_name']}"
            ),
            "entry_name": entry["name"],
            "rank": league["entry_rank"],
            # Phase 1 is the whole of the league's season.
            "total": next(
                phase["total"]
                for phase in league["active_phases"]
                if phase["phase"] == 1
            )
            or 0,
            "event_total": entry["summary_event_points"] or 0,
        }
        for league in entry["leagues"]["classic"]
        if league["id"] == league_id and league["entry_rank"]
    ]


class LeagueStandingsCollector(_FplCollector):
    """Collects the top of the selected league, and the user's own entry, as rivals."""

    _collection = Collection.LEAGUE_STANDINGS

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        selection = await run_in_threadpool(self._read_selection)
        entry_id, league_id = selection
        if league_id is None:
            return
        data = await self._fpl.read_json_if_any(
            STANDINGS_URL.format(league_id=league_id)
        )
        # The first page of the standings. A league that was deleted has none.
        results = [] if data is None else data["standings"]["results"][:50]
        if entry_id is not None and entry_id not in [r["entry"] for r in results]:
            entry = await self._fpl.read_entry(entry_id)
            results += _results_from_entry(entry, league_id)
        await run_in_threadpool(self._store, selection, results, now, expires_at)

    def _read_selection(self) -> Selection:
        with self._session_factory.begin() as session:
            return current_selection(session)

    def _store(
        self,
        selection: Selection,
        results: list[dict[str, Any]],
        now: datetime,
        expires_at: datetime | None,
    ) -> None:
        with self._session_factory.begin() as session:
            # Another league can be selected, or another entry connected, while FPL
            # answers.
            if current_selection(session) != selection:
                return
            league_id = selection.league_id
            of_league = Rival.league_id == league_id
            listed = [result["entry"] for result in results]
            session.execute(
                delete(Rival).where(of_league, Rival.entry_id.not_in(listed))
            )
            stored = {
                rival.entry_id: rival
                for rival in session.scalars(select(Rival).where(of_league))
            }
            for result in results:
                rival = stored.get(result["entry"]) or Rival(
                    league_id=league_id,
                    entry_id=result["entry"],
                    pinned=False,
                    chips_used=[],
                )
                rival.player_name = result["player_name"]
                rival.entry_name = result["entry_name"]
                rival.rank = result["rank"]
                rival.total = result["total"]
                rival.event_total = result["event_total"]
                rival.fetched_at = now
                session.add(rival)
            self._mark_collected(session, now, expires_at)


class RivalChipsCollector(_FplCollector):
    """Collects the chips that the rivals of the selected league have played."""

    _collection = Collection.RIVAL_CHIPS

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        selection, entry_ids = await run_in_threadpool(self._read_rivals)
        # Each history is stored as it arrives, so that a later failure keeps it. The
        # last one completes the collection: without rivals, nothing is marked.
        for entry_id in entry_ids:
            data = await self._fpl.read_json_if_any(
                HISTORY_URL.format(entry_id=entry_id)
            )
            chips = (
                None
                if data is None
                else [
                    {"name": chip["name"], "event": chip["event"]}
                    for chip in data["chips"]
                ]
            )
            completed_at = now if entry_id == entry_ids[-1] else None
            if not await run_in_threadpool(
                self._store_chips, selection, entry_id, chips, completed_at, expires_at
            ):
                return

    def _read_rivals(self) -> tuple[Selection, list[int]]:
        """The selection, and the entries of the selected league's rivals."""
        with self._session_factory.begin() as session:
            selection = current_selection(session)
            query = select(Rival.entry_id).where(Rival.league_id == selection.league_id)
            return selection, list(session.scalars(query))

    def _store_chips(
        self,
        selection: Selection,
        entry_id: int,
        chips: list[dict[str, Any]] | None,
        completed_at: datetime | None,
        expires_at: datetime | None,
    ) -> bool:
        """Store a rival's chips, unless `selection` no longer holds.

        `chips` is `None` for a rival FPL has no history of: those stored are kept.
        If they complete the collection, also mark it as collected at `completed_at`,
        to expire at `expires_at`. Return whether `selection` still holds.
        """
        with self._session_factory.begin() as session:
            # Another league can be selected, or another entry connected, while FPL
            # answers.
            if current_selection(session) != selection:
                return False
            if chips is not None:
                # A rival removed meanwhile matches no row.
                session.execute(
                    update(Rival)
                    .where(
                        Rival.league_id == selection.league_id,
                        Rival.entry_id == entry_id,
                    )
                    .values(chips_used=chips)
                )
            if completed_at is not None:
                self._mark_collected(session, completed_at, expires_at)
        return True


class SetPieceNotesCollector(_RowsCollector):
    """Collects the clubs' set-piece notes from `team/set-piece-notes/`."""

    _collection = Collection.SET_PIECE_NOTES

    async def collect(self, now: datetime, expires_at: datetime | None = None) -> None:
        await self._collect_from(SET_PIECE_NOTES_URL, self._rows, now, expires_at)

    def _rows(self, data: dict[str, Any]) -> Iterator[Base]:
        for team in data["teams"]:
            for note in team["notes"]:
                yield SetPieceNote(
                    team_id=team["id"],
                    info_message=note["info_message"],
                    source_link=note["source_link"],
                    external_link=note["external_link"],
                )

    def _delete_replaced(self, session: Session) -> None:
        # A note has no ID of FPL's to update it by.
        session.execute(delete(SetPieceNote))
