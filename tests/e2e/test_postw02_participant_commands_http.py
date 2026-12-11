"""Retired Cycle execution routes cannot start or alter historical assessments."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import routes

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("path", [
    "/assessment/cycles/prepare",
    "/assessment/cycles/start",
    "/assessment/m7/cycles/00000000-0000-4000-8000-000000000001/next",
    "/assessment/m7/cycles/00000000-0000-4000-8000-000000000001/control",
    "/assessment/m7/cycles/00000000-0000-4000-8000-000000000001/completion",
    "/assessment/m7/cycles/00000000-0000-4000-8000-000000000001/additional-sessions",
    "/assessment/m7/cycles/00000000-0000-4000-8000-000000000001/return-continue",
    "/admin/m7-plans",
])
def test_retired_cycle_commands_have_no_database_side_effects(path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Удалённый маршрут не должен обращаться к БД.")

    monkeypatch.setattr(routes, "get_connection", forbidden)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.post("/users" + path, json={})
    assert response.status_code == 404
