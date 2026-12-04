import json
import logging
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import backend.auth as auth_module
from backend.auth import COOKIE, decode
from backend.config import Settings
from backend.main import create_app

from conftest import KEY, PASSPHRASE, SECRET, TOKEN

PROTECTED = [
    ("GET", "/api/auth/me"), ("POST", "/api/auth/logout"), ("GET", "/api/account"),
    ("POST", "/api/account/paper-mark"), ("GET", "/api/orders"), ("POST", "/api/orders"),
    ("DELETE", "/api/orders/1"), ("GET", "/api/strategies"), ("PATCH", "/api/strategies/fixed"),
    ("POST", "/api/strategies/fixed/start"), ("POST", "/api/strategies/adaptive/stop"),
    ("GET", "/api/risk"), ("PATCH", "/api/risk"), ("POST", "/api/risk/emergency-stop"),
    ("POST", "/api/backtest/compare"),
]


def test_health_is_public_and_minimal(client):
    assert client.get("/api/health").json() == {"status": "ok"}


@pytest.mark.parametrize("method, path", PROTECTED)
def test_every_business_route_requires_auth(client, method, path):
    response = client.request(method, path)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"


@pytest.mark.parametrize("path", ["/ws/stream", f"/ws/stream?token={TOKEN}"])
def test_socket_rejects_unauthenticated_and_query_token(client, path):
    with pytest.raises(WebSocketDisconnect) as error, client.websocket_connect(path):
        pass
    assert error.value.code == 1008


def test_login_rate_limit_uses_peer_ip_and_expires(client, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(auth_module, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    for attempt in range(5):
        response = client.post("/api/auth/login", json={"token": "bad"}, headers={"X-Forwarded-For": f"10.0.0.{attempt}"})
        assert response.status_code == (429 if attempt == 4 else 401)
    assert response.headers["Retry-After"] == "60"
    clock[0] += 12
    response = client.post("/api/auth/login", json={"token": TOKEN})
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "48"
    clock[0] += 48
    assert client.post("/api/auth/login", json={"token": TOKEN}).status_code == 200


def test_cookie_access_logout_and_replay(client):
    response = client.post("/api/auth/login", json={"token": TOKEN})
    cookie = response.headers["Set-Cookie"]
    assert response.status_code == 200
    assert all(attribute in cookie for attribute in ("HttpOnly", "SameSite=strict", "Path=/", "Max-Age=43200"))
    value = response.cookies[COOKIE]
    claims = json.loads(decode(value.split(".")[0]))
    assert claims["exp"] > time.time() and claims["jti"]
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/account").status_code == 200
    with client.websocket_connect("/ws/stream") as socket:
        assert socket.receive_json()["type"] == "update"
        logout = client.post("/api/auth/logout")
        assert logout.status_code == 200
        assert "Max-Age=0" in logout.headers["Set-Cookie"]
        with pytest.raises(WebSocketDisconnect) as error:
            socket.receive_json()
        assert error.value.code == 1008
    headers = {"Cookie": f"{COOKIE}={value}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/stream", headers=headers):
        pass


def test_secure_cookie_and_expiry(settings, monkeypatch):
    clock = [int(time.time())]
    monkeypatch.setattr(auth_module, "time", SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    app = create_app(settings.model_copy(update={"app_cookie_secure": True, "app_session_ttl_seconds": 1}))
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/auth/login", json={"token": TOKEN})
        assert "; Secure" in response.headers["Set-Cookie"]
        assert client.get("/api/auth/me").status_code == 200
        clock[0] += 1
        assert client.get("/api/auth/me").status_code == 401


def test_bearer_auth_rest_and_socket(client):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get("/api/account", headers=headers).status_code == 200
    assert client.get("/api/account", headers={"Authorization": "Bearer bad"}).status_code == 401
    with client.websocket_connect("/ws/stream", headers=headers) as socket:
        assert set(socket.receive_json()) == {"type", "revision"}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        "/ws/stream", headers={"Authorization": "Bearer bad"},
    ):
        pass


def test_socket_rejects_foreign_origin(client):
    client.post("/api/auth/login", json={"token": TOKEN})
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        "/ws/stream", headers={"Origin": "https://other.example"},
    ):
        pass


def test_missing_token_fails_closed(monkeypatch):
    monkeypatch.delenv("APP_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("APP_DEV_EPHEMERAL_TOKEN", raising=False)
    app = create_app(Settings(_env_file=None))
    with pytest.raises(RuntimeError, match="APP_ACCESS_TOKEN"), TestClient(app):
        pass


def test_explicit_ephemeral_token_is_logged_and_authenticates(settings, caplog):
    app = create_app(settings.model_copy(update={"app_access_token": None, "app_dev_ephemeral_token": True}))
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"), TestClient(app) as client:
        prefix = "Development access token: "
        token = next(message.removeprefix(prefix) for message in caplog.messages if message.startswith(prefix))
        assert len(token) >= 43
        assert client.post("/api/auth/login", json={"token": token}).json() == {"authenticated": True}
        assert token not in client.get("/api/account").text


def test_responses_do_not_expose_secrets(client):
    login = client.post("/api/auth/login", json={"token": TOKEN})
    responses = [login, client.get("/api/health")]
    responses.extend(client.request(method, path, **({"json": {}} if method in {"POST", "PATCH"} else {}))
                     for method, path in PROTECTED if path != "/api/auth/logout")
    responses.append(client.post("/api/orders", json={"side": KEY, "size": SECRET, "price": PASSPHRASE}))
    responses.append(client.post("/api/auth/login", json={"token": {"malformed": TOKEN}}))
    responses.append(client.post("/api/auth/logout"))
    assert any(response.json().get("okx_credentials_configured") is True for response in responses if response.content)
    for response in responses:
        serialized = response.text + str(response.headers)
        assert all(secret not in serialized for secret in (TOKEN, KEY, SECRET, PASSPHRASE, "fixture-session-secret"))


def test_static_frontend_serving_and_fallback(settings, tmp_path):
    with TestClient(create_app(settings, dist_dir=tmp_path)) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert root.json()["health"] == "/api/health"
        intel = client.get("/intel.html")
        assert intel.status_code == 200
        assert intel.json()["ai_context"] == "/api/v1/ai-context"

    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    (tmp_path / "index.html").write_text("<html>console</html>", encoding="utf-8")
    (tmp_path / "intel.html").write_text("<html>intel</html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

    with TestClient(create_app(settings, dist_dir=tmp_path)) as client:
        for path, expected in (("/", "console"), ("/intel.html", "intel"), ("/assets/app.js", "console.log('ok');")):
            response = client.get(path)
            assert response.status_code == 200
            assert expected in response.text
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.headers["X-Frame-Options"] == "DENY"
