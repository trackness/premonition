import pytest


@pytest.fixture
def master_key(monkeypatch, request):
    """The app starts under the parametrized key, if any: request this before `client`."""
    if request.param is not None:
        monkeypatch.setenv("PREMONITION_MASTER_KEY", request.param)
    return request.param
