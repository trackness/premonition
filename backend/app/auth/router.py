from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import select

from app.auth.keep_alive import SignInExpired, refresh_if_due
from app.auth.models import FplCredential, VaultKey
from app.auth.vault import VaultDep, VaultStatus
from app.db import ReadSessionDep, SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.router import NowDep
from app.problems import error_responses

router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthStatus(BaseModel):
    vault_status: VaultStatus
    key_fingerprint: str | None
    entry_id: int | None
    sign_in_status: Literal["NOT_SIGNED_IN", "SIGNED_IN", "EXPIRED"]
    lapsed_at: AwareDatetime | None


@router.get("/status")
def auth_status(vault: VaultDep, session: ReadSessionDep) -> AuthStatus:
    access_token = session.scalar(select(FplCredential.access_token))
    lapsed_at = session.scalar(select(FplCredential.lapsed_at))
    return AuthStatus(
        vault_status=vault.status,
        # The stored one: on a mismatch it names the key the data is encrypted under.
        key_fingerprint=session.scalar(select(VaultKey.key_fingerprint)),
        entry_id=session.scalar(select(FplCredential.entry_id)),
        sign_in_status="EXPIRED"
        if lapsed_at
        else "SIGNED_IN"
        if access_token
        else "NOT_SIGNED_IN",
        lapsed_at=lapsed_at,
    )


class Refreshed(BaseModel):
    expires_at: AwareDatetime


@router.post("/refresh", responses=error_responses(409, 502, 503, 504))
async def refresh_tokens(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    vault: VaultDep,
    now: NowDep,
) -> Refreshed:
    if vault.status is not VaultStatus.READY:
        raise HTTPException(503)
    try:
        expires_at = await refresh_if_due(fpl, session_factory, vault, now)
    except SignInExpired:
        raise HTTPException(409, "SIGN_IN_EXPIRED") from None
    return Refreshed(expires_at=expires_at)
