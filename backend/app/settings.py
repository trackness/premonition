import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class Settings(BaseSettings):
    # A rejected value can be a secret, and the error reaches the logs.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    database_path: Path = Path("data/app.db")
    log_level: str = "INFO"
    shutdown_cleanup_timeout: int = Field(15, ge=0)
    static_dir: Path | None = None
    # Comma-separated, newest first: the first key encrypts, every key decrypts.
    premonition_master_key: SecretStr | None = None

    @field_validator("database_path", "static_dir", mode="before")
    @classmethod
    def reject_empty_path(cls, value: object) -> object:
        # Path("") is Path("."), the working directory, not a database file or a build directory.
        if value == "":
            raise ValueError("must not be empty")
        return value

    @field_validator("premonition_master_key", mode="before")
    @classmethod
    def empty_master_key_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("premonition_master_key")
    @classmethod
    def long_master_keys(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and any(
            len(key.strip()) < 32 for key in value.get_secret_value().split(",")
        ):
            raise ValueError("each master key needs at least 32 characters")
        return value

    def master_keys(self) -> list[str]:
        """The master keys, newest first."""
        if self.premonition_master_key is None:
            return []
        return [
            key.strip()
            for key in self.premonition_master_key.get_secret_value().split(",")
        ]

    @field_validator("log_level")
    @classmethod
    def known_log_level(cls, value: str) -> str:
        # configure_logging upper-cases the level before handing it to logging.
        if value.upper() not in logging.getLevelNamesMapping():
            raise ValueError(f"must be one of {sorted(logging.getLevelNamesMapping())}")
        return value


@lru_cache
def get_settings() -> Settings:
    # Loads backend/.env into the environment without overriding variables already set.
    load_dotenv(ENV_FILE)
    return Settings()


SettingsDep = Annotated[Settings, Depends(get_settings, scope="lifespan")]
