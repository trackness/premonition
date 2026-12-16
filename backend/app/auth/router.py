from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.auth.models import FplCredential
from app.auth.vault import VaultDep, VaultStatus
from app.db import ReadSessionDep

router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthStatus(BaseModel):
    vault_status: VaultStatus
    key_fingerprint: str | None
    entry_id: int | None


@router.get("/status")
def auth_status(vault: VaultDep, session: ReadSessionDep) -> AuthStatus:
    return AuthStatus(
        vault_status=vault.status,
        key_fingerprint=vault.fingerprint,
        entry_id=session.scalar(select(FplCredential.entry_id)),
    )
