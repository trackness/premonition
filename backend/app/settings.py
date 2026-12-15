import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class Settings(BaseSettings):
    database_path: Path = Path("data/app.db")
    log_level: str = "INFO"
    shutdown_cleanup_timeout: int = Field(15, ge=0)
    static_dir: Path | None = None

    @field_validator("database_path", "static_dir", mode="before")
    @classmethod
    def reject_empty_path(cls, value: object) -> object:
        # Path("") is Path("."), the working directory, not a database file or a build directory.
        if value == "":
            raise ValueError("must not be empty")
        return value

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
