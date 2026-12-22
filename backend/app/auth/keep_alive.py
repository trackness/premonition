import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Annotated, Literal, cast

import httpx2
import structlog
from fastapi import Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.models import FplCredential
from app.auth.vault import Vault, VaultStatus, VaultUnavailable
from app.fpl.client import FplClient
from app.http_client import FplGameUpdating

logger = structlog.get_logger(__name__)

# How long before it expires an access token is due for a refresh.
DUE_BEFORE_EXPIRY = timedelta(minutes=10)


class SignInExpired(Exception):
    """The stored sign-in has lapsed: the refresh token is no longer accepted."""


class NotSignedIn(Exception):
    """No sign-in is stored."""


SignInStatus = Literal["NOT_SIGNED_IN", "SIGNED_IN", "EXPIRED"]


def stored_credential(session: Session) -> FplCredential:
    """The stored credential, or an empty one if none is stored."""
    return session.get(FplCredential, 1) or FplCredential()


def sign_in_status(credential: FplCredential) -> SignInStatus:
    """The status of a sign-in as it is stored, whether or not the vault can decrypt it."""
    if credential.lapsed_at:
        return "EXPIRED"
    return "SIGNED_IN" if credential.access_token else "NOT_SIGNED_IN"


def working_sign_in_status(credential: FplCredential, vault: Vault) -> SignInStatus:
    """The status of a sign-in, where one that `vault` cannot decrypt counts as none."""
    status = sign_in_status(credential)
    if status == "SIGNED_IN" and vault.status is not VaultStatus.READY:
        return "NOT_SIGNED_IN"
    return status


class TokenEndpointBody(BaseModel):
    # A validation error would otherwise show the tokens.
    model_config = ConfigDict(hide_input_in_errors=True)


class TokenRefusal(TokenEndpointBody):
    error: str


class TokenAnswer(TokenEndpointBody):
    access_token: str
    # Optional (RFC 6749 §5.1): without a new one, the old one stays in use.
    refresh_token: str | None = None
    expires_in: int


def _token_answer(response: httpx2.Response) -> TokenAnswer | None:
    """The new tokens, or `None` if the refresh token is no longer accepted."""
    if response.status_code == 400:
        # A body that is no refusal leaves an error status like any other.
        with suppress(ValidationError):
            refusal = TokenRefusal.model_validate_json(response.content)
            if refusal.error == "invalid_grant":
                return None
    response.raise_for_status()
    try:
        return TokenAnswer.model_validate_json(response.content)
    except ValidationError as error:
        raise httpx2.DecodingError("the token answer failed validation") from error


async def get_refresh_lock() -> AsyncIterator[asyncio.Lock]:
    yield asyncio.Lock()


# A refresh token is good for one use, so whatever redeems or replaces it holds this.
RefreshLockDep = Annotated[asyncio.Lock, Depends(get_refresh_lock, scope="lifespan")]


def _is_due(credential: FplCredential, now: datetime) -> bool:
    # A connected credential has its tokens, their expiry and where to renew them.
    return now >= cast(datetime, credential.expires_at) - DUE_BEFORE_EXPIRY


async def _redeem(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    vault: Vault,
    now: datetime,
    credential: FplCredential,
) -> str:
    """Redeem the refresh token, store the outcome and return the new access token."""
    response = await fpl.request(
        "POST",
        f"{credential.oidc_authority}/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": vault.decrypt(cast(bytes, credential.refresh_token)),
            "client_id": cast(str, credential.oidc_client_id),
        },
    )
    answer = _token_answer(response)

    def store() -> None:
        with session_factory.begin() as session:
            stored = session.get_one(FplCredential, 1)
            stored.updated_at = now
            if answer is None:
                stored.lapsed_at = now
                return
            stored.access_token = vault.encrypt(answer.access_token)
            if answer.refresh_token is not None:
                stored.refresh_token = vault.encrypt(answer.refresh_token)
            stored.expires_at = now + timedelta(seconds=answer.expires_in)

    await run_in_threadpool(store)
    if answer is None:
        raise SignInExpired
    return answer.access_token


async def get_access_token(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    vault: Vault,
    lock: asyncio.Lock,
    now: datetime,
) -> str:
    """A valid access token, refreshed first if it is due.

    Raises `NotSignedIn`, `SignInExpired` or `VaultUnavailable` if there is none, and
    `httpx2.HTTPError` or `FplGameUpdating` if the refresh fails: a later call tries again.
    """

    def read() -> FplCredential:
        with session_factory.begin() as session:
            credential = stored_credential(session)
        match sign_in_status(credential):
            case "NOT_SIGNED_IN":
                raise NotSignedIn
            case "EXPIRED":
                raise SignInExpired
        return credential

    credential = await run_in_threadpool(read)
    if _is_due(credential, now):
        async with lock:
            # Another refresh may have finished while this one waited.
            credential = await run_in_threadpool(read)
            if _is_due(credential, now):
                return await _redeem(fpl, session_factory, vault, now, credential)
    return vault.decrypt(cast(bytes, credential.access_token))


async def keep_signed_in(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    vault: Vault,
    lock: asyncio.Lock,
    clock: Callable[[], datetime],
) -> None:
    """The job that refreshes the access token when it comes due."""
    # Without a working sign-in there is nothing to keep.
    with suppress(NotSignedIn, SignInExpired, VaultUnavailable):
        try:
            await get_access_token(fpl, session_factory, vault, lock, clock())
        except (httpx2.HTTPError, FplGameUpdating) as error:
            # The type only: an error's message could repeat what FPL sent.
            logger.warning("sign-in refresh failed", error_type=type(error).__name__)
