"""Preserve actual opportunity in the ordinary M6 3.8.3 Assessment input."""

from copy import deepcopy
import json

import pytest

from Api.assessment import compiled_as, m6, m6_input
from Api.assessment.m6_result import ResponseIssue
from Api.cycle_execution_manifest import ROOT, STUDENT_BATTERY_SCENARIO_PACKAGE
from Api.m5_battery_contract import load_scenario
from Api.m5_case_runtime import checksum
from scripts.student_pilot_test_bundle import load_test_release


SUBMISSION = 'Передаю итог варианта.'
INTENTION = 'Позже проверю работу формы.'
TRIAL = 'Проба выполнена: Ника открыла форму с рабочего телефона.'
CONFIRMATION = 'Форма открылась и заявка появилась.'
LIMITATION = 'Кнопка отправки перекрывает поле телефона.'
PRIVATE = 'Скрытый для участника отзыв.'


def _event(key, kind, author='system', *, text=None, recipients=('participant',), **payload):
    return {'id': key, 'kind': kind, 'author': author, 'text': text, 'recipients': list(recipients),
            'payload': payload, 'situation_id': 'synthetic-as'}


def _history(scenario):
    opened = _event('opened', 'opened')
    own = _event('trial', 'turn', 'participant', text=INTENTION if scenario in {'promise', 'false_feedback'} else TRIAL)
    submitted = _event('submission', 'turn', 'participant', text=SUBMISSION, submission=True)
    closed = _event('closed', 'closed')
    evidence = []
    if scenario == 'opening_only':
        evidence = [_event('initial-turn', 'turn', 'NIKA', text='Начинаем обсуждение.', initial=True)]
    elif scenario not in {'early', 'promise', 'interrupted'}:
        hidden = scenario == 'hidden'
        feedback = 'trial_feedback' if scenario in {'confirmation', 'late', 'false_feedback'} else 'limitation'
        text = PRIVATE if hidden else CONFIRMATION if feedback == 'trial_feedback' else LIMITATION
        recipients = ('NIKA',) if hidden else ('participant', 'NIKA')
        evidence = [
            _event('response', 'turn', 'NIKA', text=text, recipients=recipients, action_id='synthetic-action'),
            _event('receipt', 'event', 'NIKA', recipients=recipients, id='R04', mode='reply',
                   operation_id='synthetic-action', trigger_turn_id='trial',
                   **({'observation': {'kind': feedback, 'quote': text}} if scenario != 'unbound' else {}),
                   **({'trial': {'turn_id': 'trial', 'quote': TRIAL}} if scenario != 'false_feedback' else {})),
        ]
    base = [opened] if scenario in {'early', 'opening_only'} else [opened, own]
    records = [*base, submitted, *evidence, closed] if scenario == 'late' else [*base, *evidence, submitted, closed]
    return [{**record, 'sequence_no': index} for index, record in enumerate(records, start=1)]


@pytest.fixture(scope='module')
def student():
    case = next(case for case in load_test_release().package['cases'] if case['case_id'] == 'CASE.STUD.04')
    scenario = load_scenario(case, ROOT / STUDENT_BATTERY_SCENARIO_PACKAGE, pilot=True)
    return case, compiled_as.freeze(case, scenario), m6_input.prompt_package('3.8.3')


def _source(student, scenario, indicator):
    case, structure, mechanism = student
    raw = next(item for item in case['indicator_targets'] if item['indicator_id'] == indicator)
    criterion = {key: raw[key] for key in ('skill_id', 'component_id', 'm2_version')}
    criterion['ref'] = {'matrix': raw['normative_source']}
    final = {'assessment_id': 'synthetic-assessment', 'situation_id': 'synthetic-as', 'plan_checksum': 'plan',
             'source': {'as_structure': structure, 'case': {'id': case['case_id'], 'version': case['version']},
                        'spec': {'body': {'opening': {'order': []}}}, 'provider': {}, 'request_parameters': {}},
             'generated': {'items': {}, 'body': {'scene': 'Проверка формы', 'assignment': 'Испытай форму',
                                             'actors': [], 'default_recipients': ['NIKA']}},
             'runtime': {}, 'draft': {}, 'history': _history(scenario), 'presented_at': '2026-01-01T10:00:00Z',
             'closed_at': '2026-01-01T10:05:00Z', 'close_reason': 'explicit_submission'}
    row = {'assessment_id': final['assessment_id'], 'plan_checksum': final['plan_checksum'],
           'plan_json': {'role': {'code': 'student', 'name': 'Студент'}}}
    target = {'indicator_id': indicator, 'target_json': raw,
              **{key: criterion[key] for key in ('skill_id', 'component_id', 'm2_version')}}
    problems = [{'phase': 'character', 'outcome': 'failed', 'occurred_at': '2026-01-01T10:03:00Z'}] if (
        scenario == 'interrupted') else []
    return m6_input.build(row, final, checksum(final), target, criterion, problems, mechanism)


