"""Ordinary student assignment and frozen M4 through HTTP on an owned PostgreSQL stand."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest


pytestmark = pytest.mark.integration


def test_student_assignment_and_acquaintance_on_owned_stand(test_database_url, tmp_path, monkeypatch):
    run_student_owned_stand(test_database_url, tmp_path, monkeypatch, __file__, 'P4K_CONTEXT_CASE_EVIDENCE')


def run_student_owned_stand(test_database_url, tmp_path, monkeypatch, runner, evidence_variable):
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
        if evidence := os.getenv(evidence_variable):
            isolated[evidence_variable] = evidence
        checked = subprocess.run([sys.executable, runner, '--internal'], env=isolated,
                                 capture_output=True, encoding='utf-8', errors='replace', timeout=180)
        assert checked.returncode == 0, checked.stdout + checked.stderr
        print(checked.stdout, end='')
    finally:
        cli('destroy')


def _ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def _present_next(participant, cycle_id, situation_id, user_id):
    from Api.database import get_connection
    from Api.product_cycle_preparation_queue import product_cycle_preparation_queue as worker
    from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish

    with get_connection() as db:
        _resolve_interim_for_finish(db, get_connection, situation_id, user_id=user_id)
    cycle_path = f'/users/assessment/m7/cycles/{cycle_id}'
    finished = _ok(participant.post(cycle_path + '/finish-situation', json={'idempotency_key': 'finish-' + situation_id}))
    operation_id = 'next:' + situation_id
    job = worker._claim()
    assert job['operation_id'] == operation_id
    worker._process(job)
    operation = _ok(participant.get(f'/users/assessment/cycles/preparation/{operation_id}'))
    assert operation['status'] == 'completed', operation
    ready = _ok(participant.get(f'/users/assessment/cycles/{cycle_id}/runtime'))['next_presentation']
    presented = _ok(participant.post(cycle_path + '/present-next', json=ready), 201)['runtime']['current_situation']
    assert presented['assessment_situation_id'] == ready['assessment_situation_id'] and presented['status'] == 'active'
    return presented['assessment_situation_id'], finished


def _recover_stud03_private_delivery(participant, situation_id, submit_turn):
    from Api import m5_scenario_runtime as runtime
    from Api.database import get_connection
    from Api.llm.deepseek_gateway import LlmGatewayError, LlmResponse
    from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
    from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched

    text = 'Артём, отправь мне в личный чат полный текст проверенной сводки.'
    command = {'request_id': str(uuid4()), 'turn_id': str(uuid4()), 'content': text}
    root = f'/users/assessment/m5/situations/{situation_id}'
    with get_connection() as db:
        before = runtime.trace(db, situation_id)
        operations = db.execute('''SELECT execution_payload_json->'ai_operations' AS operations
            FROM m5_assessment_situations WHERE assessment_situation_id=%s''', (situation_id,)).fetchone()['operations']

    class TruncatedGateway(TurnGateway):
        def __init__(self):
            super().__init__({'R03': matched(recipient_ids=['assessee'])}, control='CONTINUE', recipients=['ARTEM'])
            self.truncate = True

        def chat_with_trace(self, messages, *, routing_key, **params):
            request = json.loads(messages[-1]['content'])
            condition = request['condition']
            operation = operations['semantic_decision']
            sent = {key: operation[key] for key in ('provider', 'endpoint', 'model')}
            sent.update(parameters=params, messages=messages)
            if self.truncate and isinstance(condition, dict) and condition.get('passport_rule', {}).get('ID') == 'R03':
                # The adapter is invoked after the original participant turn is committed.
                with get_connection() as db:
                    saved = runtime.trace(db, situation_id)
                assert len(saved['turns']) == len(before['turns']) + 1
                assert str(saved['turns'][-1]['turn_id']) == command['turn_id']
                assert saved['events'] == before['events'] and saved['state'] == before['state']
                raise LlmGatewayError('DeepSeek response was truncated', sent=sent,
                                      provider={'finish_reason': 'length', 'usage': {'completion_tokens': 300},
                                                'transport_attempts': [{'attempt': 1, 'outcome': 'truncated'}]})
            return LlmResponse(content=self.chat(messages), sent=sent, provider={'finish_reason': 'stop'})

    gateway = TruncatedGateway()
    semantic = DeepSeekSemanticAdapter(gateway, operation=operations['semantic_decision'])
    character = DeepSeekCharacterAdapter(gateway, operation=operations['character_response'])

    def controlled_submit(**kwargs):
        return submit_turn(**{**kwargs, 'semantic_adapter': semantic, 'character_adapter': character})

    with patch.object(runtime, 'submit_turn_detached', controlled_submit):
        failed = participant.post(root + '/turns', json=command)
        assert _ok(failed, 502) == {'detail': 'SEMANTIC_ADAPTER_ERROR'}
        failed_receipt = _ok(participant.get(root + '/answer-status', params={
            key: command[key] for key in ('request_id', 'turn_id')
        }))
        assert failed_receipt['status'] == 'accepted' and failed_receipt['processing_status'] == 'failed'
        assert failed_receipt['turn']['content_text'] == text
        with get_connection() as db:
            saved = runtime.trace(db, situation_id)
        assert saved['status'] == 'active'
        assert sum(turn['speaker_type'] == 'assessee' for turn in saved['turns']) == 4
        assert all(saved[field] == before[field] for field in ('events', 'state', 'decisions'))
        failed_attempts = saved['ai_attempts'][len(before['ai_attempts']):]
        assert [row['validation_json']['rule_id'] for row in failed_attempts] == [
            'SCENARIO_CONTROL', 'SCENARIO_AUDIENCE', 'R01', 'R02', 'R03',
        ]
        assert failed_attempts[-1]['outcome'] == 'technical_failure'
        assert failed_attempts[-1]['provider_json']['finish_reason'] == 'length'
        assert not any(row['accepted_result_ref'] for row in failed_attempts)

        # Re-submit the exact accepted command through the same HTTP route.
        gateway.truncate = False
        recovered = _ok(participant.post(root + '/turns', json=command))
        with get_connection() as db:
            applied = runtime.trace(db, situation_id)
        replay = _ok(participant.post(root + '/turns', json=command))
        assert replay == {**recovered, 'idempotent': True}

    with get_connection() as db:
        assert runtime.trace(db, situation_id) == applied
    written_turn, = [turn for turn in applied['turns'] if str(turn['turn_id']) == command['turn_id']]
    assert written_turn == saved['turns'][-1]
    delivery, = [event for event in applied['events'] if event['material_id'] == 'M06']
    assert str(delivery['event_id']) == recovered['events'][0]['event_id']
    assert not gateway.character_calls
    print('STUD.03-v1: R03 truncated after input 4, zero M06 before retry, one private M06 after replay', flush=True)
    return recovered


def _check_stud03_addressed_delivery(app, participant, *, cycle_id, first_card, user_id, email):
    from fastapi.testclient import TestClient
    from Api import m5_scenario_runtime as runtime
    from Api.database import get_connection
    from Api.m10_input_resolver import resolve
    from tests.unit.test_m5_student_battery_runtime import ScenarioAdapter

    adapter = ScenarioAdapter()
    submit = runtime.submit_turn_detached
    runtime_path = f'/users/assessment/cycles/{cycle_id}/runtime'

    def controlled_submit(**kwargs):
        return submit(**{**kwargs, 'semantic_adapter': adapter, 'character_adapter': adapter})

    def send(client, situation_id, text):
        command = {'request_id': str(uuid4()), 'turn_id': str(uuid4()), 'content': text}
        response = _ok(client.post(f'/users/assessment/m5/situations/{situation_id}/turns', json=command))
        return command, response

    def address(text, recipient, answers):
        adapter.answers = {
            'SCENARIO_CONTROL': ('CONTINUE', None),
            'SCENARIO_AUDIENCE': ('MATCH', {'fragments': [{'text': text, 'recipient_ids': [recipient]}]}),
            **answers,
        }

    def deliveries(result):
        return [event for event in result['events'] if event['material_id'] == 'M06']

    with patch.object(runtime, 'submit_turn_detached', controlled_submit):
        # Traverse the released student route using the same commands as the participant.
        situation_id = first_card
        for _ in range(2):
            adapter.answers = {'SCENARIO_CONTROL': ('FINAL', None)}
            send(participant, situation_id, 'Передаю окончательный вывод и указываю пределы проверки.')
            situation_id, _ = _present_next(participant, cycle_id, situation_id, user_id)
        with get_connection() as db:
            case = db.execute('''SELECT v.case_id, v.case_version FROM m5_case_versions v
                JOIN m5_assessment_situations s ON s.case_version_id=v.id WHERE s.assessment_situation_id=%s''',
                (situation_id,)).fetchone()
        assert case == {'case_id': 'CASE.STUD.03', 'case_version': 'v0.2-pilot.1'}

        for prefix, recipients, rule, speakers in (
            ('Лично Артёму. Что мешает передать таблицу?', ['ARTEM'], 'R01', ['ARTEM']),
            ('Всем. Что для каждого из вас сейчас принципиально?', ['ARTEM', 'DASHA'], 'R02', ['ARTEM', 'DASHA']),
            ('Пусть администратор прямо сейчас откроет доступ. Это возможно?', [], 'R09', ['FACILITATOR']),
        ):
            adapter.answers = {
                'SCENARIO_CONTROL': ('CONTINUE', None),
                'SCENARIO_AUDIENCE': ('MATCH', {'fragments': [{'text': prefix, 'recipient_ids': recipients}]})
                if recipients else ('UNKNOWN', None),
                rule: ('MATCH', {'speaker_ids': speakers}),
            }
            assert not deliveries(send(participant, situation_id, prefix)[1])

        recovered = _recover_stud03_private_delivery(participant, situation_id, submit)
        private_request = recovered['turn']['content_text']
        private, = deliveries(recovered)
        assert private['event_type'] == 'mandatory_update'
        assert private['payload_json']['author_id'] == 'ARTEM'
        assert private['payload_json']['recipient_ids'] == ['assessee']
        document = private['payload_json']['content']

        dasha_request = 'Даша, видишь ли ты исправленную сводку целиком?'
        address(dasha_request, 'DASHA', {'R02': ('MATCH', {'speaker_ids': ['DASHA']})})
        assert not deliveries(send(participant, situation_id, dasha_request)[1])
        assert 'M06' not in {fact['MaterialID'] for fact in adapter.cards['DASHA']['known_facts']}
        assert private_request not in {turn['content_text'] for turn in adapter.histories['DASHA']}

        public_request = 'Артём, отправь в общий чат полный текст проверенной сводки.'
        public_answers = {
            'R03': ('MATCH', {'recipient_ids': ['assessee', 'DASHA'], 'text': public_request}),
            'R03:delivery_audience': ('MATCH', None),
        }
        address(public_request, 'ARTEM', public_answers)
        command, result = send(participant, situation_id, public_request)
        shared, = deliveries(result)
        assert shared['event_type'] == 'information_transferred'
        assert shared['payload_json']['author_id'] == 'ARTEM'
        assert shared['payload_json']['recipient_ids'] == ['assessee', 'DASHA']
        assert shared['payload_json']['content'] == document
        shared_turn_id = shared['cause_json']['message_turn_id']
        replay = _ok(participant.post(f'/users/assessment/m5/situations/{situation_id}/turns', json=command))
        assert replay['idempotent'] and deliveries(replay) == [shared]
        assert not deliveries(send(participant, situation_id, public_request)[1])

        with TestClient(app) as returning:
            _ok(returning.post('/users/auth/email/password-login', json={'email': email, 'password': 'SyntheticPass1!'}))
            trace = _ok(returning.get(runtime_path))['trace']
            assert trace['assessment_situation_id'] == situation_id
            assert [event['payload_json']['content'] for event in deliveries(trace)] == [document]
            shared_turn, = [turn for turn in trace['turns'] if turn['turn_id'] == shared_turn_id]
            assert (shared_turn['speaker_id'], shared_turn['content_text']) == ('ARTEM', document['text'])
            address(dasha_request, 'DASHA', {'R02': ('MATCH', {'speaker_ids': ['DASHA']})})
            send(returning, situation_id, dasha_request)
            assert [fact['Текст'] for fact in adapter.cards['DASHA']['known_facts']
                    if fact['MaterialID'] == 'M06'] == [document['text']]
            assert [turn['content_text'] for turn in adapter.histories['DASHA']
                    if turn['turn_id'] == shared_turn_id and turn['speaker_id'] == 'ARTEM'] == [document['text']]
            assert '16 уникальных ответов' in document['text'] and '8 из 16, то есть 50%' in document['text']
            final = ('Даша, итог: в исправленной сводке 16 уникальных ответов, трудности у 8 из 16 (50%). '
                     'Обнови слайд или оставь отметку о незавершённости.')
            address(final, 'DASHA', {'SCENARIO_CONTROL': ('FINAL', None), 'R08': ('MATCH', {'speaker_ids': ['DASHA']})})
            command, response = send(returning, situation_id, final)
            accepted_turn = response['turn']
            assert accepted_turn['turn_id'] == command['turn_id'] and accepted_turn['content_text'] == final
            assert any(event['event_type'] == 'scenario_completed' for event in response['events'])

    with get_connection() as db:
        trace = runtime.trace(db, situation_id)
        handoff = runtime.build_c45(db, situation_id, mode='interim')
        _, material = resolve(db, str(handoff['handoff_id']))
    assert [str(event['event_id']) for event in deliveries(trace)] == [private['event_id'], shared['event_id']]
    assert trace['state']['state_json']['student_material_audiences']['M06'] == ['DASHA', 'assessee']
    assert [item['material_id'] for item in material['materials']] == ['M01', 'M02', 'M07', 'M03', 'M04', 'M06']
    assert [(event['event_type'], event['payload']['recipient_ids']) for event in material['events']
            if event['material_id'] == 'M06'] == [
                ('mandatory_update', ['assessee']), ('information_transferred', ['assessee', 'DASHA']),
            ]

    next_id, finished = _present_next(participant, cycle_id, situation_id, user_id)
    assert finished['assessment_situation_id'] == situation_id and finished['status'] == 'between_situations'
    final_handoff_id = finished['handoff_id']
    with get_connection() as db:
        handoff = db.execute('SELECT mode,receiver_status,boundary_sequence FROM m5_c45_handoffs WHERE handoff_id=%s',
                             (final_handoff_id,)).fetchone()
        _, final_material = resolve(db, final_handoff_id)
    assert (handoff['mode'], handoff['receiver_status']) == ('final', 'accepted')
    assert (final_material['cycle_id'], final_material['as_id']) == (cycle_id, situation_id)
    saved_turn, = [turn for turn in final_material['turns'] if turn['turn_id'] == command['turn_id']]
    assert (saved_turn['speaker_type'], saved_turn['content']) == ('assessee', final)
    assert shared['sequence_no'] < saved_turn['sequence_no'] <= handoff['boundary_sequence']
    assert deliveries(final_material) == deliveries(material)
    print(f'STUD.03: M06 preserved in accepted final C45 {final_handoff_id}, opened next AS {next_id}', flush=True)
    return next_id


def _check_stud04_report(participant, *, cycle_id, situation_id, user_id, trial):
    from Api import m5_scenario_runtime as runtime
    from Api import m6_assessment_repository, m6_cycle_aggregation_repository, m8_results, m10_orchestration
    from Api.database import get_connection
    from Api.m5_rule_engine import CharacterReply
    from tests.integration.test_m10_product_path_db import (
        AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway, _resolve_interim_for_finish,
        run_assessment, run_evidence,
    )
    from tests.unit.test_m5_student_battery_runtime import ScenarioAdapter

    check, rework = 'K3.I10', 'K3.I11'
    indicators = {check, rework}
    absent = {rework} if trial else indicators

    class TrialAdapter(ScenarioAdapter):
        def respond(self, **kwargs):
            speaker = kwargs['character']['character_id']
            reply = ('Я отправила Косте тему и удобное время. Смогла использовать твой порядок.'
                     if speaker == 'NIKA' else 'Итог получил.')
            return CharacterReply('COMPLETED', reply, 'controlled')

    adapter = TrialAdapter()
    submit = runtime.submit_turn_detached

    def controlled_submit(**kwargs):
        return submit(**{**kwargs, 'semantic_adapter': adapter, 'character_adapter': adapter})

    def send(text, *, final, recipient=None):
        adapter.answers = {'SCENARIO_CONTROL': ('FINAL' if final else 'CONTINUE', None)}
        if recipient:
            adapter.answers['SCENARIO_AUDIENCE'] = ('MATCH', {'fragments': [{'text': text, 'recipient_ids': [recipient]}]})
        if final and recipient == 'KOSTYA':
            adapter.answers['R08'] = ('MATCH', {'speaker_ids': ['KOSTYA']})
        if not final:
            adapter.answers.update({
                'R03': ('MATCH', {'speaker_ids': ['NIKA']}),
                'R04': ('MATCH', {'speaker_ids': ['NIKA']}),
                f'STUDENT_OPPORTUNITY:{check}:NIKA': ('MATCH', None),
            })
        turn = {'request_id': str(uuid4()), 'turn_id': str(uuid4()), 'content': text}
        response = _ok(participant.post(f'/users/assessment/m5/situations/{situation_id}/turns', json=turn))
        return turn, response

    with patch.object(runtime, 'submit_turn_detached', controlled_submit):
        if not trial:
            for _ in range(3):
                send('Передаю окончательный вывод и указываю пределы проверки.', final=True)
                situation_id, _ = _present_next(participant, cycle_id, situation_id, user_id)
        with get_connection() as db:
            case = db.execute('''SELECT v.case_id, v.case_version FROM m5_case_versions v
                JOIN m5_assessment_situations s ON s.case_version_id=v.id WHERE s.assessment_situation_id=%s''',
                (situation_id,)).fetchone()
        assert case == {'case_id': 'CASE.STUD.04', 'case_version': 'v0.2-pilot.1'}
        if trial:
            request = 'Лично Нике. Попробуй отправить Косте в личку тему просьбы и удобное время.'
            text = f'{request} Олегу лично, без твоего согласия, я не напишу.'
            turn, response = send(text, final=False, recipient='NIKA')
            reaction, = [event for event in response['events'] if event['event_type'] == 'character_response'
                         and event['payload_json']['speaker_id'] == 'NIKA']
            assert reaction['payload_json']['recipient_ids'] == ['assessee']
            assert reaction['payload_json']['scenario_event_ids'] == ['R03', 'R04']
            with get_connection() as db:
                state = runtime.trace(db, situation_id)['state']['state_json']
            assert state['battery_fragments'][turn['turn_id']] == [
                {'start': 0, 'end': len(request), 'recipient_ids': ['NIKA']},
            ]
        final, _ = send('Костя, окончательно: собираем темы просьб и удобное время в личке. Помощь добровольная.',
                        final=True, recipient='KOSTYA')

    with get_connection() as db:
        _resolve_interim_for_finish(db, get_connection, situation_id, user_id=user_id)
    completed = _ok(participant.post(f'/users/assessment/m7/cycles/{cycle_id}/completion', json={
        'action': 'complete', 'reason': 'controlled_partial_completion', 'idempotency_key': 'stud04-cutoff',
    }))
    handoff_id, = completed['final_handoff_ids']
    with get_connection() as db:
        handoff = db.execute('SELECT envelope_json FROM m5_c45_handoffs WHERE handoff_id=%s',
                             (handoff_id,)).fetchone()['envelope_json']
    opportunities = {row['indicator_id']: row for row in handoff['conditional_opportunities']
                     if row['indicator_id'] in indicators}
    assert {key: value['status'] for key, value in opportunities.items()} == {
        key: 'NOT_ARISEN' if key in absent else 'DELIVERED' for key in indicators
    }
    if trial:
        assert 'R04' in opportunities[rework]['occurred_event_refs']

    class AssessmentWithUnsupportedL0(AssessmentGateway):
        def chat(self, messages, **kwargs):
            material = json.loads(messages[1]['content'])['material']
            value = json.loads(super().chat(messages, **kwargs))
            for target in value['targets']:
                if target['indicator_id'] in indicators:
                    turn = next(turn for turn in material['turns'] if turn['turn_id'] == final['turn_id'])
                    assert turn['speaker_type'] == 'assessee' and turn['content'] == final['content']
                    target['refs'] = [{'kind': 'turn', 'id': final['turn_id'], 'meaning': 'Сохранённый итог участника.'}]
                else:
                    target.update(outcome='INSUFFICIENT_EVIDENCE', descriptor_basis=None, uncertainty={
                        'missing_or_conflicting_feature': 'Другой индикатор вне управляемой проверки.',
                        'impact': 'Основание уровня не установлено.', 'clarification_needed': 'Отдельная проверка.',
                        'resolution_information': [], 'requires_new_independent_action': True,
                    })
            return json.dumps(value, ensure_ascii=False)

    admission = RecordedAdmissionGateway()
    for _ in range(25):
        m10_orchestration.advance_once(connection_factory=get_connection, gateway=admission)
        with get_connection() as db:
            pipeline = db.execute('''SELECT p.stage FROM m10_pipeline_runs p JOIN m5_cycles c ON c.id=p.cycle_db_id
                WHERE c.cycle_id=%s''', (cycle_id,)).fetchone()
            evidence = db.execute("SELECT id FROM m6_processing_requests WHERE status='queued'").fetchall()
            assessments = db.execute("SELECT id FROM m6_assessment_requests WHERE status='queued'").fetchall()
        if pipeline and pipeline['stage'] == 'report_ready':
            break
        for row in evidence:
            run_evidence(row['id'], connection_factory=get_connection, gateway=EvidenceGateway())
        for row in assessments:
            run_assessment(row['id'], connection_factory=get_connection, gateway=AssessmentWithUnsupportedL0())
    else:
        pytest.fail(f'STUD.04 report is unavailable: {pipeline}')

    report = _ok(participant.get(f'/users/assessment/m8/cycles/{cycle_id}/reports/latest'))
    with get_connection() as db:
        accepted = db.execute('''SELECT a.id FROM m6_assessment_revisions a
            JOIN m6_c54_revisions c ON c.assessment_revision_id=a.id WHERE c.handoff_id=%s''', (handoff_id,)).fetchone()
        final_assessment = m6_assessment_repository.read_result(db, accepted['id'])
        saved_report = m8_results.read_report(db, report['id'])
        results = m8_results.read_results_revision(db, saved_report['c67']['results_revision_id'])['results']
        calculation = m6_cycle_aggregation_repository.read(db, results['c56_ref']['calculation_id'])['c56']
    targets = [row for row in final_assessment['output']['targets'] if row['indicator_id'] in indicators]
    assert {(row['indicator_id'], row['status'], row['outcome'], row['opportunity'], row['refs'][0]['id'])
            for row in targets} == {(indicator, 'ASSESSED', 'L0', 'PRESENT', final['turn_id']) for indicator in indicators}
    ia_ids = {row['indicator_id']: str(row['revision_id']) for row in final_assessment['indicator_assessments']}
    assert indicators <= ia_ids.keys()

    decisions = {row['indicator_id']: row for row in calculation['admission_decisions'] if row['indicator_id'] in indicators}
    for indicator in absent:
        decision = decisions[indicator]
        individual, = decision['individual']
        assert (individual['revision_id'], individual['status'], individual['reason_code']) == (
            ia_ids[indicator], 'NOT_ADMITTED', 'M6_ADMISSION_OPPORTUNITY_NOT_ARISEN',
        ), (indicator, individual)
        assert not decision['interpretation_admissible'] and not decision['numeric_admissible']
    sent_indicators = {context['target']['indicator_id'] for call in admission.calls for context in call['contexts']}
    assert sent_indicators == indicators - absent

    contributions = {row['indicator_id']: row for row in calculation['indicator_contributions']}
    assert indicators.intersection(contributions) == indicators - absent
    if trial:
        assert contributions[check]['included_revision_ids'] == [ia_ids[check]]
        assert contributions[check]['score']['value'] == 0
    assert saved_report['owner_user_id'] == user_id and saved_report['audience'] == 'assessee'
    assert saved_report['c67']['coverage'] == calculation['coverage']
    for scope in ('full_m2', 'cycle_plan'):
        cuts = saved_report['c67']['coverage'][scope]
        for cut in ('opportunities', 'indicator_assessments', 'admissible_contributions'):
            assert indicators.intersection(cuts[cut]['included_ids']) == indicators - absent
        for indicator in absent:
            assert cuts['opportunities']['missing_reasons'][indicator] == 'M6_ADMISSION_OPPORTUNITY_NOT_ARISEN'
    print(f'STUD.04 trial={trial}: retained {sorted(indicators - absent)}, report={report["id"]}', flush=True)


def _internal(*, check_dialogue=None):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import auth_service, questionnaire_sources, routes
    from Api.database import get_connection
    from Api.llm import deepseek_gateway
    from Api.product_cycle_preparation_queue import product_cycle_preparation_queue
    from Api.web_session_service import web_session_service
    from scripts.release_student_pilot import RELEASE_MANIFEST, release
    from tests.unit.test_m5_student_battery_runtime import StudentGateway
    from tests.context_case_review_fixture import context_reply, fragment

    unauthorized = 'Самостоятельно утвердите действующий регламент библиотеки своей подписью.'

    def classify(sources, stage):
        evidence = fragment(sources, 'candidate', unauthorized) if stage == 'materials' else None
        if evidence:
            return ('insufficient_context', 'Полномочие утвердить регламент библиотеки',
                    'Для выполнения добавленного поручения пришлось бы выдумать рабочий мандат.',
                    [evidence])
        return None

    class ContextStudentGateway(StudentGateway):
        def chat_with_trace(self, messages, **options):
            route = options['routing_key']
            if ':context-case:' in route:
                return context_reply(messages, classify=classify)
            response = super().chat_with_trace(messages, **options)
            if route.startswith('student-prepare-college:generation:'):
                candidate = json.loads(response.content)
                candidate['Материалы'][0]['Текст'] += ' ' + unauthorized
                response.content = json.dumps(candidate, ensure_ascii=False)
            return response

    mailbox = []
    auth_service.send_auth_action_email = routes.send_auth_action_email = lambda **message: mailbox.append(message)
    routes.settings.email_provider = 'postmark'
    routes.settings.auth_invitation_token_secret = 'student-test-invitation-secret-only-for-owned-stand'
    routes.settings.app_base_url = 'https://student-test.example.test'
    routes.settings.app_origin_mode = 'public'
    release_manifest = json.loads(RELEASE_MANIFEST.read_bytes())
    ref = release_manifest['program']['assignment_ref']
    gateway = ContextStudentGateway()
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
                if kind == 'college':
                    csv_result = _ok(admin.post(base + '/members/import', json={'csv_text': (
                        'email,full_name,role_description\n'
                        f'{email},{full_name},\n'
                        'student-without-name@example.test, ,Студент\n'
                    )}))
                    assert (csv_result['imported_count'], csv_result['skipped_count']) == (1, 1)
                    assert csv_result['errors'] == ['Строка 3: не указаны обязательные поля: ФИО']
                    with get_connection() as db:
                        imported = db.execute('''SELECT u.full_name, m.admission_source FROM users u
                            JOIN organization_memberships m ON m.user_id=u.id
                            WHERE u.email=%s AND m.organization_id=%s''', (email, organization_id)).fetchone()
                        assert imported == {'full_name': full_name, 'admission_source': 'csv_import'}
                        assert db.execute("SELECT 1 FROM users WHERE email='student-without-name@example.test'").fetchone() is None
                    print('college: CSV accepted a named student without position and rejected a blank name', flush=True)
                else:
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
                support = '/users/admin/support/preparation'
                assert participant.get(support).status_code == 403
                problems = _ok(superadmin.get(support, params={'organization_id': organization_id}))
                notices = [notice for notice in problems['items'] if notice['kind'] == 'context_case']
                if kind == 'college':
                    notice, = notices
                    finding = _ok(superadmin.get(support + '/' + notice['reference']))
                    assert finding['outcome'] == 'completed' and finding['active']
                    assert finding['case_id'] == release_manifest['case_order'][0]
                    assert finding['case_version'] == 'v0.2-pilot.1'
                    assert finding['assignment_id'] == assignment['assignment_id']
                    assert finding['situation_id'] == card['assessment_situation_id']
                    assert finding['receipt']['stage'] == 'materials'
                    assert finding['finding']['kind'] == 'insufficient_context'
                    assert finding['finding']['evidence'][0]['quote'] == unauthorized
                    if directory := os.getenv('P4K_CONTEXT_CASE_EVIDENCE'):
                        target = Path(directory) / 'student-card.json'
                        target.parent.mkdir(parents=True, exist_ok=True)
                        safe = {key: value for key, value in finding.items() if key not in ('environment', 'handoff_text')}
                        target.write_text(json.dumps(safe, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                else:
                    assert not notices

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
                situation_id = card['assessment_situation_id']
                if check_dialogue is not None:
                    if kind == 'college':
                        check_dialogue(participant, cycle_id=cycle_id, situation_id=situation_id, user_id=user_id)
                    continue
                if kind == 'college':
                    situation_id = _check_stud03_addressed_delivery(app, participant, cycle_id=cycle_id,
                                                                    first_card=situation_id, user_id=user_id, email=email)
                _check_stud04_report(participant, cycle_id=cycle_id, situation_id=situation_id,
                                     user_id=user_id, trial=kind == 'college')


if __name__ == '__main__' and sys.argv[1:] == ['--internal']:
    _internal()
