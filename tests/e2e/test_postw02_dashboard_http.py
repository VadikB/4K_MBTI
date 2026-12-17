"""Owner bootstrap and journey use the saved Assessment and read-only SQL."""
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import routes
from Api.schemas import UserResponse

pytestmark = pytest.mark.e2e

NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class ReadOnlyStorage:
    def __init__(self):
        self.assessment = {
            'assessment_id': uuid4(), 'assignment_id': 91, 'program_definition_id': 11,
            'program_version': '2.2', 'title': 'Synthetic assessment',
            'organization_id': 10, 'organization_name': 'Synthetic organization',
            'assignment_status': 'active', 'assignment_created_at': NOW, 'revoked_at': None,
            'status': 'active', 'profile_id': 4, 'scope_valid': True, 'affiliation_valid': True,
            'started_at': NOW, 'closed_at': None, 'close_reason': None, 'elapsed_seconds': 0,
            'continue_requested': False, 'timing': None, 'plan_checksum': 'synthetic-plan',
            'position': 2, 'last_completed': 2, 'planned': 8, 'presented': 3, 'closed': 2, 'completed': 2,
            'situation_id': uuid4(), 'situation_state': 'active', 'completed_collection': False,
            'stage_failed': False,
        }
        self.assessments = [self.assessment]
        self.contact = None

    def execute(self, query, params=()):
        assert query.strip().startswith('SELECT'), query
        assert 'FOR UPDATE' not in query and 'FOR SHARE' not in query
        assert not any(table in query for table in (
            'm5_cycles', 'm5_cycle_sessions', 'm5_assessment_situations',
            'm7_route_positions', 'm10_pipeline_runs', 'assessment_preparation_jobs',
        )), query
        if 'FROM assessments a' in query:
            assert params[-1] == 8
            return Result(self.assessments)
        if 'to_regclass' in query:
            return Result([{'relation': 'assessments'}])
        if 'clock_timestamp()' in query:
            return Result([{'value': NOW}])
        if 'FROM organization_memberships admin' in query:
            assert params == (10, 8)
            return Result([self.contact] if self.contact else [])
        if 'FROM questionnaire_response_revisions q' in query:
            assert params == (8, 8, 8)
            return Result([])
        if 'FROM users u' in query:
            return Result([{'id': 8}])
        raise AssertionError(query)


@pytest.fixture
def cabinet(monkeypatch):
    db = ReadOnlyStorage()
    user = UserResponse(id=8, email='synthetic@example.test', full_name='Synthetic', role_id=None,
                        job_description=None, raw_duties=None, created_at=NOW)
    model = {
        'readiness': {'status': 'ready', 'organization_id': 10, 'organization_name': 'Synthetic',
                      'assignment_ref': 'saved', 'questionnaire_revision_id': 2},
        'state': {'status': 'answers_confirmed'}, 'onboarding': {'status': 'completed'},
        'assignment_id': 91, 'assessment_name': 'Synthetic assignment', 'mandatory_complete': True,
        'late_readiness': {'status': 'ready_to_prepare', 'personalized_profile_id': 4},
    }

    @contextmanager
    def connection():
        yield db

    monkeypatch.setattr(routes, 'get_connection', connection)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token', lambda token: user if token == 'owner' else None)
    monkeypatch.setattr(routes, '_user_response_from_row', lambda _row: user)
    monkeypatch.setattr(routes, '_is_admin_user', lambda *_args: False)
    monkeypatch.setattr(routes, 'read_onboarding_state', lambda *_args: {'status': 'completed', 'current_step': 8})
    monkeypatch.setattr(routes.participant_profile, 'readiness', lambda *_args, **_kwargs:
                        {'id': 4, 'status': 'ready', 'assessment_configuration_id': 5, 'message': ''})
    monkeypatch.setattr(routes.acquaintance, 'read_state', lambda *_args, **_kwargs: model)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'owner')
        yield client, db, model


