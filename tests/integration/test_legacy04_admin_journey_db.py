"""Самодобавление, самоназначение и продолжение Assessment после рестарта v2."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import psycopg
from psycopg.rows import dict_row
import pytest

from Api import schema_bootstrap
from Api.assessment import legacy_cleanup
from Api.assessment.legacy_cleanup_target import require_synthetic_connection
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.assessment_assignment_fixtures import confirm_profile, payload, seed_baseline
from tests.assessment_dispatcher_fixture import _wait
from tests.integration.test_assessment_recovery_db import _assign_student, _publish
from tests.legacy04_rehearsal import ROOT, bootstrap_legacy03, legacy03_tree, rehearsal_database, subprocess_env


pytestmark = pytest.mark.integration
ADMIN_EMAIL = 'legacy04-admin-journey@example.test'
ANSWER = 'Сверю исходные данные, отмечу расхождения и попрошу уточнить условия.'


def test_admin_self_add_assign_and_resume_after_restart_on_migrated_schema(rehearsal_database, legacy03_tree, tmp_path):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
        require_synthetic_connection(connection)
        with connection.transaction():
            operator, participant, organization, _, _ = seed_baseline(connection)
            program = _publish(connection, 'student', operator, participant)
            admin = connection.execute('INSERT INTO users(email) VALUES (%s) RETURNING id',
                                       (ADMIN_EMAIL,)).fetchone()['id']
            connection.execute('''INSERT INTO organization_memberships
                (organization_id,user_id,role,admission_source,admitted_by_user_id,is_participant)
                VALUES (%s,%s,'admin','admin_add',%s,FALSE)''', (organization, admin, operator))
            old_session = connection.execute('''INSERT INTO user_sessions(session_code,user_id)
                VALUES ('legacy04-old-admin-journey',%s) RETURNING id''', (participant,)).fetchone()['id']
        plan = legacy_cleanup.inspect(connection)
        assert plan['status'] == 'ready' and plan['deletions']['user_sessions'] == [[old_session]]
        assert legacy_cleanup.migrate(connection, approved_plan=plan)['state'] == 'migrated'

    handoff = tmp_path / 'admin-journey.json'
    handoff.write_text(json.dumps({'admin': admin, 'operator': operator, 'organization': organization,
                                   'program': program['program_id']}), encoding='utf-8')
    env = {**subprocess_env(rehearsal_database), 'SUPERADMIN_EMAILS': LOCAL_SUPERADMIN_EMAIL,
           'DEEPSEEK_MAX_CONCURRENCY': '2', 'LOG_LEVEL': 'WARNING'}
    for phase in ('start', 'resume'):
        result = subprocess.run([sys.executable, '-B', '-m', 'tests.integration.test_legacy04_admin_journey_db',
                                 phase, str(handoff)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=100)
        assert result.returncode == 0, f'{phase}\n{result.stderr[-3400:]}\n{result.stdout[-1400:]}'

    evidence = json.loads(handoff.read_text(encoding='utf-8'))
    with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
        schema_bootstrap.check_schema(connection)
        assert connection.execute("SELECT to_regclass('public.user_sessions') AS legacy").fetchone()['legacy'] is None
        membership = connection.execute('''SELECT role,is_participant FROM organization_memberships
            WHERE organization_id=%s AND user_id=%s''', (organization, admin)).fetchone()
        assert membership == {'role': 'admin', 'is_participant': True}
        attempt = connection.execute('''SELECT count(*) OVER () AS total,a.assessment_id,a.status,a.started_at,a.close_reason,
                   assignment.recipient_user_id,assignment.created_by_user_id
            FROM assessments a JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
            WHERE a.assignment_id=%s''', (evidence['assignment'],)).fetchone()
        assert (attempt['total'], str(attempt['assessment_id']), attempt['status']) == (
            1, evidence['assessment'], 'collection_closed')
        assert attempt['close_reason'] == 'route_completed'
        assert attempt['started_at'].isoformat() == evidence['started_at']
        assert attempt['recipient_user_id'] == attempt['created_by_user_id'] == admin


def _session(client, user, organization):
    from Api.routes import SESSION_COOKIE_NAME
    from Api.web_session_service import web_session_service

    token = web_session_service.create_session(user, selected_organization_id=organization)
    client.cookies.set(SESSION_COOKIE_NAME, token)
    return token


def _pending_work(assessment):
    from Api.database import get_connection

    with get_connection() as connection:
        return connection.execute('''SELECT kind,state,attempt,error_code FROM assessment_work
            WHERE assessment_id=%s AND state NOT IN ('completed','cancelled') ORDER BY kind,id''',
            (assessment,)).fetchall()


def _start(owner, setup):
    from Api.database import get_connection

    org, admin = setup['organization'], setup['admin']
    base = f'/users/admin/organizations/{org}'
    _session(owner, setup['operator'], org)
    payload(owner.put(base + '/assessment-program', json={
        'program_definition_id': setup['program'], 'operation_id': 'legacy04-admin-connect',
    }))
    token = _session(owner, admin, org)
    enrolled = payload(owner.post(base + '/members', json={
        'email': ADMIN_EMAIL, 'self_participation': True,
        'missing_details': {'full_name': 'Синтетический администратор'},
    }))
    organization = next(item for item in enrolled['items'] if item['id'] == org)
    assert any(item['user_id'] == admin and item['is_participant'] for item in organization['admins'])
    assignment = _assign_student(owner, base, admin)
    confirm_profile(owner, admin, {'answer_5': 'Стажировка в библиотеке, сверял списки.'})
    prepared = payload(owner.post(f'/users/assessment/assignments/{assignment}/prepare'))
    assessment = prepared['assessment_id']
    runtime = f'/users/assessment/{assessment}/runtime'
    payload(owner.post(runtime + '/prepare'))
    _wait(lambda: payload(owner.get(runtime)), lambda status: (status['current_situation'] or {}).get('state') == 'ready')
    active = payload(owner.post(runtime + '/commands', json={
        'kind': 'start', 'expected_position': 0, 'request_id': 'legacy04-admin-start',
    }))
    situation = active['current_situation']
    assert situation['state'] == 'active' and active['assignment_id'] == assignment
    payload(owner.put(f"{runtime}/{situation['situation_id']}/draft", json={
        'expected_version': 0, 'text': ANSWER, 'recipients': ['participant'],
    }))
    # The first AS stays open. Let the already scheduled AS prefetch finish before
    # a normal restart, so an interrupted request lease does not delay this journey.
    _wait(lambda: _pending_work(assessment), lambda pending: not pending)
    saved = payload(owner.get(runtime))
    with get_connection() as connection:
        started = connection.execute('SELECT started_at FROM assessments WHERE assessment_id=%s',
                                     (assessment,)).fetchone()['started_at']
    return {'pid': os.getpid(), 'session': token, 'assignment': assignment, 'assessment': assessment,
            'started_at': started.isoformat(), 'elapsed': saved['elapsed_seconds'], 'deadline': saved['calendar_deadline'],
            'situation': situation['situation_id'], 'draft': saved['current_situation']['draft']}


def _resume(owner, setup):
    from Api.routes import SESSION_COOKIE_NAME

    assert os.getpid() != setup['pid']
    owner.cookies.set(SESSION_COOKIE_NAME, setup['session'])
    assessment = setup['assessment']
    cabinet = payload(owner.get(f"/users/{setup['admin']}/session-bootstrap"))['dashboard']
    assert any((card.get('assessment_id'), card.get('assignment_id')) == (assessment, setup['assignment'])
               for card in cabinet['current_assessments'])
    runtime = f'/users/assessment/{assessment}/runtime'

    def read():
        return payload(owner.get(runtime))

    resumed = read()
    assert resumed['assessment_id'] == assessment and resumed['assignment_id'] == setup['assignment']
    assert resumed['state'] == 'active' and resumed['position'] == 0 and resumed['planned_total'] == 5
    assert resumed['calendar_deadline'] == setup['deadline'] and resumed['elapsed_seconds'] >= setup['elapsed']
    situation = resumed['current_situation']
    assert situation['situation_id'] == setup['situation'] and situation['draft'] == setup['draft']
    assert situation['draft']['text'] == ANSWER

    for position in range(resumed['planned_total']):
        if position:
            payload(owner.post(runtime + '/commands', json={
                'kind': 'next', 'expected_position': position, 'request_id': f'legacy04-admin-next-{position}',
            }))
            active = _wait(read, lambda value: value['position'] == position
                           and (value['current_situation'] or {}).get('state') == 'active')
            situation = active['current_situation']
        payload(owner.post(runtime + '/commands', json={
            'kind': 'submit', 'expected_position': position, 'request_id': f'legacy04-admin-submit-{position}',
            'situation_id': situation['situation_id'], 'expected_revision': situation['revision'],
            'text': ANSWER, 'recipients': ['participant'],
        }))
        _wait(read, lambda value: value['position'] == position + 1)

    archive = f'/users/assessment/m8/assessments/{assessment}'
    _wait(lambda: payload(owner.get(archive + '/status')), lambda value: value['report_id'] is not None, seconds=45)
    result = payload(owner.get(archive + '/results'))
    report = payload(owner.get(archive + '/reports/latest'))
    assert result['assessment_id'] == report['assessment_id'] == assessment
    assert result['revision_id'] == report['results_revision_id']
    assert result['results']['results_version'] == 'assessment-results/1.0.0'
    pdf = owner.get(f"/users/assessment/m8/reports/{report['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF')


def _run_phase(phase, handoff):
    from fastapi.testclient import TestClient
    from Api.assessment import report, worker
    from main import app
    from tests.assessment_report_fixture import ControlledReportGateway
    from tests.integration.test_assessment_assignment_db import _controlled_as, _controlled_m6

    worker.dispatcher.provider = lambda messages, job: (
        _controlled_m6(messages, job) if job['kind'] == 'm6_indicator' else _controlled_as(messages, job))
    process_report = report.process
    report.process = lambda connection, job: process_report(connection, job, gateway=ControlledReportGateway())
    setup = json.loads(handoff.read_text(encoding='utf-8'))
    try:
        with TestClient(app) as owner:
            assert payload(owner.get('/health/ready'))['database'] == 'ready'
            if phase == 'start':
                setup.update(_start(owner, setup))
            else:
                assert phase == 'resume'
                _resume(owner, setup)
                del setup['session']
    except AssertionError as error:
        if setup.get('assessment'):
            raise AssertionError(f'{error}\nRemaining work: {_pending_work(setup["assessment"])}') from error
        raise
    finally:
        for thread in threading.enumerate():
            if thread.name == 'assessment-request':
                thread.join(10)
                assert not thread.is_alive()
    handoff.write_text(json.dumps(setup), encoding='utf-8')


if __name__ == '__main__':
    _run_phase(sys.argv[1], Path(sys.argv[2]))
