"""Backend skeleton: app factory, /api/health, error mapping, CORS (owner: Mrityunjay)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import database
from backend import main as backend_main
from task_factory.config import PINNED_BASE_COMMIT


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(backend_main.sandbox_precheck, "docker_available", lambda: True)
    monkeypatch.setattr(backend_main, "_harbor_version", lambda binary: "0.25.3")
    with TestClient(backend_main.create_app()) as c:
        yield c
    database.dispose_engines()


def test_health(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "docker": True, "harbor_version": "0.25.3",
                           "base_commit": PINNED_BASE_COMMIT}


def test_health_reports_missing_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_main.sandbox_precheck, "docker_available", lambda: False)
    monkeypatch.setattr(backend_main, "_harbor_version", lambda binary: None)
    with TestClient(backend_main.create_app()) as c:
        body = c.get("/api/health").json()
    database.dispose_engines()
    assert body["status"] == "ok" and body["docker"] is False and body["harbor_version"] is None


def test_sqlite_uses_wal(client: TestClient) -> None:
    engine = database.get_engine()
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"


def test_unknown_route_uses_error_body(client: TestClient) -> None:
    resp = client.get("/api/nope")
    assert resp.status_code == 404
    assert resp.json()["error"]["type"] == "NotFound"


def test_factory_errors_map_to_http_status(client: TestClient) -> None:
    resp = client.get("/api/runs/not-a-run-id")
    assert resp.status_code == 400
    assert resp.json()["error"]["type"] == "ConfigError"
    resp = client.get("/api/runs/run_20200101_000000")
    assert resp.status_code == 404 and resp.json()["error"]["type"] == "NotFound"


def test_cors_allows_configured_origin(client: TestClient) -> None:
    resp = client.options("/api/health", headers={"Origin": "http://localhost:5173",
                                                  "Access-Control-Request-Method": "GET"})
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    resp = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in resp.headers