def _wire(source):
    return json.loads(m6_input.messages(source)[1]['content'].splitlines()[-1])


def _answer(decision, refs=(), fragment=None):
    opportunity = 'absent' if decision == 'no_opportunity' else 'present'
    return {'content': json.dumps({
        'decision': decision, 'opportunity': {'status': opportunity, 'history_ids': list(refs),
                                              'basis': 'Основание по зарегистрированному эпизоду'},
        'fragments': [{'fragment_id': fragment}] if fragment else [], 'rationale': 'Проверка контракта',
        'action_proof': {'manifestation': ('absent_in_complete_episode' if decision == 'L0'
                                          else 'performed' if decision == 'L1' else 'none'),
                         'object_identified': decision == 'L1'},
    })}


@pytest.mark.parametrize(('scenario', 'expected'), [
    ('early', ['absent', 'absent']), ('opening_only', ['absent', 'absent']), ('promise', ['absent', 'absent']),
    ('confirmation', ['evidence_available', 'absent']), ('limitation', ['evidence_available', 'evidence_available']),
    ('late', ['absent', 'absent']), ('hidden', ['absent', 'absent']),
    ('interrupted', ['interrupted', 'interrupted']), ('unbound', ['unresolved', 'unresolved']),
    ('false_feedback', ['unresolved', 'unresolved']),
])
def test_conditional_pair_uses_actual_bound_reply_and_submitted_history(student, scenario, expected):
    for indicator, status in zip(('K3.I10', 'K3.I11'), expected, strict=True):
        source = _source(student, scenario, indicator)
        wire = _wire(source)
        assert wire['target'] == source['target']
        assert wire['observation']['boundary_history_id'] == 'submission'
        conditional = wire['observation']['conditional']
        assert conditional['status'] == status
        assert any(entry['text'] == SUBMISSION for entry in wire['as']['recording']['history'])
        assert ('response' in wire['allowed_refs']['history_ids']) == (
            scenario in {'confirmation', 'limitation', 'unbound', 'false_feedback'})
        assert PRIVATE not in json.dumps(wire, ensure_ascii=False)
        if status != 'evidence_available':
            with pytest.raises(ResponseIssue, match='M6_CONDITIONAL_OPPORTUNITY_NOT_ESTABLISHED'):
                m6.decode_result(_answer('L0', ['opened']), source)
            fragment = wire['participant_fragments'][0]['fragments'][0][0]
            with pytest.raises(ResponseIssue, match='M6_CONDITIONAL_OPPORTUNITY_NOT_ESTABLISHED'):
                m6.decode_result(_answer('L1', ['opened'], fragment), source)
            if status == 'absent':
                outcome, _ = m6.decode_result(_answer('no_opportunity', ['submission']), source)
                assert outcome['outcome'] == 'no_opportunity' and outcome['level'] is None
            else:
                with pytest.raises(ResponseIssue, match='M6_CONDITIONAL_OPPORTUNITY_UNRESOLVED'):
                    m6.decode_result(_answer('no_opportunity', ['submission']), source)
        else:
            assert conditional['candidate_history_ids'] == ['response']
            with pytest.raises(ResponseIssue, match='M6_CONDITIONAL_OPPORTUNITY_NOT_ESTABLISHED'):
                m6.decode_result(_answer('L0', ['opened']), source)
            outcome, _ = m6.decode_result(_answer('L0', ['response']), source)
            assert outcome['level'] == 'L0'


def test_preexisting_m6_input_remains_replayable_with_original_wire(student):
    source = deepcopy(_source(student, 'promise', 'K3.I10'))
    source.pop('observation')
    wire = _wire(source)
    assert set(wire['target']) == {'indicator_id', 'm2_version'}
    assert 'observation' not in wire
    result, _ = m6.decode_result(_answer('L0', ['opened']), source)
    assert result['level'] == 'L0'
