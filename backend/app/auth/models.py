from datetime import datetime

from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class VaultKey(Base):
    __tablename__ = "vault_key"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    key_fingerprint: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime]


class FplCredential(Base):
    __tablename__ = "fpl_credential"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int | None]
    oidc_authority: Mapped[str | None]
    oidc_client_id: Mapped[str | None]
    # Fernet tokens.
    access_token: Mapped[bytes | None]
    refresh_token: Mapped[bytes | None]
    expires_at: Mapped[datetime | None]
    updated_at: Mapped[datetime]
    lapsed_at: Mapped[datetime | None]
    # The selected league the entry has left.
    cleared_league_name: Mapped[str | None]
