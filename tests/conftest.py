import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app

TOKEN = "fixture-token-T6J7"
KEY = "fixture-api-key-A1B2"
SECRET = "fixture-okx-secret-C3D4"
PASSPHRASE = "fixture-passphrase-E5F6"


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None, app_access_token=TOKEN, app_session_secret="fixture-session-secret",
        app_data_dir=str(tmp_path / "app_data"),
        okx_execution_mode="paper", okx_simulated=True, okx_allow_live=False,
        okx_api_key=KEY, okx_api_secret=SECRET, okx_passphrase=PASSPHRASE,
    )


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.setattr('backend.integrations.store.resolve_agy_binary', lambda path: None)
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def trader(client):
    client.headers.update({"Authorization": f"Bearer {TOKEN}"})
    return client
