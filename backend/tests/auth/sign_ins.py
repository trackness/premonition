"""Made-up sign-ins, stored and to be imported, for the tests of the FPL sign-in."""

import asyncio
from concurrent.futures import Future

import jwt

from app.auth.models import FplCredential

FPL_API = "https://fantasy.premierleague.com/api/"
# The master key that the stored sign-ins are encrypted under.
KEY = "k" * 32
# FPL's login server, as https://account.premierleague.com/as/.well-known/openid-configuration
# names it: the authority of every sign-in that can be imported.
ISSUER = "https://account.premierleague.com/as"
# Of a stored sign-in. Not FPL's own, so that only the stored authority leads to it.
AUTHORITY = "https://account.premierleague.com/made-up-as"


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


def stored_row(session_factory) -> dict | None:
    """Every column of the stored sign-in, or `None` without one."""
    with session_factory() as session:
        credential = session.get(FplCredential, 1)
        return credential and {
            column.key: getattr(credential, column.key)
            for column in FplCredential.__table__.columns
        }


class WatchedLock(asyncio.Lock):
    """Tells when someone has to wait for it."""

    def __init__(self):
        super().__init__()
        self.waited_for = Future()

    async def acquire(self):
        if self.locked() and not self.waited_for.done():
            self.waited_for.set_result(None)
        return await super().acquire()
