import asyncio
from datetime import datetime
from typing import Any

import httpx2
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from app.auth.keep_alive import sign_in_status, stored_credential
from app.auth.models import FplCredential
from app.auth.vault import Vault
from app.fpl.client import FplClient
from app.fpl.freshness import Collection
from app.fpl.leagues import (
    SELECTED_LEAGUE_COLLECTIONS,
    fetch_entry_leagues,
    store_entry_leagues,
)
from app.fpl.models import League, SquadSnapshot
from app.sync.models import CollectorSnapshot

ME_URL = "https://fantasy.premierleague.com/api/me/"


class SignInRefused(Exception):
    """FPL does not confirm a user for the access token."""


class AnotherEntryConnected(Exception):
    """The stored sign-in is that of a different entry."""


class Player(BaseModel):
    entry: int | None


class Me(BaseModel):
    # A validation error would otherwise show what FPL says about the user.
    model_config = ConfigDict(hide_input_in_errors=True)

    player: Player | None


async def _confirmed_entry(fpl: FplClient, access_token: str) -> int:
    """The entry FPL says holds an access token.

    Raises `SignInRefused` if FPL does not confirm a user for it.
    """
    response = await fpl.get_with_retries(
        ME_URL,
        headers={"X-Api-Authorization": f"Bearer {access_token}"},
    )
    if response.status_code in (401, 403):
        raise SignInRefused
    # Any other error status is FPL's failure.
    response.raise_for_status()
    try:
        player = Me.model_validate_json(response.content).player
    except ValidationError as error:
        raise httpx2.DecodingError("the me answer failed validation") from error
    if player is None or player.entry is None:
        raise SignInRefused
    return player.entry


async def _store_connection(
    session_factory: sessionmaker[Session],
    lock: asyncio.Lock,
    now: datetime,
    leagues: list[dict[str, Any]],
    replacement: FplCredential,
) -> FplCredential:
    """Store a connected entry's credential and leagues in one transaction.

    If the stored entry is another, what is kept for it is dropped. Raises
    `AnotherEntryConnected` instead if its sign-in is stored.
    """

    def store() -> FplCredential:
        with session_factory.begin() as session:
            stored = stored_credential(session)
            if stored.entry_id != replacement.entry_id:
                # An entry connected by its public ID only has no sign-in to protect.
                if (
                    sign_in_status(stored) != "NOT_SIGNED_IN"
                    and stored.entry_id is not None
                ):
                    raise AnotherEntryConnected
                _forget_previous_entry(session, stored)
            credential = session.merge(replacement)
            store_entry_leagues(session, leagues, now)
            return credential

    # A refresh in flight would otherwise store its outcome over this connection.
    async with lock:
        return await run_in_threadpool(store)


def _forget_previous_entry(session: Session, stored: FplCredential) -> None:
    """Drop what is kept for the stored entry: none of it applies to another."""
    # The rivals go with their leagues.
    session.execute(delete(League))
    session.execute(
        delete(CollectorSnapshot).where(
            CollectorSnapshot.name.in_(
                (Collection.MY_TEAM, *SELECTED_LEAGUE_COLLECTIONS)
            )
        )
    )
    stored.cleared_league_name = None


async def connect(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    vault: Vault,
    lock: asyncio.Lock,
    now: datetime,
    authority: str,
    client_id: str,
    access_token: str,
    refresh_token: str,
    expires_at: datetime,
) -> FplCredential:
    """Store a sign-in as that of the entry FPL says holds its access token.

    Raises `SignInRefused` if FPL does not confirm a user for it, and
    `AnotherEntryConnected` if a different entry's sign-in is stored.
    """
    entry_id = await _confirmed_entry(fpl, access_token)
    leagues = await fetch_entry_leagues(fpl, entry_id)

    signed_in = FplCredential(
        id=1,
        entry_id=entry_id,
        oidc_authority=authority,
        oidc_client_id=client_id,
        access_token=vault.encrypt(access_token),
        refresh_token=vault.encrypt(refresh_token),
        expires_at=expires_at,
        updated_at=now,
        lapsed_at=None,
    )
    return await _store_connection(session_factory, lock, now, leagues, signed_in)


async def connect_public_entry(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    lock: asyncio.Lock,
    now: datetime,
    entry_id: int,
) -> FplCredential:
    """Connect an entry by its public ID, which needs no sign-in.

    Raises `AnotherEntryConnected` if a different entry's sign-in is stored.
    """
    leagues = await fetch_entry_leagues(fpl, entry_id)
    public = FplCredential(id=1, entry_id=entry_id, updated_at=now)
    return await _store_connection(session_factory, lock, now, leagues, public)


async def disconnect(
    session_factory: sessionmaker[Session], lock: asyncio.Lock
) -> None:
    """Remove the connected entry, its sign-in and what was collected for it."""

    def remove() -> None:
        with session_factory.begin() as session:
            _forget_previous_entry(session, stored_credential(session))
            # These stay when another entry connects.
            session.execute(delete(SquadSnapshot))
            session.execute(
                delete(CollectorSnapshot).where(
                    CollectorSnapshot.name == Collection.ENTRY_LEAGUES
                )
            )
            session.execute(delete(FplCredential))

    # A refresh in flight stores its outcome on the credential.
    async with lock:
        await run_in_threadpool(remove)
