from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import cast

import httpx2
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.models import FplCredential
from app.auth.vault import Vault
from app.fpl.client import FplClient

# How long before it expires an access token is due for a refresh.
DUE_BEFORE_EXPIRY = timedelta(minutes=10)


class SignInExpired(Exception):
    """The stored sign-in has lapsed: the refresh token is no longer accepted."""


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
    try:
        if (
            response.status_code == 400
            and TokenRefusal.model_validate_json(response.content).error
            == "invalid_grant"
        ):
            return None
        return TokenAnswer.model_validate_json(response.content)
    except ValidationError as error:
        raise httpx2.DecodingError("the token answer failed validation") from error


@contextmanager
def _updating_credential(
    session_factory: sessionmaker[Session], now: datetime
) -> Generator[FplCredential]:
    """The stored credential, to change in one transaction that dates the update."""
    with session_factory.begin() as session:
        credential = session.get_one(FplCredential, 1)
        yield credential
        credential.updated_at = now


async def refresh_if_due(
    fpl: FplClient,
    session_factory: sessionmaker[Session],
    vault: Vault,
    now: datetime,
) -> datetime:
    """Rotate the stored tokens if the access token is due, and return its expiry."""

    def read() -> FplCredential:
        with session_factory.begin() as session:
            return session.get_one(FplCredential, 1)

    credential = await run_in_threadpool(read)
    # A connected credential has its tokens, their expiry and where to renew them.
    expires_at = cast(datetime, credential.expires_at)
    if now < expires_at - DUE_BEFORE_EXPIRY:
        return expires_at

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

    def lapse() -> None:
        with _updating_credential(session_factory, now) as stored:
            stored.lapsed_at = now

    if answer is None:
        await run_in_threadpool(lapse)
        raise SignInExpired
    new_expires_at = now + timedelta(seconds=answer.expires_in)

    def store() -> None:
        with _updating_credential(session_factory, now) as stored:
            stored.access_token = vault.encrypt(answer.access_token)
            if answer.refresh_token is not None:
                stored.refresh_token = vault.encrypt(answer.refresh_token)
            stored.expires_at = new_expires_at

    await run_in_threadpool(store)
    return new_expires_at
