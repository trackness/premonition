import pytest


@pytest.fixture
def codes():
    return lambda violations: tuple(v.code for v in violations)
