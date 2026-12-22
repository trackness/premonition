import asyncio
from datetime import datetime

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.auth.models import FplCredential
from app.auth.vault import Vault
from app.fpl.client import FplClient

ME_URL = "https://fantasy.premierleague.com/api/me/"


class Player(BaseModel):
    entry: int


class Me(BaseModel):
    player: Player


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
    """Store a sign-in as that of the entry FPL says holds its access token."""
    response = await fpl.get_with_retries(
        ME_URL,
        headers={"X-Api-Authorization": f"Bearer {access_token}"},
    )
    entry_id = Me.model_validate_json(response.content).player.entry

    def store() -> FplCredential:
        with session_factory.begin() as session:
            return session.merge(
                FplCredential(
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
            )

    # A refresh in flight would otherwise store its outcome over this sign-in.
    async with lock:
        return await run_in_threadpool(store)
