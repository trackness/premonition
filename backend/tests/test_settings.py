import os
from pathlib import Path
from unittest import mock

import pytest
from pydantic import ValidationError

from app.settings import Settings, get_settings


@pytest.fixture
def dotenv_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr("app.settings.ENV_FILE", path)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    get_settings.cache_clear()
    with mock.patch.dict(os.environ):  # undoes what load_dotenv writes
        yield path
    get_settings.cache_clear()


def test_defaults():
    settings = Settings()
    assert settings.database_path == Path("data/app.db")
    assert settings.log_level == "INFO"
    assert settings.shutdown_cleanup_timeout == 15
    assert settings.static_dir is None


def test_dotenv_is_read_and_feature_variables_are_ignored(
    dotenv_file, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    dotenv_file.write_text("LOG_LEVEL=DEBUG\nAUTH_ENABLED=true\n", encoding="utf-8")
    assert Settings().log_level == "INFO"
    assert get_settings().log_level == "DEBUG"


def test_environment_wins_over_dotenv(dotenv_file, monkeypatch):
    dotenv_file.write_text("LOG_LEVEL=DEBUG\n", encoding="utf-8")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    assert get_settings().log_level == "WARNING"


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("DATABASE_PATH", ""),
        ("STATIC_DIR", ""),
        ("LOG_LEVEL", ""),
        ("LOG_LEVEL", "verbose"),
        ("SHUTDOWN_CLEANUP_TIMEOUT", ""),
        ("SHUTDOWN_CLEANUP_TIMEOUT", "fifteen"),
        ("SHUTDOWN_CLEANUP_TIMEOUT", "-1"),
    ],
)
def test_invalid_setting_fails_validation_naming_it(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValidationError, match=rf"\n{variable.lower()}\n"):
        Settings()


def test_log_level_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "debug")
    assert Settings().log_level == "debug"
