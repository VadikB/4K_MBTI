"""M5 v1.5 publication and assignment-owned route on isolated PostgreSQL."""
import json
import os
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import assessment_contexts, assessment_programs, auth_service, routes
from Api import specialist_assessment, specialist_publication, web_session_service as sessions
from Api.cycle_execution_manifest import ROOT, checksum
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from tests.integration.test_specialist_pilot_release_db import seed_baseline
from tests.integration.test_m5_spec02_v010_product_db import create_assignment, confirm_profile

pytestmark = pytest.mark.integration


@pytest.fixture
def release_db(test_database_url, monkeypatch):
    from Api import database
    from Api.schema_bootstrap import bootstrap_base
    name = 'p4k221_acceptance_pytest_' + uuid4().hex
    admin = psycopg.connect(test_database_url, autocommit=True)
    admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    dsn = make_conninfo(test_database_url, dbname=name)

    @contextmanager
    def connect():
        with psycopg.connect(dsn, row_factory=dict_row) as connection:
            yield connection

    monkeypatch.setattr(database, 'get_connection', connect)
    with connect() as connection:
        bootstrap_base(connection)
    database.ensure_core_schema()
    try:
        yield connect
    finally:
        from Api.specialist_preparation import drain
        drain()
        if not os.getenv('P4K_ACCEPTANCE_OUTPUT'):
            admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
        admin.close()


