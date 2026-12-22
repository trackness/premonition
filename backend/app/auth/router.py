import re
from datetime import UTC, datetime
from typing import Annotated, Any, Self

import httpx2
import jwt
from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    model_validator,
)
from pydantic_core import PydanticCustomError
from sqlalchemy import select

from app.auth.connection import (
    AnotherEntryConnected,
    SignInRefused,
    connect_public_entry,
    connect_signed_in_entry,
    disconnect,
)
from app.auth.keep_alive import (
    NotSignedIn,
    RefreshLockDep,
    SignInExpired,
    SignInStatus,
    get_access_token,
    sign_in_status,
    stored_credential,
    working_sign_in_status,
)
from app.auth.models import FplCredential, VaultKey
from app.auth.vault import Vault, VaultDep, VaultStatus, VaultUnavailable
from app.db import ReadSessionDep, SessionFactoryDep
from app.fpl.client import FplClientDep
from app.fpl.freshness import NowDep
from app.problems import error_responses

router = APIRouter(prefix="/api/auth", tags=["auth"])

# The authority of FPL's sign-ins. The refresh token of another one could never be
# redeemed, and would be sent to a stranger.
LOGIN_SERVER = "https://account.premierleague.com/as"


class AuthStatus(BaseModel):
    vault_status: VaultStatus
    key_fingerprint: str | None
    entry_id: int | None
    sign_in_status: SignInStatus
    lapsed_at: AwareDatetime | None


@router.get("/status")
def auth_status(vault: VaultDep, session: ReadSessionDep) -> AuthStatus:
    credential = stored_credential(session)
    return AuthStatus(
        vault_status=vault.status,
        # The stored one: on a mismatch it names the key the data is encrypted under.
        key_fingerprint=session.scalar(select(VaultKey.key_fingerprint)),
        entry_id=credential.entry_id,
        sign_in_status=working_sign_in_status(credential, vault),
        lapsed_at=credential.lapsed_at,
    )


class Refreshed(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    expires_at: AwareDatetime


def _claims(token: str) -> dict[str, Any]:
    """What a token says of itself. Unverified: `me/` is what verifies the identity."""
    return jwt.decode(token, options={"verify_signature": False})


def _require_user_jwt(token: str) -> str:
    try:
        # A token that decodes is base64url and dots, so it can be sent as a header.
        claims = _claims(token)
    except jwt.InvalidTokenError:
        # PyJWT's message can quote the token.
        # A `ValueError`'s message would be prefixed with "Value error, ".
        raise PydanticCustomError(
            "jwt", "The access token is not a JSON Web Token (JWT)."
        ) from None
    # One string or a list of them (RFC 7519 §4.1.3).
    audience = claims.get("aud", [])
    # A token issued to its own audience is a client's, with no user signed in.
    if claims.get("sub") in (audience if isinstance(audience, list) else [audience]):
        raise PydanticCustomError(
            "client_token", "The access token does not belong to a signed-in user."
        )
    return token


class StoredUser(BaseModel):
    access_token: Annotated[str, AfterValidator(_require_user_jwt)]
    # What a login server can issue (RFC 6749, appendix A.17).
    refresh_token: str = Field(pattern=r"^[\x20-\x7E]+$")
    # `datetime` ends at both years, and the expiry is stored in UTC and counted back from.
    expires_at: AwareDatetime = Field(
        gt=datetime(1970, 1, 1, tzinfo=UTC), lt=datetime(9999, 1, 1, tzinfo=UTC)
    )

    @model_validator(mode="after")
    def _expire_with_the_token(self) -> Self:
        # `expires_at` is reckoned by the browser's clock, which can be fast. A token
        # that outlived its own expiry would not be refreshed in time.
        own = _claims(self.access_token).get("exp")
        if isinstance(own, int | float) and own < self.expires_at.timestamp():
            self.expires_at = datetime.fromtimestamp(max(own, 0), UTC)
        return self


class BrowserSignIn(BaseModel):
    """A signed-in user as `oidc-client-ts` keeps it in the browser's storage."""

    # `oidc.user:<authority>:<client_id>`
    key: str = Field(pattern=rf"^oidc\.user:{re.escape(LOGIN_SERVER)}:[^:/]+$")
    value: StoredUser


class Connection(BaseModel):
    entry_id: int | None
    sign_in_status: SignInStatus


def _connection(credential: FplCredential, vault: Vault) -> Connection:
    return Connection(
        entry_id=credential.entry_id,
        sign_in_status=working_sign_in_status(credential, vault),
    )


@router.post("/import", responses=error_responses(409, 422, 502, 503, 504))
async def import_sign_in(
    sign_in: BrowserSignIn,
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    vault: VaultDep,
    lock: RefreshLockDep,
    now: NowDep,
) -> Connection:
    # Checked here, not in a dependency: an invalid body is still a 422.
    if vault.status is not VaultStatus.READY:
        raise HTTPException(503)
    # The authority is a URL, with colons of its own.
    authority, client_id = sign_in.key.removeprefix("oidc.user:").rsplit(":", 1)
    try:
        credential = await connect_signed_in_entry(
            fpl,
            session_factory,
            vault,
            lock,
            now,
            authority=authority,
            client_id=client_id,
            access_token=sign_in.value.access_token,
            refresh_token=sign_in.value.refresh_token,
            expires_at=sign_in.value.expires_at,
        )
    except SignInRefused:
        raise HTTPException(409, "SIGN_IN_REFUSED") from None
    except AnotherEntryConnected:
        raise HTTPException(409, "ANOTHER_ENTRY_CONNECTED") from None
    return _connection(credential, vault)


class PublicEntry(BaseModel):
    entry_id: PositiveInt


@router.post("/connect", responses=error_responses(404, 409, 422, 502, 503, 504))
async def connect_entry(
    entry: PublicEntry,
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    vault: VaultDep,
    lock: RefreshLockDep,
    now: NowDep,
) -> Connection:
    try:
        credential = await connect_public_entry(
            fpl, session_factory, lock, now, entry.entry_id
        )
    except httpx2.HTTPStatusError as error:
        if error.response.status_code != 404:
            raise
        raise HTTPException(404, "ENTRY_NOT_FOUND") from None
    except AnotherEntryConnected:
        raise HTTPException(409, "ANOTHER_ENTRY_CONNECTED") from None
    return _connection(credential, vault)


@router.post("/disconnect", status_code=204)
async def disconnect_entry(
    session_factory: SessionFactoryDep, lock: RefreshLockDep
) -> None:
    await disconnect(session_factory, lock)


@router.post("/refresh", responses=error_responses(409, 502, 503, 504))
async def refresh_tokens(
    fpl: FplClientDep,
    session_factory: SessionFactoryDep,
    vault: VaultDep,
    lock: RefreshLockDep,
    now: NowDep,
) -> Refreshed:
    def read() -> Refreshed:
        with session_factory.begin() as session:
            credential = stored_credential(session)
        # A disconnect may have run since the refresh.
        if sign_in_status(credential) == "NOT_SIGNED_IN":
            raise NotSignedIn
        return Refreshed.model_validate(credential)

    try:
        await get_access_token(fpl, session_factory, vault, lock, now)
        return await run_in_threadpool(read)
    except SignInExpired:
        raise HTTPException(409, "SIGN_IN_EXPIRED") from None
    except NotSignedIn:
        raise HTTPException(409, "NOT_SIGNED_IN") from None
    except VaultUnavailable:
        raise HTTPException(503) from None
