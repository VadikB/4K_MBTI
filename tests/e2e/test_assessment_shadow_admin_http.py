from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import Api.routes as routes


class ShadowAggregateRepository:
    def aggregate_comparisons(self, *, connection):
        assert connection is not None
        return {
            "totals": {
                "run_count": 2,
                "completed_count": 1,
                "failed_count": 1,
                "compared_skill_count": 2,
                "exact_level_match_count": 1,
                "exact_level_match_percent": 50.0,
            },
            "groups": [],
        }




@contextmanager
def _connection():
    yield object()


@pytest.fixture
def shadow_admin_client(monkeypatch):
    monkeypatch.setattr(routes, "assessment_shadow_repository", ShadowAggregateRepository())
    monkeypatch.setattr(routes, "get_connection", _connection)
    monkeypatch.setattr(
        routes.web_session_service,
        "get_user_by_token",
        lambda token: (
            SimpleNamespace(
                id=7,
                email="admin@example.test",
                created_at=datetime.now(timezone.utc),
            )
            if token in {"superadmin", "org-admin"}
            else None
        ),
    )

    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client, monkeypatch


@pytest.mark.e2e
def test_shadow_comparison_requires_session(shadow_admin_client) -> None:
    client, _monkeypatch = shadow_admin_client
    response = client.get("/users/admin/assessment-shadow-comparisons")
    assert response.status_code == 401


@pytest.mark.e2e
def test_shadow_comparison_rejects_non_superadmin(shadow_admin_client) -> None:
    client, monkeypatch = shadow_admin_client
    monkeypatch.setattr(
        routes,
        "_require_superadmin",
        lambda *_args: (_ for _ in ()).throw(HTTPException(status_code=403, detail="Superadmin access required")),
    )
    client.cookies.set(routes.SESSION_COOKIE_NAME, "org-admin")

    response = client.get("/users/admin/assessment-shadow-comparisons")

    assert response.status_code == 403
    assert response.json()["detail"] == "Superadmin access required"


@pytest.mark.e2e
def test_shadow_comparison_returns_sanitized_aggregate(shadow_admin_client) -> None:
    client, monkeypatch = shadow_admin_client
    monkeypatch.setattr(routes, "_require_superadmin", lambda *_args: None)
    client.cookies.set(routes.SESSION_COOKIE_NAME, "superadmin")

    response = client.get("/users/admin/assessment-shadow-comparisons")

    assert response.status_code == 200
    assert response.json()["totals"]["exact_level_match_percent"] == 50.0
    assert "session_id" not in response.text
    assert "official_summary_json" not in response.text






@pytest.mark.e2e
def test_old_shadow_batch_writer_is_physically_unregistered(shadow_admin_client):
    client,_=shadow_admin_client
    for token in ('member','superadmin'):
        client.cookies.set(routes.SESSION_COOKIE_NAME,token)
        assert client.post('/users/admin/assessment-shadow-batches',json={'dry_run':True}).status_code==404
