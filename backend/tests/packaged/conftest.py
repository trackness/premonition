import subprocess
from collections.abc import Callable, Iterator
from typing import IO

import pytest


@pytest.fixture
def compose() -> Callable[..., str]:
    def run(
        *args: str, stdin: IO[bytes] | None = None, stdout: IO[bytes] | None = None
    ) -> str:
        result = subprocess.run(
            ["docker", "compose", *args],
            stdin=stdin,
            stdout=stdout if stdout is not None else subprocess.PIPE,
            text=True,
            check=True,
        )
        return result.stdout or ""

    return run


@pytest.fixture
def inspect(compose: Callable[..., str]) -> Callable[[str], str]:
    def run(template: str) -> str:
        container = compose("ps", "--all", "--quiet", "app").strip()
        return subprocess.run(
            ["docker", "inspect", "--format", template, container],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        ).stdout.strip()

    return run


@pytest.fixture
def up(compose: Callable[..., str]) -> Callable[[], str]:
    return lambda: compose("up", "--detach", "--wait", "--wait-timeout", "120")


@pytest.fixture
def restore_stack(up: Callable[[], str]) -> Iterator[None]:
    """For a test that stops or removes the service: it runs again afterwards, whatever the outcome."""
    yield
    up()
