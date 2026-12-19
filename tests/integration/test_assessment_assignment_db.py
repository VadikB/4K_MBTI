"""The ordinary publication, assignment and M4 confirmation persist an Assessment."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

import pytest
from psycopg import Cursor
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from Api import auth_service, database, m8_results, routes, specialist_publication, support_preparation
from Api.assessment import assignment as assessment_assignment
from Api.assessment import compiled_as, m6, m6_input, passport, report, results, runtime, total, worker
from Api.assessment import routes as assessment_routes
from Api import web_session_service as sessions
from Api.config import settings
from Api.llm.contracts import LlmGatewayError
from Api.m5_case_runtime import checksum
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from tests.assessment_assignment_fixtures import confirm_profile, create_assignment, payload
from tests.assessment_assignment_fixtures import release_db, seed_baseline
from tests.assessment_incident_fixtures import verify_incident_position
from tests.assessment_report_fixture import ControlledReportGateway
from tests.integration.test_assessment_m6_db import evaluate_linked, fanout, pairs
from tests.integration.test_assessment_runtime_db import command, drain

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


# Physical Cycle/Session tables identified as DELETE in L01, plus historical
# preparation ledgers and both historical access layouts. Shared case catalogs,
# auth sessions and C56/C67 remain.
_RETIRED_RELATIONS = re.compile(r"\b(?:" + "|".join("""
m5_cycles m5_cycle_sessions m5_cycle_time_intervals m5_assessment_situations
m5_admission_decisions m5_dialogue_turns m5_scenario_events m5_scenario_states m5_rule_decisions
m5_effect_applications m5_semantic_operations m5_ai_attempts m5_turn_operations m5_qa_overrides
m5_c45_handoffs m5_c54_receipts m5_runtime_lab_runs assessment_answer_drafts user_sessions
session_cases session_skills session_case_skills session_skill_assessments
session_case_indicators session_case_skill_analysis session_indicator_assessments
session_case_indicator_evidence assessment_analysis_jobs assessment_shadow_evaluation_runs
case_set_reuse_audits m6_assessment_requests m6_assessment_request_keys m6_assessment_attempts
m6_assessment_revisions m6_indicator_assessments m6_indicator_assessment_revisions
m6_no_assessment_revisions m6_c54_revisions m6_processing_requests m6_request_keys
m6_processing_attempts m6_analysis_revisions m6_evidence_bundles m6_bundle_revisions
m6_cycle_calculations m7_return_absence_events m7_return_commands m7_clarification_decisions
m7_clarification_keys m7_clarification_deliveries m7_clarification_responses
m7_completion_commands m7_transition_events m7_finalization_outbox m7_continuation_intents
m7_additional_session_keys m7_c46_revisions m7_cycle_plans m7_plan_revisions
m7_plan_request_keys m7_next_as_requests m7_route_decisions m7_route_assignments
m7_route_positions m7_route_position_as_history m7_as_replacement_operations m10_pipeline_runs
m10_report_claims m10_pipeline_revisions m10_processing_recoveries m8_result_keys
m8_published_reports m8_report_correction_candidates m8_report_corrections
m8_report_access_revisions m8_report_access_recipients m8_cycle_report_access m8_cycle_report_recipients
m8_report_access_revisions_legacy_audit m8_report_access_recipients_legacy_audit
m8_cycle_report_access_legacy_audit m8_cycle_report_recipients_legacy_audit
assessment_preparation_jobs assessment_preparation_batches assessment_preparation_batch_items
product_cycle_preparation_operations internal_cycle_review_runs
""".split()) + r")\b", re.IGNORECASE)


def assessment_sql_cursor(observe):
    class AssessmentCursor(Cursor):
        def execute(self, query, *args, **kwargs):
            statement = query.as_string(self) if hasattr(query, "as_string") else query
            if isinstance(statement, bytes):
                statement = statement.decode()
            observe(statement, set(_RETIRED_RELATIONS.findall(statement)))
            return super().execute(query, *args, **kwargs)

    return AssessmentCursor


@pytest.fixture
def guard_assessment_sql():
    seen = []
    violations = set()

    def observe(statement, relations):
        if relations:
            violations.update(relations)
            raise AssertionError(f"Assessment accessed historical relations {sorted(relations)}")
        seen.append(statement)

    cursor = assessment_sql_cursor(observe)

    def wrap(connect):
        @contextmanager
        def guarded_connection():
            with connect() as connection:
                connection.cursor_factory = cursor
                yield connection
        return guarded_connection

    yield wrap
    assert not violations
    assert any("assessment_work" in statement for statement in seen)
    assert any("assessment_situations" in statement for statement in seen)


def _set_legacy_flags(monkeypatch, enabled):
    for name in ('assessment_compiled_as_enabled', 'assessment_as_review_catalog_enabled',
                 'assessment_m6_addressable_enabled'):
        monkeypatch.setattr(settings, name, enabled)


def _assert_frozen_mechanism(plan):
    assert 'test_research' not in plan
    assert plan['as_prompt_package'] == passport.prompts('2.7.1')['ref']
    assert plan['m6_mechanism'] == m6_input.prompt_package('3.8.3')['ref']
    for entry in plan['route']:
        structure = entry['as_structure']
        assert structure['passport_checksum'] == checksum(entry['source']['passport'])
        if plan['program']['code'] == 'specialist_pilot':
            projection = compiled_as._PACKAGE / 'projection.json'
            assert projection.parent.name == '1.2.0'
            assert structure['source']['checksum'] == sha256(projection.read_bytes()).hexdigest()


def _controlled_as(messages, job):
    body = json.loads(messages[0]['content'])
    if job['kind'] == 'prepare':
        response = {
            'scene': 'Условная сцена',
            'assignment': 'Тестовое поручение',
            'materials': {item['id']: f"Тестовый материал {item['id']}"
                          for item in body['spec']['demand']['items']},
        }
    elif job['kind'] == 'review':
        response = {'answers': [{'id': q['id'], 'result': 'clear'} for q in body['questions']]}
    elif job['kind'] == 'dialogue':
        context = body['action']
        response = {'intent': 'continue', 'actions': []}
        if context['phase'] == 'after_participant':
            rule = next((key for key, value in context['allowed_actions'].items() if value['mode'] == 'reply'), None)
            if rule:
                turn = context['current_turn']
                response['actions'].append({'rule_id': rule, 'basis': [{'history_id': turn['id'], 'quote': turn['text']}]})
    elif job['kind'] == 'character':
        response = {'text': 'Управляемая реплика для проверки диалога.', 'refs': []}
    else:
        raise AssertionError(job['kind'])
    return {'content': json.dumps(response, ensure_ascii=False), 'provider': {'controlled': True},
            'sent': {'messages': messages}}


def _controlled_m6(messages, job):
    """Run the actual M6 validator over synthetic participant turns."""
    source = json.loads(messages[1]['content'].splitlines()[-1])
    observation = source.get('observation', {})
    conditional = observation.get('conditional')
    if conditional is not None and conditional['status'] == 'absent':
        boundary = observation['boundary_history_id']
        assert boundary in source['allowed_refs']['history_ids']
        assert conditional['event_ids'] and not conditional['candidate_history_ids']
        value = {
            'decision': 'no_opportunity',
            'opportunity': {'status': 'absent', 'basis': 'Нет подтверждённого события до границы эпизода.',
                            'history_ids': [boundary]},
            'action_proof': {'manifestation': 'none', 'object_identified': False},
            'fragments': [],
            'rationale': 'Короткий контролируемый маршрут не предоставил условную возможность.',
        }
        return {'content': json.dumps(value, ensure_ascii=False), 'sent': {'messages': messages}}
    response = evaluate_linked(messages, job)
    if source['as']['case']['id'] == 'CASE.STUD.04':
        value = json.loads(response['content'])
        value.update(decision='insufficient_data',
                     opportunity={**value['opportunity'], 'status': 'unknown'},
                     action_proof={'manifestation': 'partial', 'object_identified': False},
                     rationale='Одна синтетическая реплика не подтверждает полное учебное событие.')
        response['content'] = json.dumps(value, ensure_ascii=False)
    return response


def _assert_conditional_outcomes(packet, pair_rows, result, *, is_specialist):
    expected = ({('CASE.SPEC.03', 'K2.I08'), ('CASE.SPEC.04', 'K3.I10'), ('CASE.SPEC.04', 'K3.I11')}
                if is_specialist else {('CASE.STUD.04', 'K3.I10'), ('CASE.STUD.04', 'K3.I11')})
    boundaries = {}
    for pair in pair_rows:
        source = pair['input_json']
        observation = source.get('observation', {})
        conditional = observation.get('conditional')
        if conditional is not None:
            pair_key = (source['as']['case']['id'], pair['indicator_id'])
            assert conditional['status'] == 'absent', (pair_key, conditional)
            assert not conditional['candidate_history_ids']
            boundaries[pair_key] = observation['boundary_history_id']
    assert set(boundaries) == expected

    absent_records = {}
    for situation in packet['closed_as']:
        for record in situation['records']:
            value = record['result_json']['result']
            if value['outcome'] == 'no_opportunity':
                key = (situation['case_id'], record['indicator_id'])
                assert value['level'] is None and not value['fragments']
                assert value['opportunity']['status'] == 'absent'
                assert value['opportunity']['history_ids'] == [boundaries[key]]
                absent_records[key] = record['id']
    assert set(absent_records) == expected
    absent_ids = set(absent_records.values())
    assert {row['revision_id'] for row in result['non_numeric_observations']
            if row['outcome'] == 'no_opportunity' and row['level'] is None} == absent_ids

    contributions = {item['indicator_id']: item for item in result['indicator_contributions']}
    assert all(absent_ids.isdisjoint(item['included_revision_ids']) for item in contributions.values())
    conditional_ids = {indicator for _, indicator in expected}
    absent_only = conditional_ids - contributions.keys()
    assert absent_only == {'K3.I10', 'K3.I11'}
    reasons = result['coverage']['cycle_plan']['admissible_contributions']['missing_reasons']
    assert all(reasons[indicator] == 'no_opportunity' for indicator in absent_only)
    if is_specialist:
        spec08, = [situation for situation in packet['closed_as'] if situation['case_id'] == 'CASE.SPEC.08']
        numeric, = [record for record in spec08['records'] if record['indicator_id'] == 'K2.I08']
        assert numeric['result_json']['result']['outcome'] == 'level'
        assert contributions['K2.I08']['included_revision_ids'] == [numeric['id']]
    return absent_only


def _assert_observation_report(saved_report, absent_only, monkeypatch):
    public = saved_report['c67']
    partial = public['partial_result']
    assert partial['plan_completed'] and partial['observation_limited']
    insufficient, = [reason['message'] for reason in partial['limitation_reasons']
                     if reason['code'] == 'observation_missing']
    recorded_projection = []
    render_typst = m8_results.render_typst_report

    def observe_pdf(payload, template):
        recorded_projection.append(payload)
        return render_typst(payload, template)

    with monkeypatch.context() as environment:
        environment.setattr(m8_results, 'render_typst_report', observe_pdf)
        pdf = m8_results.render_pdf(saved_report)
    assert pdf.startswith(b'%PDF')
    text = ' '.join(' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages).split())
    assert insufficient in text
    projection, = recorded_projection
    axes = {(radar['competency_id'], axis['name']): axis for radar in projection['radars'] for axis in radar['axes']}
    affected = [skill for skill in public['skills']
                if absent_only.intersection(skill['presentation']['missing_indicator_ids'])]
    assert affected
    for skill in affected:
        axis = axes[(skill['competency_id'], skill['skill_name'])]
        score = (skill.get('score') or {}).get('value')
        assert axis['current'] == score
        assert axis['partial'] == (skill['outcome'] == 'partial_score')
        if score is None:
            assert axis['score'] == '—'


def _case_for_work(connect, job):
    with connect() as connection:
        return connection.execute("""SELECT case_id,presented_at FROM assessment_situations
            WHERE situation_id=%s""", (job['situation_id'],)).fetchone()


def _review_attempts(connection, identity, case_id):
    return connection.execute("""SELECT w.id,w.payload,w.state,a.disposition,a.error_code,a.messages_json
        FROM assessment_llm_attempts a
        JOIN assessment_work w ON w.id=a.work_id
        JOIN assessment_situations s ON s.situation_id=w.situation_id
        WHERE w.assessment_id=%s AND w.kind='review' AND s.case_id=%s
        ORDER BY (w.payload->>'generation')::int,a.created_at,a.id""", (identity, case_id)).fetchall()


def _addressed_review_provider(connect, case_id):
    def provider(messages, job):
        if job['kind'] not in {'prepare', 'review'}:
            return _controlled_as(messages, job)
        situation = _case_for_work(connect, job)
        if situation['case_id'] != case_id:
            return _controlled_as(messages, job)
        assert situation['presented_at'] is None

        payload = json.loads(messages[0]['content'])
        generation = job['payload']['generation']
        if job['kind'] == 'prepare':
            if generation == 1:
                return _controlled_as(messages, job)
            assert generation == 2
            assert payload['response_schema']['properties']['materials']['required'] == ['P00']
            retained = payload['retained_content_for_consistency']['materials']
            assert 'P00' not in retained and retained
            content = {'materials': {'P00': 'Исправленная синтетическая вводная'}}
        else:
            ids = [question['id'] for question in payload['questions']]
            content = {'answers': [{'id': key, 'result': 'clear'} for key in ids]}
            if generation == 1:
                material = next(answer for answer in content['answers'] if answer['id'] == 'materials')
                material.update(result='conflict', refs=['A-P00', 'P-P00'], reason='Требование к вводной нарушено')
                if job['attempt'] == 1:
                    assert len(ids) == 6
                    context = next(answer for answer in content['answers'] if answer['id'] == 'professional_context')
                    context.update(result='conflict', refs=['A-P00', '/Сценарий/Материалы/0/Условия подготовки'],
                                   reason='Нужно проверить адрес источника')
                else:
                    assert job['attempt'] == 2 and ids == ['professional_context', 'materials']
                    feedback = json.loads(messages[-1]['content'].rsplit('\n', 1)[1])
                    context = next(issue for issue in feedback['issues'] if issue['id'] == 'professional_context')
                    assert context['field'] == 'refs' and 'A-P00' in context['allowed_refs']
                    assert '/Сценарий/Материалы/0/Условия подготовки' not in context['allowed_refs']
            else:
                assert generation == 2 and job['attempt'] == 1 and len(ids) == 6
                assert payload['sources']['A-P00']['value'] == 'Исправленная синтетическая вводная'
        return {'content': json.dumps(content, ensure_ascii=False), 'provider': {'controlled': True},
                'sent': {'messages': messages}}

    return provider


def _verify_addressed_review_readback(connection, identity, case_id):
    first, confirmation, revised = _review_attempts(connection, identity, case_id)
    assert [row['disposition'] for row in (first, confirmation, revised)] == ['rejected', 'applied', 'applied']
    assert first['id'] == confirmation['id'] != revised['id']
    old_candidate = first['payload']['candidate']
    revised_candidate = revised['payload']['candidate']
    assert revised_candidate['items'] == {**old_candidate['items'], 'P00': 'Исправленная синтетическая вводная'}
    request = json.loads(first['messages_json'][0]['content'])
    material = next(question for question in request['questions'] if question['id'] == 'materials')
    assert {'P-P00', 'A-P00'} <= set(material['allowed_refs'])


def _reject_changed_review_snapshot(release_db, identity, now):
    def claim_next(kind):
        with release_db() as connection:
            waiting = connection.execute("""SELECT w.id FROM assessment_work w
                JOIN assessment_situations s ON s.situation_id=w.situation_id
                WHERE w.assessment_id=%s AND w.kind=%s AND w.state='queued' AND s.case_id='CASE.SPEC.02'""",
                                         (identity, kind)).fetchone()
            return worker.claim(connection, waiting['id'], at=now)

    def omit_question(messages, job):
        response = _controlled_as(messages, job)
        body = json.loads(response['content'])
        body['answers'] = [item for item in body['answers'] if item['id'] != 'materials']
        return {**response, 'content': json.dumps(body)}

    worker.process(release_db, claim_next('prepare'), _controlled_as, at=now)
    review = claim_next('review')
    worker.process(release_db, review, omit_question, at=now)
    with release_db() as connection:
        retry = connection.execute("SELECT payload FROM assessment_work WHERE id=%s", (review['id'],)).fetchone()
        feedback = retry['payload']['review_repair']
        assert feedback['question_ids'] == ['materials'] and len(feedback['accepted']) == 5
        connection.execute("""UPDATE assessment_work SET payload=jsonb_set(payload,'{review_repair,snapshot}',
            to_jsonb(%s::text)) WHERE id=%s""", ('f' * 64, review['id']))

    provider_calls = []

    def unexpected_provider(messages, job):
        provider_calls.append(job['id'])
        return _controlled_as(messages, job)

    worker.process(release_db, claim_next('review'), unexpected_provider, at=now)
    assert provider_calls == []


def _verify_blocked_addressed_review(release_db, identity, participant, client, superadmin, monkeypatch, failure):
    now = datetime.now(timezone.utc)
    protected = 'SYNTHETIC_PROTECTED_REVIEW_ANSWER'
    old_claim = []
    worker.dispatcher.stop()
    monkeypatch.setattr(worker.dispatcher, 'notify', lambda: None)

    def provider(messages, job):
        if job['kind'] != 'review' or _case_for_work(release_db, job)['case_id'] != 'CASE.SPEC.02':
            return _controlled_as(messages, job)
        if job['attempt'] == 1:
            old_claim.append(job)
            raise LlmGatewayError('Синтетический временный сбой', sent={'messages': messages},
                                  provider={'transport_attempts': [{'outcome': 'http_error', 'status': 503}]})
        payload = json.loads(messages[0]['content'])
        questions = payload['questions']
        assert len(questions) == (6 if job['attempt'] == 2 else 0)
        answers = [{'id': question['id'], 'result': 'clear'} for question in questions]
        answers.append({'id': protected, 'result': 'clear'})
        return {'content': json.dumps({'answers': answers}), 'provider': {'controlled': True},
                'sent': {'messages': messages}}

    with release_db() as connection:
        runtime.prepare(connection, identity, participant, at=now)
    drain(release_db, provider=provider, at=now)
    with release_db() as connection:
        first = command(connection, identity, participant, 'a02-start', {'kind': 'start'}, at=now)
        assert first['current_situation']['case_id'] == 'CASE.SPEC.01'
        command(connection, identity, participant, 'a02-first-submit', {
            'kind': 'submit', 'expected_revision': first['current_situation']['revision'],
            'recipients': ['participant'], 'text': 'Синтетический итог предварительной ситуации.',
        }, at=now)
    if failure == 'snapshot':
        _reject_changed_review_snapshot(release_db, identity, now)
        expected_codes = ['AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID', 'AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH']
    else:
        drain(release_db, provider=provider, at=now)
        drain(release_db, provider=provider, at=now + timedelta(seconds=3))
        expected_codes = ['AS_REVIEW_PROVIDER_TEMPORARY', 'AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID',
                          'AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID']

    def failed_case(connection):
        return connection.execute("""SELECT state,presented_at,generated_json,admission_json
            FROM assessment_situations WHERE assessment_id=%s AND case_id='CASE.SPEC.02'""",
                                  (identity,)).fetchone()

    with release_db() as connection:
        failed = failed_case(connection)
        assert failed == {'state': 'failed', 'presented_at': None, 'generated_json': None, 'admission_json': None}
        attempts = _review_attempts(connection, identity, 'CASE.SPEC.02')
        assert [row['error_code'] for row in attempts] == expected_codes
        assert all(row['state'] == 'failed' and row['disposition'] == 'rejected' for row in attempts)
        active = support_preparation.list_failures(connection)
        card, = [item for item in active['items'] if item['case_id'] == 'CASE.SPEC.02'
                 and item['diagnosis']['error_code'] == expected_codes[-1]]
        assert (card['position_number'], card['route_length']) == (2, 9)

    if old_claim:
        (stale_claim,) = old_claim
        worker.process(release_db, stale_claim, _controlled_as, at=now + timedelta(seconds=4))
        with release_db() as connection:
            assert failed_case(connection) == failed
            assert _review_attempts(connection, identity, 'CASE.SPEC.02') == attempts
    detail_path = f"/users/admin/support/preparation/{card['reference']}"
    assert client.get(detail_path).status_code == 403
    detail = superadmin.get(detail_path)
    assert detail.status_code == 200 and detail.headers['Cache-Control'] == 'no-store'
    assert detail.json()['diagnosis']['error_code'] == expected_codes[-1]
    assert protected not in detail.text


def _run_controlled_assessment(release_db, identity, participant, plan, *, recovery=False, monkeypatch):
    """Complete an ordinary assignment through the worker, total and PDF."""
    now = datetime.now(timezone.utc)
    is_specialist = plan['program']['code'] == 'specialist_pilot'
    review_case = 'CASE.SPEC.02' if is_specialist else 'CASE.STUD.03'
    provider = _addressed_review_provider(release_db, review_case)
    worker.dispatcher.stop()
    monkeypatch.setattr(worker.dispatcher, 'notify', lambda: None)
    with release_db() as connection:
        assert runtime.prepare(connection, identity, participant, at=now)['state'] == 'preparing'

    frozen_ids = []
    for position, entry in enumerate(plan['route']):
        drain(release_db, provider=provider, at=now)
        step = 'start' if position == 0 else 'next'
        with release_db() as connection:
            state = command(connection, identity, participant, f'a01-{step}-{position}', {'kind': step}, at=now)
        situation = state['current_situation']
        case_id = entry['case']['id']
        assert situation['state'] == 'active' and situation['position'] == position
        assert situation['case_id'] == case_id and situation['materials']
        frozen_ids.append(situation['situation_id'])
        if position == 0:
            assert state['remaining_seconds'] == plan['timing']['time_budget_seconds'] - 17
        if case_id == 'CASE.SPEC.01':
            assert [actor['id'] for actor in situation['actors']] == situation['default_recipients'] == ['customer']
            with release_db() as connection:
                command(connection, identity, participant, 'a01-spec01-turn', {
                    'kind': 'turn', 'expected_revision': situation['revision'],
                    'recipients': ['customer'], 'text': 'Прошу уточнить условия поручения.',
                }, at=now)
        drain(release_db, provider=provider, at=now)
        with release_db() as connection:
            current = runtime.read(connection, identity, participant, at=now)
            assert not current['pending_action']
            if not is_specialist and position in (0, len(plan['route']) - 1):
                verify_incident_position(connection, identity, position + 1, len(plan['route']), now)
            state = command(connection, identity, participant, f'a01-submit-{position}', {
                'kind': 'submit', 'expected_revision': current['current_situation']['revision'],
                'recipients': ['participant'], 'text': 'Проверю условия и зафиксирую результат сверки.',
            }, at=now)
    assert state['waiting_for_result']

    fanout(release_db)
    if recovery:
        from tests.assessment_incident_fixtures import verify_result_chain, verify_terminal_m6

        verify_terminal_m6(release_db, identity, pairs, provider=_controlled_m6)
        verify_result_chain(release_db, identity, monkeypatch)
    else:
        expected_pairs = sum(len(entry['targets']) for entry in plan['route'])
        processed_pairs = pairs(release_db, _controlled_m6)
        with release_db() as connection:
            assert processed_pairs == expected_pairs, connection.execute("""SELECT situation.case_id,
                    pair.indicator_id, pair.input_json #>> '{observation,conditional,status}' AS observation_status,
                    attempt.error_code
                FROM assessment_m6_pairs pair
                JOIN assessment_situations situation USING (situation_id)
                JOIN assessment_llm_attempts attempt ON attempt.work_id=pair.work_id
                WHERE pair.assessment_id=%s AND attempt.error_code IS NOT NULL
                ORDER BY situation.position,pair.indicator_id,attempt.created_at""", (identity,)).fetchall()
            saved = total.register(connection, identity)
            assert saved['results']['partial_result']['plan_completed']
            assert total.register(connection, identity)['revision_id'] == saved['revision_id']
            queued = connection.execute("SELECT id FROM assessment_work WHERE assessment_id=%s AND kind='report'",
                                        (identity,)).fetchone()
            job = worker.claim(connection, queued['id'], at=now + timedelta(seconds=1))
        report.process(release_db, job, gateway=ControlledReportGateway())

    with release_db() as connection:
        packet = m6.collection(connection, identity)
        assert packet['ready_for_total'] and packet['accepted_pairs'] == (55 if is_specialist else 39)
        assert [item['as_id'] for item in packet['closed_as']] == frozen_ids
        saved_report = results.latest_report(connection, identity)
        saved = results.latest(connection, identity)
        assert saved_report['c67']['descriptive']['status'] == 'ready'
        assert saved_report['results_revision_id'] == saved['revision_id']
        assert not connection.execute("""SELECT 1 FROM assessment_work
            WHERE assessment_id=%s AND state IN ('queued','running','failed')""", (identity,)).fetchone()
        situations = connection.execute("""SELECT situation.state, situation.admission_json,
                situation.input_json, situation.input_checksum,
                EXISTS (SELECT 1 FROM assessment_work work
                    JOIN assessment_llm_attempts attempt ON attempt.work_id=work.id
                    WHERE work.situation_id=situation.situation_id AND work.kind='review'
                    AND attempt.disposition='applied') AS review_applied
            FROM assessment_situations situation WHERE assessment_id=%s ORDER BY position""",
                                        (identity,)).fetchall()
        assert len(situations) == (9 if is_specialist else 5)
        for situation, entry in zip(situations, plan['route'], strict=True):
            assert situation['state'] == 'closed' and situation['admission_json']['admitted']
            assert situation['review_applied']
            source = situation['input_json']
            assert situation['input_checksum'] == checksum(source)
            assert source['prompts']['ref'] == plan['as_prompt_package']
            assert source['as_structure'] == entry['as_structure']
        pair_rows = connection.execute("""SELECT pair.indicator_id, pair.input_json, pair.input_checksum,
                EXISTS (SELECT 1 FROM assessment_llm_attempts attempt WHERE attempt.work_id=pair.work_id
                    AND attempt.disposition='applied') AS applied
            FROM assessment_m6_pairs pair WHERE assessment_id=%s""", (identity,)).fetchall()
        assert len(pair_rows) == packet['accepted_pairs']
        assert len({pair['indicator_id'] for pair in pair_rows}) == (39 if is_specialist else 36)
        for pair in pair_rows:
            assert pair['applied']
            assert pair['input_checksum'] == checksum(pair['input_json'])
            assert pair['input_json']['mechanism']['ref'] == plan['m6_mechanism']
            assert not pair['input_json'].get('test_research')
        absent_only = _assert_conditional_outcomes(packet, pair_rows, saved['results'], is_specialist=is_specialist)
        _assert_observation_report(saved_report, absent_only, monkeypatch)
        trace = saved_report['c67']['descriptive']['semantic_validation_trace']
        assert trace['request_schema_checksum'] and trace['raw_response']
        applied = {row['kind'] for row in connection.execute("""SELECT DISTINCT work.kind
            FROM assessment_work work JOIN assessment_llm_attempts attempt ON attempt.work_id=work.id
            WHERE work.assessment_id=%s AND attempt.disposition='applied'
              AND attempt.messages_json IS NOT NULL AND attempt.response_json IS NOT NULL""", (identity,)).fetchall()}
        assert {'review', 'm6_indicator'} <= applied
        _verify_addressed_review_readback(connection, identity, review_case)


def _verify_missing_mechanism(release_db, monkeypatch, tmp_path, client, identity, prepare_path, module):
    with monkeypatch.context() as environment:
        environment.setattr(module, 'PACKAGE', tmp_path / 'missing' / module.PACKAGE.name)
        failure = client.post(prepare_path)
    assert failure.status_code == 409, failure.text
    with release_db() as connection:
        assert connection.execute("""SELECT status,plan_json FROM assessments WHERE assessment_id=%s""",
                                  (identity,)).fetchone() == {'status': 'awaiting_profile', 'plan_json': None}
        assert not connection.execute("SELECT 1 FROM assessment_situations WHERE assessment_id=%s", (identity,)).fetchone()
        assert not connection.execute("SELECT 1 FROM assessment_work WHERE assessment_id=%s", (identity,)).fetchone()


def _verify_research_creation_blocked(release_db, planned, organization, participant):
    with release_db() as connection:
        program = connection.execute("""SELECT p.*, p.id AS program_definition_id
            FROM assessments a JOIN assessment_program_definitions p ON p.id=a.program_definition_id
            WHERE a.assessment_id=%s""", (planned['assessment_id'],)).fetchone()
        record = connection.execute("""INSERT INTO organization_assessment_assignments
            (organization_id,recipient_user_id,assignment_ref,operation_id,request_fingerprint)
            VALUES (%s,%s,'specialist-23-research-06','a01-test','a01-test') RETURNING *""",
            (organization, participant)).fetchone()
        with pytest.raises(ValueError, match='^ASSESSMENT_RESEARCH_ASSIGNMENT_DISABLED$'):
            assessment_assignment.record_assignment(connection, record, program)
        assert not connection.execute("SELECT 1 FROM assessments WHERE assignment_id=%s", (record['id'],)).fetchone()
        connection.rollback()


def _verify_profile_problem(release_db, monkeypatch, owner_client, admin, superadmin, organization, identity, prepare_path):
    from Api.assessment import assignment, problems

    def broken_route(*args, **kwargs):
        raise ValueError('ASSESSMENT_ROUTE_INVALID')

    with monkeypatch.context() as environment:
        environment.setattr(assignment,'_route',broken_route)
        failure=owner_client.post(prepare_path)
        assert failure.status_code==409, failure.text
    with release_db() as connection:
        problems.reconcile(connection)
    owner_path=f'/users/assessment/{identity}/problems'
    admin_path=f'/users/admin/organizations/{organization}/assessment-problems'
    owner_problem,=owner_client.get(owner_path).json()['items']
    assert owner_problem['stage']=='profile' and owner_problem['allowed_actions']==['retry_preparation']
    assert 'error_code' not in owner_problem
    assert admin.get(owner_path).status_code==404
    assert owner_client.get(admin_path).status_code==403
    assert admin.get(f'/users/admin/organizations/{organization+1}/assessment-problems').status_code==403
    admin_problem,=admin.get(admin_path).json()['items']
    assert admin_problem['reference']==owner_problem['reference']
    assert admin_problem['allowed_actions']==['escalate_to_platform_support']
    detail=superadmin.get('/users/admin/support/preparation/'+owner_problem['reference']).json()
    assert detail['assessment_id']==identity and detail['active']
    assert detail['finding']['evidence']['operation']=='prepare'

    prepared=owner_client.post(prepare_path)
    assert prepared.status_code==200,prepared.text
    with release_db() as connection:
        problems.reconcile(connection)
    assert owner_client.get(owner_path).json()['items']==[]
    detail=superadmin.get('/users/admin/support/preparation/'+owner_problem['reference']).json()
    assert detail['outcome']=='resolved' and not detail['active']


def _own_context(release_db, administrator, assignment_id):
    with release_db() as connection:
        return connection.execute("""
            SELECT v.id, v.checksum, v.professional_context_json
            FROM participant_acquaintance_confirmations c
            JOIN assessment_user_context_versions v ON v.id=c.user_context_version_id
            WHERE c.user_id=%s AND (c.answers_json->>'assignment_id')::bigint=%s
        """, (administrator, assignment_id)).fetchone()


def _confirm_own_context(release_db, admin, administrator, assignment_id, answers, position):
    path = f"/users/{administrator}/acquaintance"
    provided = payload(admin.get(path))["readiness"]["briefing"]["provided_participant_fields"]
    assert [field["value"] for field in provided if field["key"] == "position"] == (
        [] if position is None else [position]
    )
    assert confirm_profile(admin, administrator, answers) == path
    frozen = _own_context(release_db, administrator, assignment_id)
    professional = frozen["professional_context_json"]
    if position is None:
        assert "position_or_status" not in professional
    else:
        assert professional["position_or_status"] == position
    return path, frozen


@pytest.mark.parametrize(("legacy_flags", "review_failure"), [(False, None), (True, "response"), (True, "snapshot")],
                         ids=["False", "True", "review-snapshot"])
def test_specialist_published_assignment_freezes_plan_after_m4(
    release_db, monkeypatch, tmp_path, legacy_flags, review_failure, guard_assessment_sql,
):
    from tests.historical_specialist import before_retirement

    before_retirement(monkeypatch)
    _set_legacy_flags(monkeypatch, legacy_flags)
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    with release_db() as connection:
        publisher, participant, organization, _, _ = seed_baseline(connection)
        baseline = connection.execute("SELECT id FROM assessment_configurations WHERE code='specialist_pilot_v1'").fetchone()
        role = connection.execute("""SELECT vp.role_profile_version_id
            FROM assessment_personalized_profiles vp WHERE user_id=%s""", (participant,)).fetchone()
        connection.execute("UPDATE users SET full_name='Синтетический участник' WHERE id=%s", (participant,))
        administrator = connection.execute("INSERT INTO users(email) VALUES('v23-admin@example.test') RETURNING id").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, administrator))
        bank = load_catalog(ROOT / CATALOG_PATH)
        route = [{"id": case_id, "version": version} for case_id, version in bank["cases"]]
        arguments = dict(publisher=publisher, baseline_configuration_id=baseline["id"],
                         role_id=role["role_profile_version_id"], route=route, reason="Задание №03, синтетическая проверка")
    with release_db() as connection:
        specialist_publication.publish(connection, **arguments)
        connection.rollback()
    with release_db() as connection:
        assert connection.execute(
            "SELECT 1 FROM assessment_program_definitions WHERE code='specialist_pilot' AND version='2.3'"
        ).fetchone() is None
        published = specialist_publication.publish(connection, **arguments)
    with release_db() as connection:
        assert specialist_publication.publish(connection, **arguments) == published
        assert connection.execute("""SELECT count(*) AS pairs,count(DISTINCT target.indicator_id) AS indicators
            FROM m5_case_targets target JOIN m5_case_versions version ON version.id=target.case_version_id
            WHERE version.package_id=%s""", (published["package_db_id"],)).fetchone() == {"pairs": 55, "indicators": 39}

    release_db = guard_assessment_sql(release_db)

    for module in (routes, sessions, auth_service, database):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    with TestClient(app) as admin, TestClient(app) as client, TestClient(app) as superadmin:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(administrator))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        superadmin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(publisher))
        selector = superadmin.get("/users/admin/assessment-programs")
        assert selector.status_code == 200, selector.text
        found = next(entry for entry in selector.json()["items"] if entry["id"] == published["program_id"])
        assert found["definition_checksum"] == published["program_checksum"]
        connected = superadmin.put(f"/users/admin/organizations/{organization}/assessment-program", json={
            "program_definition_id": published["program_id"], "operation_id": "v23-connect",
        })
        assert connected.status_code == 200, connected.text
        assignment_id = create_assignment(admin, organization, participant)
        own_email = "v23-admin@example.test"
        position = "Специалист из профиля" if legacy_flags else "Специалист из формы"
        with release_db() as connection:
            if legacy_flags:
                connection.execute("UPDATE users SET job_description='Другая должность' WHERE id=%s", (administrator,))
                routes._upsert_org_member_profile(connection, user_id=administrator, role_description=position)
            else:
                routes._upsert_org_member_profile(connection, user_id=administrator, job_instructions="Изучает заявки")
            before = connection.execute("SELECT * FROM user_role_profiles WHERE user_id=%s", (administrator,)).fetchall()
        base = f"/users/admin/organizations/{organization}"
        own_before = next(a for a in payload(admin.get("/users/admin/organizations"))["items"][0]["admins"]
                          if a["user_id"] == administrator)
        assert own_before["participant_position"] == (position if legacy_flags else None)
        details = {"full_name": "Синтетический администратор"}
        if not legacy_flags:
            details["role_description"] = position
            assert admin.post(base + "/members", json={
                "email": own_email, "self_participation": True, "missing_details": {"full_name": details["full_name"]},
            }).status_code == 422
        payload(admin.post(base + "/members", json={
            "email": own_email, "self_participation": True, "missing_details": details,
        }))
        with release_db() as connection:
            assert connection.execute("SELECT * FROM user_role_profiles WHERE user_id=%s",
                                      (administrator,)).fetchall() == before
        own = payload(admin.post(base + "/assessment-assignments", json={
            "user_ids": [administrator], "assignment_ref": "specialist-pilot", "operation_id": "v23-own-assign",
        }))["items"][0]
        self_path, frozen = _confirm_own_context(release_db, admin, administrator, own["assignment_id"], {
            "answer_1": "Проверяю синтетические заявки.", "answer_2": "Сопоставляю данные.",
            "answer_3": "Учитываю сроки проверки.",
        }, position)
        with release_db() as connection:
            connection.execute("UPDATE users SET job_description='Должность после закрепления' WHERE id=%s", (administrator,))
            connection.execute("UPDATE user_role_profiles SET raw_position='Профиль после закрепления' WHERE user_id=%s",
                               (administrator,))
        payload(admin.post(self_path + "/resolve-profile"))
        assert _own_context(release_db, administrator, own["assignment_id"]) == frozen

        path = f"/users/assessment/assignments/{assignment_id}/assessment"
        pending = client.get(path).json()
        assert pending["status"] == "awaiting_profile"
        before_confirmation = client.post(path.removesuffix('/assessment') + '/prepare')
        assert before_confirmation.status_code == 409, before_confirmation.text
        assert "route" not in pending
        assert admin.get(path).status_code == 404
        acquaintance = confirm_profile(client, participant, {
            "answer_1": "Проверяю заявки и рекомендую способ обработки.",
            "answer_2": "Сопоставляю данные и условия работы.",
            "answer_3": "Сроки и обещания подтверждает руководитель.",
        }, resolve=False)
        if legacy_flags:
            _verify_profile_problem(release_db, monkeypatch, client, admin, superadmin, organization,
                                    pending['assessment_id'], acquaintance + '/resolve-profile')
        else:
            for package in (passport, m6_input):
                _verify_missing_mechanism(release_db, monkeypatch, tmp_path, client,
                                          pending['assessment_id'], acquaintance + '/resolve-profile', package)
            resolved = client.post(acquaintance + '/resolve-profile')
            assert resolved.status_code == 200, resolved.text
        prepared = client.post(path.removesuffix('/assessment') + '/prepare')
        assert prepared.status_code == 200, prepared.text
        planned = prepared.json()
        with release_db() as connection:
            saved = connection.execute(
                "SELECT plan_json,plan_checksum FROM assessments WHERE assignment_id=%s", (assignment_id,)
            ).fetchone()
        saved_plan = saved["plan_json"]
        _assert_frozen_mechanism(saved_plan)
        assert saved["plan_checksum"] == checksum(saved_plan)
        _set_legacy_flags(monkeypatch, not legacy_flags)
        assert client.post(path.removesuffix('/assessment') + '/prepare').json() == planned
        assert admin.post(path.removesuffix('/assessment') + '/prepare').status_code == 404
        assert client.get(path).json() == planned
        with release_db() as connection:
            connection.execute("UPDATE assessments SET elapsed_seconds=17 WHERE assignment_id=%s", (assignment_id,))
        resumed = client.post(path.removesuffix('/assessment') + '/prepare')
        assert resumed.status_code == 200, resumed.text
        assert resumed.json() == {**planned, "elapsed_seconds": 17}
        assert planned["assessment_id"] == pending["assessment_id"]
        assert planned["status"] == "planned"
        dashboard = payload(client.get(f"/users/{participant}/session-bootstrap"))["dashboard"]
        cards = dashboard["current_assessments"]
        assert [(card.get("assessment_id"), card.get("assignment_id"), card["status"])
                for card in cards] == [(planned["assessment_id"], assignment_id, "planned")]
        assert planned["route"] == route
        assert planned["timing"] == {"time_budget_seconds": 7200, "calendar_window_seconds": 259200}
        assert planned["catalog"]["checksum"] == published["catalog_checksum"]
        assert planned["catalog"]["m2_checksum"] == published["m2_checksum"]
        assert client.get(path).json() == resumed.json()
        legacy = client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": "v23-cycle", "selected_skills": ["K1", "K2", "K3", "K4"],
        })
        assert legacy.status_code == 404, legacy.text
        if review_failure:
            _verify_blocked_addressed_review(release_db, planned['assessment_id'], participant, client,
                                             superadmin, monkeypatch, review_failure)
    if not legacy_flags:
        _verify_research_creation_blocked(release_db, planned, organization, participant)
        _run_controlled_assessment(release_db, planned['assessment_id'], participant, saved_plan,
                                   monkeypatch=monkeypatch)
    with release_db() as connection:
        assert connection.execute("SELECT plan_json,plan_checksum FROM assessments WHERE assignment_id=%s",
                                  (assignment_id,)).fetchone() == saved


@pytest.mark.parametrize("registry_recovery", [False, True, "dispatcher"])
def test_student_existing_publication_uses_same_assignment_and_plan(
    release_db, monkeypatch, registry_recovery, guard_assessment_sql,
):
    from Api import questionnaire_sources
    from scripts.student_pilot_test_bundle import load_test_release, publish_test_release

    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    autonomous = registry_recovery == "dispatcher"
    recovery = registry_recovery is True
    _set_legacy_flags(monkeypatch, recovery)
    if autonomous:
        from scripts.test_stand import prepare

        # The real app checks the complete v2 schema on each start.
        with monkeypatch.context() as bootstrap:
            for module in (auth_service, database, sessions):
                bootstrap.setattr(module, "get_connection", release_db)
            prepare()
    bundle = load_test_release()
    with release_db() as connection:
        publisher, participant, organization, _, _ = seed_baseline(connection)
        connection.execute("UPDATE users SET full_name='Синтетический студент' WHERE id=%s", (participant,))
        administrator = connection.execute("INSERT INTO users(email) VALUES('stud-admin@example.test') RETURNING id").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, administrator))
        published = publish_test_release(connection, bundle, publisher=publisher, principal="p4k-03-owned-test")
    with release_db() as connection:
        replay = publish_test_release(connection, bundle, publisher=publisher, principal="p4k-03-owned-test")
        assert replay["result"] == "existing"
        assert replay["program_id"] == published["program_id"]

    release_db = guard_assessment_sql(release_db)

    for module in (routes, sessions, auth_service, database):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    with TestClient(app) as admin, TestClient(app) as client, TestClient(app) as superadmin:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(administrator))
        owner_session = sessions.web_session_service.create_session(participant)
        client.cookies.set(routes.SESSION_COOKIE_NAME, owner_session)
        superadmin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(publisher))
        base = f"/users/admin/organizations/{organization}"
        connected = superadmin.put(base + "/assessment-program", json={
            "program_definition_id": published["program_id"], "operation_id": "student-connect",
        })
        assert connected.status_code == 200, connected.text
        own = admin.post(base + "/members", json={
            "email": "stud-admin@example.test", "self_participation": True,
            "missing_details": {"full_name": "Синтетический администратор Student"},
        })
        assert own.status_code == 200, own.text
        assert own.json()["items"][0]["admins"][0]["is_participant"] is True
        with release_db() as connection:
            person = connection.execute(
                "SELECT full_name, job_description, active_profile_id FROM users WHERE id=%s",
                (administrator,),
            ).fetchone()
        assert person == {"full_name": "Синтетический администратор Student",
                          "job_description": None, "active_profile_id": None}
        form = ROOT / "assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv"
        answers = questionnaire_sources.parse_csv(form.read_text(encoding="utf-8"))["answers"]
        answers["C01"].update(name="Учебная организация", organization_type="Университет",
                              activity_description="Учебные программы и совместные проекты")
        answers.pop("C02b", None)
        draft = admin.post(base + "/questionnaire/preview", json={
            "channel": "product_form", "assignment_ref": "student-pilot", "idempotency_key": "student-draft",
            "answers": answers,
        })
        assert draft.status_code == 201, draft.text
        confirmation = admin.post(base + f"/questionnaire/{draft.json()['id']}/confirm", json={})
        assert confirmation.status_code == 200, confirmation.text
        own_assignment = admin.post(base + "/assessment-assignments", json={
            "user_ids": [administrator], "assignment_ref": "student-pilot", "operation_id": "student-self-assign",
        })
        assert own_assignment.status_code == 200, own_assignment.text
        own = own_assignment.json()["items"][0]
        assert own["status"] == "assigned"
        _confirm_own_context(release_db, admin, administrator, own["assignment_id"], {}, None)
        assignment = admin.post(base + "/assessment-assignments", json={
            "user_ids": [participant], "assignment_ref": "student-pilot", "operation_id": "student-assign",
        })
        assert assignment.status_code == 200, assignment.text
        assignment_id = assignment.json()["items"][0]["assignment_id"]
        path = f"/users/assessment/assignments/{assignment_id}/assessment"
        pending = client.get(path).json()
        assert pending["status"] == "awaiting_profile"
        before_confirmation = client.post(path.removesuffix('/assessment') + '/prepare')
        assert before_confirmation.status_code == 409, before_confirmation.text
        acquaintance = confirm_profile(client, participant, {
            "answer_5": "Стажировка в библиотеке, сверял списки."
        }, resolve=not recovery)
        if recovery:
            _verify_profile_problem(release_db, monkeypatch, client, admin, superadmin, organization,
                                    pending['assessment_id'], acquaintance + '/resolve-profile')
        prepared = client.post(path.removesuffix('/assessment') + '/prepare')
        assert prepared.status_code == 200, prepared.text
        planned = prepared.json()
        assert client.post(path.removesuffix('/assessment') + '/prepare').json() == planned
        assert admin.post(path.removesuffix('/assessment') + '/prepare').status_code == 404
        assert client.get(path).json() == planned
        if not autonomous:
            with release_db() as connection:
                connection.execute("UPDATE assessments SET elapsed_seconds=17 WHERE assignment_id=%s", (assignment_id,))
            resumed = client.post(path.removesuffix('/assessment') + '/prepare')
            assert resumed.status_code == 200, resumed.text
            assert resumed.json() == {**planned, "elapsed_seconds": 17}
        assert planned["assessment_id"] == pending["assessment_id"]
        assert planned["status"] == "planned"
        assert planned["program"]["code"] == "student_pilot"
        assert planned["program"]["version"] == "1.0"
        assert planned["timing"] == {"time_budget_seconds": 3600, "calendar_window_seconds": 259200}
        assert [item["id"] for item in planned["route"]] == bundle.manifest["case_order"]
    with release_db() as connection:
        saved = connection.execute("SELECT plan_json,plan_checksum FROM assessments WHERE assignment_id=%s",
                                   (assignment_id,)).fetchone()
        plan = saved["plan_json"]
        assert saved["plan_checksum"] == checksum(plan)
        assert plan["role"]["code"] == "student"
        assert all(item["targets"] for item in plan["route"])
        _assert_frozen_mechanism(plan)
    if autonomous:
        from tests.assessment_dispatcher_fixture import run_autonomous_student

        run_autonomous_student(release_db, planned, plan, owner_session)
    else:
        _run_controlled_assessment(release_db, planned['assessment_id'], participant, plan,
                                   recovery=recovery, monkeypatch=monkeypatch)
