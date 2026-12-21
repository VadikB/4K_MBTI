"""W4/W6 в Full verification. Вызывается отдельно от общей PostgreSQL-матрицы."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
from threading import Thread
from time import monotonic, sleep

from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import pytest
import uvicorn

from Api import routes
from Api.assessment import assignment, one_reply, one_reply_templates, storage, worker
from Api.llm.contracts import LlmGatewayError
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_one_reply_journey_db import drive, read
from tests.integration.test_one_reply_ui_presentation_w02_db import _publish_release
from tests.one_reply_stand import ANSWERS, controlled_as, issue, or_db, organization  # noqa: F401
from tests.one_reply_support import FUNCTION, explicit_json_instruction


ROOT = Path(__file__).resolve().parents[2]
EDITED = 'Сверяю задания и согласую сроки. 🚀\n' * 39 + 'Итог утверждает руководитель.'
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get('GITHUB_ACTIONS') != 'true', reason='W6 выполняется в Full verification'),
]


@contextmanager
def live_http(app):
    app.mount('/web', StaticFiles(directory=ROOT / 'web'), name='web')
    app.mount('/favicons', StaticFiles(directory=ROOT / 'web/favicons'), name='favicons')
    app.add_api_route('/', lambda: FileResponse(ROOT / 'web/index.html'), methods=['GET'])
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level='error', timeout_graceful_shutdown=5))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started:
                assert thread.is_alive() and monotonic() < deadline, 'HTTP API не запустился'
                sleep(0.05)
            yield f'http://127.0.0.1:{port}'
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive(), 'HTTP API не остановился'


def assert_rolled_back(s):
    with s.connect() as c:
        row = c.execute('SELECT status,profile_id,plan_json,plan_checksum FROM assessments WHERE assessment_id=%s',
                        (s.identity,)).fetchone()
        assert row == dict(status='awaiting_profile', profile_id=None, plan_json=None, plan_checksum=None)
        survivors = c.execute('''SELECT
          (SELECT count(*) FROM assessment_personalized_profiles WHERE user_id=%s) AS profiles,
          (SELECT count(*) FROM participant_acquaintance_confirmations WHERE user_id=%s) AS confirmations,
          (SELECT count(*) FROM assessment_situations WHERE assessment_id=%s) AS situations,
          (SELECT count(*) FROM assessment_work WHERE assessment_id=%s) AS work''',
                              (s.participant, s.participant, s.identity, s.identity)).fetchone()
        assert survivors == dict(profiles=0, confirmations=0, situations=0, work=0)
    state = payload(s.owner.get(f'/users/{s.participant}/acquaintance'))['state']
    assert state['answers_confirmed_at'] is None
    assert state['answers_json'] == dict(ANSWERS, answer_2=EDITED)


def run_browser(s, provider, tmp_path):
    browser_env = {name: os.environ[name] for name in ('PATH', 'HOME', 'PLAYWRIGHT_BROWSERS_PATH')
                   if name in os.environ}
    outcome = tmp_path / 'chromium.json'
    with live_http(s.app) as origin, subprocess.Popen(
        ['node', 'tests/w02_live_chromium.mjs'], cwd=ROOT, env=dict(browser_env, TMPDIR=str(tmp_path)),
        stdin=subprocess.PIPE, encoding='utf-8', start_new_session=True,
    ) as browser:
        try:
            browser.stdin.write(json.dumps({
                'origin': origin, 'cookieName': routes.SESSION_COOKIE_NAME,
                'session': s.owner.cookies.get(routes.SESSION_COOKIE_NAME),
                'assignment': s.assignment, 'assessment': s.identity, 'participant': s.participant,
                'position': FUNCTION, 'original': list(ANSWERS.values()), 'edited': EDITED,
                'outcome': str(outcome), 'control': str(tmp_path),
            }))
            browser.stdin.close()
            rollback = tmp_path / 'rollback-verified'
            deadline = monotonic() + 120
            while browser.poll() is None:
                assert monotonic() < deadline, 'Chromium не завершил W6 за отведённое время'
                if (tmp_path / 'check-rollback').exists() and not rollback.exists():
                    assert_rolled_back(s)
                    rollback.touch()
                drive(s, ['prepare', 'review'], provider)
                sleep(0.1)
            assert browser.returncode == 0, 'Chromium не завершил сценарий W6'
        finally:
            if browser.poll() is None:
                browser.terminate()
                try:
                    browser.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    browser.kill()
                    browser.wait(timeout=8)
    return json.loads(outcome.read_text(encoding='utf-8'))


def test_w02_chromium_postgresql_worker(or_db, monkeypatch, tmp_path):
    program = _publish_release(or_db, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, 'w02-live')
        payload(s.admin.post(s.path + '/members', json={
            'email': 'training-member@example.test', 'full_name': 'Синтетический участник',
            'role_description': FUNCTION, 'job_instructions': 'Проверяет заявки и согласует сроки.',
        }))
        with s.connect() as c:
            pg_major = c.info.server_version // 10000
            initial = c.execute('SELECT assessment_id FROM assessments WHERE assignment_id=%s',
                                (s.assignment,)).fetchone()
        s.identity = str(initial['assessment_id'])
        s.url = f'/users/assessment/{s.identity}'

        original_freeze = assignment.freeze_confirmed
        injected = False

        def fail_first_freeze(connection, **kwargs):
            nonlocal injected
            original_freeze(connection, **kwargs)
            if not injected:
                injected = True
                raise ValueError('W02_SYNTHETIC_FREEZE_ROLLBACK')

        monkeypatch.setattr(assignment, 'freeze_confirmed', fail_first_freeze)
        reviews = []
        review_format_fixed = tmp_path / 'review-format-fixed'
        original_messages = worker.messages

        def review_messages(source, kind, **kwargs):
            messages = original_messages(source, kind, **kwargs)
            if kind == 'review' and not review_format_fixed.exists():
                system = json.loads(messages[0]['content'])
                system['instruction'] = source['prompts']['texts']['review']
                system.pop('response_example')
                messages[0]['content'] = json.dumps(system, ensure_ascii=False)
            return messages

        monkeypatch.setattr(worker, 'messages', review_messages)

        def provider(messages, job):
            assert one_reply.synthetic()
            if job['kind'] == 'review':
                with s.connect() as c:
                    current = storage.assessment(c, s.identity)
                    situation = c.execute('''SELECT position,presented_at,input_json FROM assessment_situations
                        WHERE assessment_id=%s AND situation_id=%s''', (s.identity, job['situation_id'])).fetchone()
                if situation['position'] == 0:
                    assert current['started_at'] is None and situation['presented_at'] is None
                    reviews.append((job['id'], checksum(job['payload']['candidate']),
                                    current['profile_id'], current['plan_checksum']))
                    if len(reviews) == 1:
                        assert not explicit_json_instruction(messages)
                        source = situation['input_json']
                        contract = source['provider']
                        sent = {key: contract[key] for key in ('provider', 'endpoint', 'model')}
                        sent.update(parameters=source['request_parameters'], messages=messages)
                        raise LlmGatewayError('Synthetic HTTP rejection', sent=sent, provider={
                            'http_status': 400, 'transport_attempts': [{'outcome': 'http_error', 'status': 400}],
                        })
            assert explicit_json_instruction(messages)
            return controlled_as(messages, job)

        browser = run_browser(s, provider, tmp_path)
        assert injected and (tmp_path / 'rollback-verified').is_file()
        first_review, repeated_review = reviews
        assert first_review == repeated_review
        with s.connect() as c:
            after = storage.assessment(c, s.identity)
            assert after['assignment_id'] == s.assignment
            assert (after['profile_id'], after['plan_checksum']) == first_review[2:]
            plan = after['plan_json']
            assert plan['one_reply_context'] == one_reply_templates.W02_ROLE
            context = plan['profile']['content']['user_context']
            assert context['decision_situations'] == EDITED and 'one_reply_mandate' not in context
            counts = c.execute('''SELECT
                (SELECT count(*) FROM organization_assessment_assignments WHERE recipient_user_id=%s) AS assignments,
                (SELECT count(*) FROM assessments WHERE owner_user_id=%s) AS assessments,
                (SELECT count(*) FROM assessment_personalized_profiles WHERE user_id=%s) AS profiles''',
                               (s.participant, s.participant, s.participant)).fetchone()
            assert counts == dict(assignments=1, assessments=1, profiles=1)
            first = c.execute('''SELECT situation_id,case_id,state,admission_json,presented_at
                FROM assessment_situations WHERE assessment_id=%s AND position=0''', (s.identity,)).fetchone()
            assert first['state'] == 'closed' and first['presented_at'] is not None
            assert first['case_id'] == plan['route'][0]['case']['id'] == 'CASE.SPEC.01'
            assert first['admission_json']['admitted']
            work = c.execute('''SELECT id,kind,state,attempt FROM assessment_work WHERE situation_id=%s
                AND kind IN ('prepare','review') ORDER BY kind''', (first['situation_id'],)).fetchall()
            prepare, review = work
            assert (prepare['kind'], prepare['state'], prepare['attempt']) == ('prepare', 'completed', 1)
            assert (review['id'], review['kind'], review['state'], review['attempt']) == (
                first_review[0], 'review', 'completed', 2)
            attempts = c.execute('''SELECT disposition,error_code,response_json->'provider'->'http_status' AS http_status
                FROM assessment_llm_attempts WHERE work_id=%s''', (review['id'],)).fetchall()
            rejected, = [attempt for attempt in attempts if attempt['disposition'] == 'rejected']
            assert len(attempts) == 2 and any(attempt['disposition'] == 'applied' for attempt in attempts)
            assert (rejected['error_code'], rejected['http_status']) == ('AS_REVIEW_PROVIDER_FAILED', 400)
            recovery, = c.execute('''SELECT actor_kind,actor_user_id FROM assessment_recovery_receipts
                WHERE work_id=%s''', (review['id'],)).fetchall()
            assert recovery == dict(actor_kind='participant', actor_user_id=s.participant)

        view = read(s)
        assert view['assessment_id'] == s.identity and view['assignment_id'] == s.assignment
        assert view['accepted_answers'] == 1 and view['planned_total'] == len(plan['route']) == 8
        assert view['position'] == 1 and view['current_situation']['state'] == 'ready' and view['state'] == 'between'
        receipt = {
            **browser, **counts, 'postgresql_major': pg_major, 'same_assessment': True,
            'same_candidate': True, 'same_frozen_plan': True, 'rollback_verified': True,
            'planned_situations': len(plan['route']), 'first_prepares': prepare['attempt'],
            'first_reviews': review['attempt'], 'first_recoveries': 1,
            'review_http_status': rejected['http_status'], 'accepted_answers': view['accepted_answers'],
            'external_calls': 0,
        }
        (tmp_path / 'w02-live.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