@pytest.mark.parametrize('finish_author', ('route_only', 'colleague', 'participant', 'exhausted'))
def test_publish_assign_resume_and_complete(release_db, monkeypatch, finish_author):
    from Api import specialist_preparation, specialist_dialogue
    from tests.specialist_v15_gateway import PassportGateway, exercise_dialogue
    gateway = PassportGateway()
    gateway.always_reject = finish_author == 'exhausted'
    monkeypatch.setattr(specialist_preparation, 'DeepSeekGateway', lambda **kwargs: gateway)
    monkeypatch.setattr(specialist_dialogue, 'DeepSeekGateway', lambda **kwargs: gateway)
    with release_db() as connection:
        publisher, participant, organization, cycle_id, _ = seed_baseline(connection)
        baseline = connection.execute("SELECT * FROM assessment_configurations WHERE code='specialist_pilot_v1'").fetchone()
        old_profile = connection.execute('SELECT * FROM assessment_personalized_profiles WHERE user_id=%s',
                                         (participant,)).fetchone()
        connection.execute("UPDATE users SET full_name='Синтетический участник' WHERE id=%s", (participant,))
        administrator = connection.execute("INSERT INTO users(email) VALUES('v23-admin@example.test') RETURNING id").fetchone()['id']
        connection.execute('''INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)''', (organization, administrator))
        catalog = load_catalog(ROOT / CATALOG_PATH)
        route = [{'id': key[0], 'version': key[1]} for key in catalog['cases']]
        budget = sum(case['passport']['Шапка']['Примерное время прохождения, мин'] for case in catalog['cases'].values())
        arguments = dict(publisher=publisher, baseline_configuration_id=baseline['id'],
                         role_id=old_profile['role_profile_version_id'], route=route,
                         budget_minutes=budget, generation_attempt_limit=2, reason='№03Б, изолированное контрольное назначение на полный банк')
        published = specialist_publication.publish(connection, **arguments)
        assert specialist_publication.publish(connection, **arguments) == published
        targets_in_db = connection.execute("""SELECT count(*) AS pairs,count(DISTINCT target.indicator_id) AS indicators
            FROM m5_case_targets target JOIN m5_case_versions version ON version.id=target.case_version_id
            WHERE version.package_id=%s""", (published['package_db_id'],)).fetchone()
        assert targets_in_db == {'pairs': 55, 'indicators': 39}
        assessment_programs.connect(connection, organization_id=organization,
            program_definition_id=published['program_id'], actor_user_id=publisher, operation_id='v23-connect')
        profile = assessment_contexts.create_personalized_profile(connection, user_id=participant,
            assessment_configuration_id=published['configuration_id'],
            organization_context_version_id=old_profile['organization_context_version_id'],
            user_context_version_id=old_profile['user_context_version_id'],
            role_profile_version_id=old_profile['role_profile_version_id'])
    def forbid_current_prompt_lookup():
        raise AssertionError('Оценка должна использовать опубликованный снимок prompts.')

    monkeypatch.setattr(specialist_preparation, 'prompt_snapshot', forbid_current_prompt_lookup)
    for module in (routes, sessions, auth_service):
        monkeypatch.setattr(module, 'get_connection', release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as admin, TestClient(app) as client:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(administrator))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        assignment_id = create_assignment(admin, organization, participant)
        initial_model = client.get(f'/users/{participant}/acquaintance').json()
        assert initial_model['readiness']['briefing'], initial_model['readiness']
        confirm_profile(client, participant, {'answer_1': 'Проверяю заявки и рекомендую способ обработки.',
            'answer_2': 'Сопоставляю данные и условия работы.', 'answer_3': 'Сроки и обещания подтверждает руководитель.'})
        model = client.get(f'/users/{participant}/acquaintance').json()
        profile = {'id': model['late_readiness']['personalized_profile_id']}
        assert model['assignment_execution']['catalog']['version'] == '1.4.7'
        legacy = client.post('/users/assessment/cycles/prepare', json={
            'idempotency_key': 'v23-legacy-entry', 'personalized_profile_id': profile['id'],
            'selected_skills': ['K1', 'K2', 'K3', 'K4']})
        assert legacy.status_code == 409 and legacy.json()['detail'] == 'ASSIGNMENT_ASSESSMENT_REQUIRED'
        path = f'/users/assessment/assignments/{assignment_id}/open'
        response = client.post(path, json={'personalized_profile_id': profile['id']})
        assert response.status_code == 200, response.text
        opened = response.json()
        assert client.post(path, json={'personalized_profile_id': profile['id']}).json() == opened
        assert admin.post(path, json={'personalized_profile_id': profile['id']}).status_code == 403
        assert len(opened['route']) == 9
        assert sum(row['target_count'] for row in opened['route']) == 55
        assert all('targets' not in row for row in opened['route'])
        assert 'Самостоятельное действие' not in json.dumps(opened, ensure_ascii=False)
        assert 'preservation_check' not in json.dumps(opened, ensure_ascii=False)
        # №03Б permits pre-admitted synthetic AS for route-transition checks.
        if finish_author == 'route_only':
            with release_db() as connection:
                connection.execute("UPDATE specialist_assessment_situations SET status='admitted' WHERE assessment_id=%s",
                                   (opened['assessment_id'],))
        for ordinal, situation in enumerate(opened['route']):
            if finish_author != 'route_only':
                if ordinal == 0 and finish_author != 'exhausted':
                    gateway.block_case = 'CASE.SPEC.02'
                    gateway.speakers = ['C1']
                prepared = client.post(f"/users/assessment/started/{opened['assessment_id']}/situations/{situation['as_id']}/prepare")
                assert prepared.status_code == 200, prepared.text
                if finish_author == 'exhausted':
                    assert prepared.json()['current']['status'] == 'failed'
                    assert 'findings' not in prepared.json()['current']
                    with release_db() as connection:
                        attempts = connection.execute('SELECT attempts_json FROM specialist_assessment_situations WHERE as_id=%s',
                                                      (situation['as_id'],)).fetchone()['attempts_json']
                        assert any('Стартовые' in finding for finding in attempts[-1]['findings'])
                    assert sum(':generation:' in key for key, _ in gateway.calls) == 2
                    with release_db() as connection:
                        assert connection.execute('SELECT count(*) AS n FROM specialist_assessment_analysis_jobs').fetchone()['n'] == 0
                    return
                if ordinal == 0:
                    assert gateway.preparation_waiting.wait(timeout=3)
                    try:
                        with ThreadPoolExecutor(max_workers=1) as live_worker:
                            pending = live_worker.submit(client.post,
                                f"/users/assessment/started/{opened['assessment_id']}/situations/{situation['as_id']}/turns",
                                json={'request_id': 'live-during-next-preparation', 'content': 'Что вы вкладываете в слово «быстрее»?', 'recipients': ['C1']})
                            with specialist_preparation.provider_queue.condition:
                                assert specialist_preparation.provider_queue.condition.wait_for(
                                    lambda: bool(specialist_preparation.provider_queue.waiters), timeout=3)
                            with release_db() as connection:
                                saved = connection.execute('SELECT history_json FROM specialist_assessment_situations WHERE as_id=%s',
                                    (situation['as_id'],)).fetchone()['history_json']
                                assert sum(row['id'] == 'live-during-next-preparation' for row in saved) == 1
                            gateway.release_preparation.set()
                            assert pending.result(timeout=5).status_code == 200
                    finally:
                        gateway.release_preparation.set()
                specialist_preparation.drain()
                prepared = client.get(f"/users/assessment/started/{opened['assessment_id']}")
                assert prepared.json()['current']['status'] == 'admitted', (situation['case_id'], prepared.json()['current'])
                if situation['case_id'] == 'CASE.SPEC.01':
                    assert 'M03' in [item['id'] for item in prepared.json()['current']['materials']]
                if exercise_dialogue(client, gateway, opened, situation, finish_author):
                    continue
            with release_db() as connection:
                assert connection.execute('SELECT count(*) AS n FROM specialist_assessment_analysis_jobs').fetchone()['n'] == 0
            submit_path = f"/users/assessment/started/{opened['assessment_id']}/situations/{situation['as_id']}/submit"
            submission = {'request_id': f'v23-final-{ordinal}', 'content': ('Коллеге рекомендую B с проверкой. Заказчику: проверка продолжается, следующий шаг — согласование.'
                if situation['case_id'] == 'CASE.SPEC.02' else 'Сдаю имеющийся частичный результат.')}
            if finish_author != 'route_only' and situation['case_id'] == 'CASE.SPEC.03':
                submission.update(content='Передаю M04 полностью. Сдаю частичный результат.', recipients=['C1'])
            submitted = client.post(submit_path, json=submission)
            assert submitted.status_code == 200, submitted.text
            assert client.post(submit_path, json=submission).json() == submitted.json()
            if finish_author != 'route_only' and situation['case_id'] == 'CASE.SPEC.03':
                with release_db() as connection:
                    stored = connection.execute('SELECT history_json,completion_json FROM specialist_assessment_situations WHERE as_id=%s',
                                                (situation['as_id'],)).fetchone()
                    assert stored['completion_json']['last_participant_turn_id'] == submission['request_id']
                    final_turn = next(index for index, row in enumerate(stored['history_json']) if row['id'] == submission['request_id'])
                    assert any(row.get('material_id') == 'M04' and row['recipients'] == ['C1']
                               for row in stored['history_json'][final_turn+1:])
        assert submitted.json()['status'] == 'awaiting_report'
        with release_db() as connection:
            jobs = connection.execute('SELECT * FROM specialist_assessment_analysis_jobs').fetchall()
            assert len(jobs) == 1
            assert connection.execute('SELECT count(*) AS n FROM m5_cycles').fetchone()['n'] == 1
            assert len(jobs[0]['material_json']) == 9
            assert [item['as_id'] for item in jobs[0]['material_json']] == [item['as_id'] for item in opened['route']]
            assert [item['ordinal'] for item in jobs[0]['material_json']] == list(range(9))
            assert checksum(jobs[0]['material_json']) == jobs[0]['material_checksum']
            output = os.getenv('P4K_ACCEPTANCE_OUTPUT')
            if output:
                rows = connection.execute("""SELECT * FROM specialist_assessment_situations
                    WHERE assessment_id=%s ORDER BY ordinal""", (opened['assessment_id'],)).fetchall()
                receipt = {'database': connection.execute('SELECT current_database() AS name').fetchone()['name'],
                    'publication': published, 'assignment_id': assignment_id, 'assessment': opened,
                    'participant_id': participant, 'profile_id': profile['id'], 'finish_author': finish_author,
                    'analysis_job_count': len(jobs), 'as': []}
                for row in rows:
                    receipt['as'].append({'as_id': str(row['as_id']), 'case': row['source_json']['ref'],
                        'status': row['status'], 'admitted_checksum': row['admitted_checksum'],
                        'completion': row['completion_json'],
                        'attempts': [{'findings': attempt.get('findings'),
                                      'assistant': attempt.get('generation', {}).get('assistant'),
                                      'review': attempt.get('review', {}).get('assistant')}
                                     for attempt in row['attempts_json']],
                        'history': row['history_json']})
                destination = Path(output)
                destination.mkdir(parents=True, exist_ok=True)
                (destination / f'acceptance-{finish_author}.json').write_text(
                    json.dumps(receipt, ensure_ascii=False, indent=2, default=str) + '\n')
