from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import routes

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(('method', 'suffix'), [
    ('GET', 'draft'), ('PUT', 'draft'), ('POST', 'draft/accepted'), ('GET', 'answer-status'),
])
def test_old_draft_and_answer_endpoints_do_not_dispatch(monkeypatch, method, suffix):
    def forbidden(*args, **kwargs):
        pytest.fail('A retired draft or answer endpoint accessed storage')

    monkeypatch.setattr(routes, 'get_connection', forbidden)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.request(method, f'/users/assessment/m5/situations/{uuid4()}/{suffix}')
    assert response.status_code == 404
