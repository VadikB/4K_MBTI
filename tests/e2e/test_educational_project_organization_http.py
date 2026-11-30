from contextlib import contextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import educational_project_organization_routes as routes

pytestmark = pytest.mark.e2e
TOKEN = "synthetic-project-registration-token"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
PATH = "/integration/v1/educational-project-organizations"
PROJECT = {"project_ref": "project:17", "project_code": "PRJ-ABCDEF012345"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(routes.settings, "tg_bot_integration_token", TOKEN)
    monkeypatch.setattr(routes.settings, "tg_project_organization_registration_enabled", True)
    monkeypatch.setattr(routes.settings, "app_base_url", "https://test.4k-assistant.ru")
    monkeypatch.setattr(routes.settings, "app_origin_mode", "public")
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def test_registration_rejects_disabled_or_untrusted_requests_before_database(client, monkeypatch):
    def forbidden():
        pytest.fail("Unauthorized registration opened the database")

    monkeypatch.setattr(routes, "get_connection", forbidden)
    assert client.post(PATH, json=PROJECT).status_code == 401
    assert client.post(PATH, json={**PROJECT, "organization_id": 1}, headers=HEADERS).status_code == 422
    monkeypatch.setattr(routes.settings, "app_base_url", "https://pilot.4k-assistant.ru")
    assert client.post(PATH, json=PROJECT, headers=HEADERS).status_code == 503
    monkeypatch.setattr(routes.settings, "app_base_url", "https://test.4k-assistant.ru")
    monkeypatch.setattr(routes.settings, "tg_project_organization_registration_enabled", False)
    assert client.post(PATH, json=PROJECT, headers=HEADERS).status_code == 503


def test_registration_returns_ref_and_preserves_conflict(client, monkeypatch):
    seen = []

    class Connection:
        def commit(self):
            seen.append("committed")

    @contextmanager
    def connection():
        yield Connection()

    def register(_, **kwargs):
        seen.append(kwargs)
        if kwargs["project_ref"] != PROJECT["project_ref"]:
            raise ValueError("PROJECT_ORGANIZATION_CONFLICT")
        return 24, "existing"

    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes.registry, "register", register)
    response = client.post(PATH, json=PROJECT, headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {
        "project_ref": PROJECT["project_ref"], "organization_ref": "organization:24", "status": "existing",
    }
    assert client.post(PATH, json={**PROJECT, "project_ref": "project:999"}, headers=HEADERS).status_code == 409
    assert seen == [PROJECT, "committed", {**PROJECT, "project_ref": "project:999"}]
