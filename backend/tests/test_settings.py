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


def test_master_keys_split_on_commas_newest_first(monkeypatch):
    monkeypatch.setenv("PREMONITION_MASTER_KEY", f" {'n' * 32} ,{'o' * 40}")
    assert Settings().master_keys() == ["n" * 32, "o" * 40]


def test_without_a_master_key_there_are_no_keys(monkeypatch):
    monkeypatch.setenv("PREMONITION_MASTER_KEY", "")
    settings = Settings()
    assert settings.premonition_master_key is None
    assert settings.master_keys() == []


def test_a_short_master_key_is_rejected(monkeypatch):
    monkeypatch.setenv("PREMONITION_MASTER_KEY", f"{'n' * 32},short")
    with pytest.raises(
        ValidationError, match="each master key needs at least 32 characters"
    ) as error:
        Settings()
    assert "n" * 32 not in str(error.value)
    assert "short" not in str(error.value)


def test_a_master_key_of_31_characters_is_rejected(monkeypatch):
    monkeypatch.setenv("PREMONITION_MASTER_KEY", "n" * 31)
    with pytest.raises(
        ValidationError, match="each master key needs at least 32 characters"
    ):
        Settings()


def test_spaces_around_a_master_key_do_not_count(monkeypatch):
    monkeypatch.setenv("PREMONITION_MASTER_KEY", f"{'n' * 32}, {'o' * 31} ")
    with pytest.raises(
        ValidationError, match="each master key needs at least 32 characters"
    ):
        Settings()


def test_the_master_key_is_never_shown(monkeypatch):
    monkeypatch.setenv("PREMONITION_MASTER_KEY", "k" * 40)
    settings = Settings()
    assert "k" * 40 not in repr(settings)
    assert "k" * 40 not in str(settings)
