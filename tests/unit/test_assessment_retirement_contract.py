"""Task 03 admits publication and Assessment, never the retired Cycle executor."""
import ast
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from Api import routes

ROOT = Path(__file__).resolve().parents[2]
RETIRED = {'m5_cycle_runtime', 'm7_cycle_planner', 'm7_completion', 'm7_return_integration',
           'm10_product_flow', 'm10_orchestration', 'product_cycle_preparation_queue', 'm7_clarification'}


def test_runtime_has_no_retired_executor_modules_or_imports():
    for name in RETIRED:
        assert not (ROOT / 'Api' / (name + '.py')).exists()
    for path in (ROOT / 'Api').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert node.module not in {'Api.' + name for name in RETIRED}, path
                if node.module == 'Api':
                    assert not RETIRED.intersection(alias.name for alias in node.names), path


@pytest.mark.parametrize('path', [
    '/users/assessment/cycles/prepare', '/users/assessment/cycles/start',
    '/users/admin/m7-plans', '/users/admin/m5-runtime/situations',
    '/users/admin/m5-lab/runs', '/users/admin/m7-clarifications',
])
def test_retired_writes_are_absent(path):
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.post(path, json={}).status_code == 404


def test_owned_historical_runtime_exposes_status_without_execution_snapshot(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from uuid import uuid4

    cycle_id = str(uuid4())
    monkeypatch.setattr(routes, '_m7_owned_cycle', lambda *args: SimpleNamespace(id=7))
    monkeypatch.setattr(routes, 'get_connection', lambda: nullcontext(object()))
    monkeypatch.setattr(routes.assessment_history, 'read_status', lambda *args: {
        'cycle_id': cycle_id, 'collection_status': 'active', 'can_continue': False,
    })
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.get(f'/users/assessment/cycles/{cycle_id}/runtime')
    assert response.status_code == 200
    assert response.json() == {'historical': True, 'cycle_id': cycle_id,
        'collection_status': 'active', 'can_continue': False, 'next_action': None}


def test_old_draft_and_session_writers_are_physically_removed():
    from Api import assessment_drafts,assessment_role_profiles,preparation_alarms
    for module,names in ((assessment_drafts,['save','clear_accepted']),
                         (assessment_role_profiles,['bind_role_profile_to_session']),
                         (preparation_alarms,['schedule_context_replacement'])):
        assert all(not hasattr(module,name) for name in names)
    startup=(ROOT/'main.py').read_text()
    assert 'from Api.assessment.worker import dispatcher' in startup
    assert 'm7_cycle_planner' not in startup
    from scripts import release_specialist_pilot
    assert not hasattr(release_specialist_pilot,'build_plan')
    assert not hasattr(release_specialist_pilot,'release')