def dashboard(client):
    response = client.get('/users/8/session-bootstrap')
    assert response.status_code == 200, response.text
    return response.json()['dashboard']


def test_active_assessment_keeps_exact_plan_and_progress_without_writes(cabinet):
    client, db, _ = cabinet
    for _ in range(2):
        [card] = dashboard(client)['current_assessments']
        assert card['assessment_id'] == str(db.assessment['assessment_id'])
        assert card['assignment_id'] == 91 and card['program_version'] == '2.2'
        assert (card['completed_positions'], card['current_position_no'], card['planned_total']) == (2, 3, 8)
        assert card['plan_revision_id'] == 'synthetic-plan'
        assert card['action'] == 'resume_assessment'
    result = client.get('/users/8/journey-state').json()
    assert result['next_action'] == 'show_dashboard'
    assert result['assessment']['assessment_id'] == card['assessment_id']
    assert result['assessment']['assessment_situation_id'] == str(db.assessment['situation_id'])


def test_between_assessment_situations_does_not_present_the_ready_next_case(cabinet):
    client, db, _ = cabinet
    db.assessment.update(status='between', situation_state='ready', position=3, presented=3, closed=3,
                         completed=3, last_completed=3)
    [card] = dashboard(client)['current_assessments']
    assert card['between_situations'] is True
    assert card['last_completed_position_no'] == card['presented_cases'] == 3
    assert card['current_position_no'] == 4


def test_inconsistent_scope_does_not_offer_resume_or_report(cabinet):
    client, db, _ = cabinet
    db.assessment.update(scope_valid=False)
    [card] = dashboard(client)['current_assessments']
    assert card['journey_state'] == 'unknown'
    assert card['assessment_id'] is None and card['action'] is None
    assert card['current_position_no'] is None


def test_without_an_assignment_bootstrap_never_offers_execution(cabinet):
    client, db, model = cabinet
    db.assessments = []
    model.update(assignment_id=None, mandatory_complete=False)
    model['readiness'].update(status='waiting_for_assignment', assignment_ref=None, questionnaire_revision_id=None)
    result = dashboard(client)
    [card] = result['current_assessments']
    assert card['journey_state'] == 'unassigned'
    assert card['action'] is None and card['assignment_id'] is None and card['assessment_id'] is None
    assert result['completed_assessments'] == []
    journey = client.get('/users/8/journey-state').json()
    assert journey['next_action'] == 'wait_for_acquaintance_data'
    assert journey['assessment']['status'] == 'not_started'
    assert journey['assessment']['assessment_id'] is None and journey['assessment']['cycle_id'] is None
    model['readiness']['organization_id'] = None
    assert dashboard(client)['current_assessments'] == []


def test_frozen_profile_without_assessment_does_not_claim_preparation(cabinet):
    client, db, _ = cabinet
    db.assessments = []
    [card] = dashboard(client)['current_assessments']
    assert card['journey_state'] == 'unassigned'
    assert card['action'] is None and card['preparation'] is None and card['assessment_id'] is None
    journey = client.get('/users/8/journey-state').json()
    assert journey['next_action'] == 'show_onboarding'
    assert journey['assessment']['status'] == 'not_started'
    assert journey['assessment']['assignment_id'] is None and journey['assessment']['assessment_id'] is None


def test_owner_bootstrap_rejects_missing_and_foreign_identity(cabinet):
    client, db, _ = cabinet
    assert dashboard(client)['administrator_contact'] is None
    db.contact = {'organization_name': 'Synthetic', 'name': 'Allowed name', 'email': 'help@example.test'}
    assert dashboard(client)['administrator_contact'] == db.contact
    assert client.get('/users/9/session-bootstrap').status_code == 403
    assert client.get('/users/9/journey-state').status_code == 403
    client.cookies.clear()
    assert client.get('/users/8/session-bootstrap').status_code == 401
    assert client.get('/users/8/journey-state').status_code == 401
