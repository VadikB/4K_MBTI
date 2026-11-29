"""Ordinary student assignment and frozen M4 through HTTP on an owned PostgreSQL stand."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

import pytest


pytestmark = pytest.mark.integration


def test_student_assignment_and_acquaintance_on_owned_stand(test_database_url, tmp_path, monkeypatch):
    from scripts.test_stand import environment

    monkeypatch.setenv('STAND_ADMIN_URL', os.getenv('STAND_ADMIN_URL') or test_database_url)
    state = tmp_path / 'student-stand.json'

    def cli(command):
        checked = subprocess.run([sys.executable, 'scripts/test_stand.py', command, '--state', str(state)],
                                 capture_output=True, encoding='utf-8', errors='replace', timeout=180)
        assert checked.returncode == 0, checked.stdout + checked.stderr

    cli('create')
    try:
        cli('bootstrap')
        isolated = {**environment(json.loads(state.read_bytes())), 'PYTHONUTF8': '1'}
        checked = subprocess.run([sys.executable, __file__, '--internal'], env=isolated,
                                 capture_output=True, encoding='utf-8', errors='replace', timeout=180)
        assert checked.returncode == 0, checked.stdout + checked.stderr
        print(checked.stdout, end='')
    finally:
        cli('destroy')


def _ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def _internal():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import auth_service, questionnaire_sources, routes
    from Api.database import get_connection
    from Api.llm import deepseek_gateway
    from Api.product_cycle_preparation_queue import product_cycle_preparation_queue
    from Api.web_session_service import web_session_service
    from scripts.release_student_pilot import RELEASE_MANIFEST, release
    from tests.unit.test_m5_student_battery_runtime import StudentGateway

    mailbox = []
    auth_service.send_auth_action_email = routes.send_auth_action_email = lambda **message: mailbox.append(message)
    routes.settings.email_provider = 'postmark'
    routes.settings.auth_invitation_token_secret = 'student-test-invitation-secret-only-for-owned-stand'
    routes.settings.app_base_url = 'https://student-test.example.test'
    routes.settings.app_origin_mode = 'public'
    release_manifest = json.loads(RELEASE_MANIFEST.read_bytes())
    ref = release_manifest['program']['assignment_ref']
    gateway = StudentGateway()
    deepseek_gateway.DeepSeekGateway = lambda **_config: gateway
    with get_connection() as connection:
        superadmin_id = connection.execute(
            "INSERT INTO users(full_name,email) VALUES('Синтетический суперадминистратор','superadmin@example.test') RETURNING id"
        ).fetchone()['id']
        program = release(connection, publisher=superadmin_id, principal='synthetic:student-assignment-http')
        foreign_role_id = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
            JOIN assessment_role_profiles r ON r.id=v.role_profile_id
            WHERE r.code='specialist_expert' AND v.status='published'""").fetchone()['id']
        connection.commit()

    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as superadmin:
        superadmin.cookies.set(routes.SESSION_COOKIE_NAME, web_session_service.create_session(superadmin_id))
        for kind, organization_type, name, working in (
            ('university', 'Университет', 'Синтетический университет', True),
            ('college', 'Колледж', 'Синтетический колледж', False),
        ):
            created = _ok(superadmin.post('/users/admin/organizations', json={'code': kind, 'name': name}))
            organization_id = next(row['id'] for row in created['items'] if row['code'] == kind)
            base = f'/users/admin/organizations/{organization_id}'
            admin_email = f'{kind}-admin@example.test'
            _ok(superadmin.post(base + '/admins', json={'email': admin_email, 'full_name': 'Тестовый Администратор'}))
            email = f'{kind}-student@example.test'
            full_name = 'Участник Синтетический ' + name
            member = {'email': email, 'full_name': full_name}
            assert superadmin.post(base + '/members', json=member).status_code == 422
            _ok(superadmin.put(base + '/assessment-program', json={
                'program_definition_id': program['program_id'], 'operation_id': f'connect-{kind}',
            }))
            with get_connection() as connection:
                admin_id = connection.execute('SELECT id FROM users WHERE email=%s', (admin_email,)).fetchone()['id']
            with TestClient(app) as admin, TestClient(app) as participant:
                admin.cookies.set(routes.SESSION_COOKIE_NAME, web_session_service.create_session(admin_id))
                connection = _ok(admin.get(base + '/assessment-program'))['connection']
                assert [(role['code'], role['version_id']) for role in connection['roles']] == [
                    ('student', program['role_ref']['id']),
                ]
                _ok(admin.post(base + '/members', json=member))
                with get_connection() as db:
                    user_id = db.execute('SELECT id FROM users WHERE email=%s', (email,)).fetchone()['id']
                questionnaire = questionnaire_sources.parse_csv(Path(
                    'assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv'
                ).read_text(encoding='utf-8'))['answers']
                questionnaire['C01'].update(name=name, organization_type=organization_type,
                                            activity_description='Учебные программы и совместные проекты')
                questionnaire.pop('C02b', None)
                preview = _ok(admin.post(base + '/questionnaire/preview', json={
                    'channel': 'product_form', 'assignment_ref': ref, 'idempotency_key': f'draft-{kind}',
                    'answers': questionnaire,
                }), 201)
                revision = _ok(admin.post(base + f"/questionnaire/{preview['id']}/confirm", json={}))
                assert revision['status'] == 'confirmed'
                invitation = _ok(admin.post(base + '/personal-invitations', json={
                    'emails': [email], 'assignment_ref': ref, 'operation_id': f'invite-{kind}',
                }))['items'][0]
                assert invitation['outcome'] == 'accepted', invitation
                invitation_token = parse_qs(urlsplit(mailbox[-1]['action_url']).query)['invite'][0]
                role_payload = {'user_ids': [user_id], 'assignment_ref': ref,
                                'operation_id': f'wrong-role-{kind}', 'role_profile_version_id': foreign_role_id}
                rejected = admin.post(base + '/assessment-assignments', json=role_payload)
                assert (rejected.status_code, rejected.json()['detail']) == (409, 'PROGRAM_ROLE_NOT_AVAILABLE')
                role_payload.update(operation_id=f'assign-{kind}', role_profile_version_id=program['role_ref']['id'])
                assignment = _ok(admin.post(base + '/assessment-assignments', json=role_payload))['items'][0]
                assert assignment['status'] == 'assigned'

                auth = {'email': email, 'organization_invitation_token': invitation_token}
                assert _ok(participant.post('/users/auth/email/request-link', json=auth))['auth_mode'] == 'verification_pending'
                verification = parse_qs(urlsplit(mailbox[-1]['action_url']).query)['token'][0]
                _ok(participant.post('/users/auth/email/confirm', json={'token': verification}))
                registered = _ok(participant.post('/users/auth/email/password-register', json={
                    **auth, 'password': 'SyntheticPass1!', 'password_confirm': 'SyntheticPass1!',
                    'verification_token': verification,
                }))
                assert registered['agent']['stage'] == 'acquaintance'
                path = f'/users/{user_id}/acquaintance'
                state = _ok(participant.get(path))
                assert state['readiness']['organization_kind'] == kind
                briefing = state['readiness']['briefing']
                assert briefing['question_schema'] == questionnaire_sources.student_question_schema()
                provided = {field['key']: field['value'] for field in briefing['provided_participant_fields']}
                assert provided['full_name'] == full_name and provided['role'] == 'Студент'
                assert 'position' not in provided
                assert participant.put(path + '/answers', json={'answers': {}, 'confirm': True}).status_code == 409
                _ok(participant.post(path + '/consent', json={'version': briefing['consent_version']}))
                answers = {'answer_5': 'Стажировка в библиотеке, сверял списки'} if working else {}
                _ok(participant.put(path + '/answers', json={'answers': answers, 'confirm': True}))
                resolved = _ok(participant.post(path + '/resolve-profile'))
                assert resolved['late_readiness']['status'] == 'ready_to_prepare'
                profile_id = resolved['late_readiness']['personalized_profile_id']
                readback = _ok(participant.get(path))
                assert readback['assignment_id'] == assignment['assignment_id']
                assert readback['late_readiness']['personalized_profile_id'] == profile_id
                assert readback['mandatory_complete'] and readback['state']['answers_json'] == answers
                with get_connection() as db:
                    profile = db.execute('''SELECT p.*,uc.identity_json FROM assessment_personalized_profiles p
                        JOIN assessment_user_context_versions uc ON uc.id=p.user_context_version_id WHERE p.id=%s''',
                        (profile_id,)).fetchone()
                content = profile['content_json']
                assert profile['identity_json'] == {'full_name': full_name}
                assert full_name not in json.dumps(content, ensure_ascii=False)
                assert profile['assessment_configuration_id'] == program['configuration_id']
                assert profile['role_profile_version_id'] == program['role_ref']['id']
                assert content['organization_context']['organization_type'] == organization_type
                context = content['user_context']
                assert 'position_or_status' not in context
                assert ('additional_information' in context) == working
                assert [item['raw_answer'] for item in context['acquaintance_answers']['items']] == list(answers.values())
                print(f'{kind}: invitation=accepted, wrong_role=409, assignment={assignment["assignment_id"]}, profile={profile_id}',
                      flush=True)

                operation_id = f'student-prepare-{kind}'
                queued = _ok(participant.post('/users/assessment/cycles/prepare', json={
                    'idempotency_key': operation_id, 'selected_skills': ['K1', 'K2', 'K3', 'K4'],
                    'personalized_profile_id': profile_id,
                }), 202)
                assert queued['operation_id'] == operation_id
                job = product_cycle_preparation_queue._claim()
                assert job['operation_id'] == operation_id
                product_cycle_preparation_queue._process(job)
                operation = _ok(participant.get(f'/users/assessment/cycles/preparation/{operation_id}'))
                assert operation['status'] == 'completed', operation
                prepared = _ok(participant.get(path))['prepared_plan']
                assert prepared['start_readiness']['can_start'], prepared['start_readiness']
                assert [item['case_id'] for item in prepared['plan']['route']] == release_manifest['case_order']
                cycle_id = prepared['cycle_id']
                opened = _ok(participant.post('/users/assessment/cycles/start', json={
                    'cycle_id': cycle_id, 'idempotency_key': f'student-start-{kind}',
                }), 201)
                card = opened['runtime']['current_situation']
                assert card['status'] == 'active' and card['participant_payload']['initial_materials']
                with get_connection() as db:
                    frozen = db.execute('''SELECT started_at,execution_manifest_json,catalog_ref_json,personalized_profile_id
                        FROM m5_cycles WHERE cycle_id=%s AND assignment_id=%s''',
                        (cycle_id, assignment['assignment_id'])).fetchone()
                assert frozen['personalized_profile_id'] == profile_id and frozen['started_at']
                catalog_ref = frozen['catalog_ref_json']
                assert (catalog_ref['version'], catalog_ref['checksum']) == (
                    release_manifest['catalog_version'], program['catalog_manifest_checksum'],
                )
                assert {key: value['case_version'] for key, value in catalog_ref['case_sources'].items()} == {
                    case_id: 'v0.2-pilot.1' for case_id in release_manifest['case_order']
                }
                assert [catalog_ref['case_sources'][case_id]['case_version_db_id']
                        for case_id in release_manifest['case_order']] == program['case_ids']
                assert catalog_ref['runtime_rule_ref']['artifact_version'] == '1.11.1'
                assert {case['runtime_rule_ref']['version'] for case in catalog_ref['case_sources'].values()} == {'1.11.1'}
                assert (catalog_ref['scenario_ref']['version'], catalog_ref['review_package']['version']) == ('1.12.0', '8.0.0')
                runtime_refs = frozen['execution_manifest_json']['runtime_refs']
                assert runtime_refs['selected_role_ref']['code'] == 'student'
                assert runtime_refs['catalog_ref'] == catalog_ref
                receipt = _ok(participant.get(f'/users/assessment/cycles/{cycle_id}/runtime'))
                assert receipt['current_situation']['participant_payload'] == card['participant_payload']
                print(f'{kind}: cycle={cycle_id}, first_card={card["assessment_situation_id"]}', flush=True)


if __name__ == '__main__' and sys.argv[1:] == ['--internal']:
    _internal()
