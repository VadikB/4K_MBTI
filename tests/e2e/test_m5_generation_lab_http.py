from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import Api.routes as routes

pytestmark = pytest.mark.e2e


class Result:
    def __init__(self, row=None): self.row = row
    def fetchone(self): return self.row


@pytest.fixture
def client(monkeypatch):
    class Connection:
        def __init__(self): self.run = None
        def execute(self, sql, params=()):
            if "FROM m5_runtime_lab_runs" in sql: return Result(self.run)
            if "INSERT INTO m5_runtime_lab_runs" in sql:
                self.run = {"run_id": str(params[0]), "created_by": params[1], "assessment_situation_db_id": params[2],
                            "request_checksum": params[3], "status": "active"}
                return Result(self.run)
            return Result()
        def commit(self): pass

    connection = Connection()
    @contextmanager
    def get_connection(): yield connection
    def authorize(_connection, user):
        if user is None: raise HTTPException(401)
        if user.id != 7: raise HTTPException(403)
    monkeypatch.setattr(routes, "get_connection", get_connection)
    monkeypatch.setattr(routes, "_require_superadmin", authorize)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token",
                        lambda token: SimpleNamespace(id=7 if token == "admin" else 8) if token else None)
    monkeypatch.setattr(routes.m5_storage, "qa_lab_catalog", lambda *_: {
        "source_status": "WORKING", "qa_scope": True,
        "profiles": [{"id": 17, "base_role": "team_lead", "full_name": "QA profile"}],
        "cases": [{"case_id": "CASE-TDISC-04", "case_version": "v0.1", "title": "Case 4",
                   "base_role": "team_lead", "indicator_ids": ["K1.I01"], "admitted_for_assessment": False}],
    })
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as value: yield value, monkeypatch, connection


def payload():
    return {"run_id": str(uuid4()), "case_id": "CASE-TDISC-04", "case_version": "v0.1",
            "personalized_profile_id": 17}


def test_lab_catalog_uses_real_profiles_and_marks_working_cases(client):
    http, _, _ = client; http.cookies.set(routes.SESSION_COOKIE_NAME, "admin")
    catalog = http.get("/users/admin/m5-lab").json()
    assert catalog["qa_scope"] is True and catalog["profiles"][0]["id"] == 17
    assert catalog["cases"][0]["admitted_for_assessment"] is False


def test_profile_migration_requires_superadmin_and_records_server_actor(client):
    http, monkeypatch, _ = client
    assert http.post("/users/admin/m5-lab/migrate-current-profile").status_code == 401
    http.cookies.set(routes.SESSION_COOKIE_NAME, "member")
    assert http.post("/users/admin/m5-lab/migrate-current-profile").status_code == 403
    http.cookies.set(routes.SESSION_COOKIE_NAME, "admin")
    captured = {}
    def migrate(_connection, **kwargs):
        captured.update(kwargs)
        return {"personalized_profile_id": 27, "provenance": "legacy_test_profile_migration",
                "idempotent": False}
    monkeypatch.setattr(routes.m5_storage, "migrate_legacy_test_profile", migrate)
    response = http.post("/users/admin/m5-lab/migrate-current-profile")
    assert response.status_code == 200
    assert captured == {"user_id": 7, "authorized_by": 7}
    assert response.json()["provenance"] == "legacy_test_profile_migration"


def test_m3_publication_requires_superadmin_and_records_server_actor(client):
    http, monkeypatch, _ = client
    assert http.post("/users/admin/m5-lab/publish-m3-base-roles").status_code == 401
    http.cookies.set(routes.SESSION_COOKIE_NAME, "member")
    assert http.post("/users/admin/m5-lab/publish-m3-base-roles").status_code == 403
    http.cookies.set(routes.SESSION_COOKIE_NAME, "admin")
    captured = {}
    def publish(_connection, **kwargs):
        captured.update(kwargs)
        return {"publication_id": 31, "version_ids": [1, 2, 3, 4, 5, 6], "idempotent": False}
    monkeypatch.setattr(routes, "publish_base_roles", publish)
    response = http.post("/users/admin/m5-lab/publish-m3-base-roles")
    assert response.status_code == 200
    assert captured["published_by_user_id"] == 7
    assert captured["package"]["methodology_version"] == "1.1"
    assert "human review" in captured["decision_basis"]


def test_m2_publication_requires_superadmin_and_records_server_actor(client):
    http, monkeypatch, _ = client
    assert http.post("/users/admin/m5-lab/publish-m2-qa-configuration").status_code == 401
    http.cookies.set(routes.SESSION_COOKIE_NAME, "member")
    assert http.post("/users/admin/m5-lab/publish-m2-qa-configuration").status_code == 403
    http.cookies.set(routes.SESSION_COOKIE_NAME, "admin")
    captured = {}

    def publish(_connection, **kwargs):
        captured.update(kwargs)
        return {
            "methodology_version_id": 21,
            "configuration_id": 22,
            "configuration_code": "4k_m5_qa_v1_1",
            "is_default": False,
        }

    monkeypatch.setattr(routes, "publish_m2_qa_configuration", publish)
    response = http.post("/users/admin/m5-lab/publish-m2-qa-configuration")
    assert response.status_code == 200
    assert captured["published_by_user_id"] == 7
    assert "human review" in captured["decision_basis"]
    assert response.json()["is_default"] is False
