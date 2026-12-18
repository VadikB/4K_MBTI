"""Task 03 admits publication and Assessment, never the retired Cycle executor."""
import ast
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from Api import routes

ROOT = Path(__file__).resolve().parents[2]
RETIRED = {
    'Api': {'m5_cycle_runtime', 'm7_cycle_planner', 'm7_completion', 'm7_return_integration',
            'm10_product_flow', 'm10_orchestration', 'product_cycle_preparation_queue', 'm7_clarification',
            'assessment_answer_status', 'cycle_review_capture', 'preparation_alarms', 'support_reports',
            'assessment_drafts', 'assessment_processing_status', 'cycle_review_publication',
            'cycle_review_snapshot', 'm6_cycle_aggregation_repository', 'm7_planning_repository',
            'm7_completion_repository', 'm7_route_replacement', 'm7_clarification_repository',
            'assessment_evaluation_material_repository', 'assessment_indicator_material_repository',
            'assessment_shadow_repository'},
    'Api.assessment': {'processing_history', 'return_history_schema', 'history', 'legacy_m6',
                       'legacy_m6_assessment', 'legacy_m6_evidence', 'legacy_situation_history',
                       'legacy_scenario_history', 'legacy_json', 'legacy_analysis', 'preparation_history'},
}


def test_runtime_has_no_retired_executor_modules_or_imports():
    modules = {f'{package}.{name}' for package, names in RETIRED.items() for name in names}
    for module in modules:
        assert not ROOT.joinpath(*module.split('.')).with_suffix('.py').exists()
    for path in [ROOT / 'main.py', *(ROOT / 'Api').rglob('*.py')]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                assert not modules.intersection(alias.name for alias in node.names), path
                assert all(not alias.name.startswith('tests.') for alias in node.names), path
            if isinstance(node, ast.ImportFrom):
                assert node.module not in modules, path
                assert not RETIRED.get(node.module, set()).intersection(alias.name for alias in node.names), path
                assert not (node.module == 'tests' or (node.module or '').startswith('tests.')), path


@pytest.mark.parametrize('path', [
    '/users/assessment/cycles/prepare', '/users/assessment/cycles/start',
    '/users/admin/m7-plans', '/users/admin/m5-runtime/situations',
    '/users/admin/m5-lab/runs', '/users/admin/m7-clarifications',
    '/users/admin/m8-reports', '/users/admin/m8-report-corrections',
    '/users/admin/m8-report-corrections/candidates',
])
def test_retired_writes_are_absent(path):
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.post(path, json={}).status_code == 404


@pytest.mark.parametrize('path', [
    '/users/assessment/cycles/{id}/runtime',
    '/users/assessment/cycles/{id}/return-state',
    '/users/assessment/cycles/preparation/{id}',
    '/users/admin/organizations/1/prepare-assessments/{id}',
    '/users/assessment/situations/{id}/answer-draft',
])
def test_retired_execution_readbacks_are_absent(path):
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.get(path.format(id='00000000-0000-0000-0000-000000000001')).status_code == 404


def test_old_session_writers_are_removed():
    from Api import assessment_role_profiles

    assert not hasattr(assessment_role_profiles, 'bind_role_profile_to_session')
    assert not (ROOT / 'scripts' / 'cleanup_removed_personality_schema.py').exists()
    startup=(ROOT/'main.py').read_text()
    assert 'from Api.assessment.worker import dispatcher' in startup
    assert 'm7_cycle_planner' not in startup
    from scripts import release_specialist_pilot
    assert not hasattr(release_specialist_pilot,'build_plan')
    assert not hasattr(release_specialist_pilot,'release')
