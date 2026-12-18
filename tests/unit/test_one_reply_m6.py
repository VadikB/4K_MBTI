"""OR-06/07. Замороженные цели, контроль авторства и отдельный запрос для каждой пары."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from Api.assessment import aggregation, m6, m6_binding, m6_input, m6_result, results, total
from Api.m5_case_runtime import checksum
from Api.m8_report_package import one_reply_scope
from tests.one_reply_m6 import evaluate


ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / 'assessment_definitions/cases/competencies_4k/specialist-passports/1.1.0'
MANIFEST = json.loads((PACKAGE / 'manifest.json').read_bytes())
METHODOLOGY = json.loads((ROOT / 'assessment_definitions/methodologies/competencies_4k/1.1/methodology.json').read_bytes())
MATRICES = {item['id'].split('.')[1]: item for item in
            json.loads((ROOT / 'docs/methodology/source-sets/2026-10-01/manifest.json').read_bytes())['entries']
            if item['id'].endswith('.matrix')}
CRITERIA = {
    item['id']: {**item, 'ref': {'matrix': MATRICES[competency['id']]},
                 'm2_version': 'v' + MATRICES[competency['id']]['version'],
                 'skill_id': skill['id'], 'component_id': component['id']}
    for competency in METHODOLOGY['competencies'] for skill in competency['skills']
    for component in skill['components'] for item in component['indicators']
}
ANSWER = '  Предлагаю сверить заявки.\nКакая отметка считается подтверждением?  '


def _entry(item):
    raw = (PACKAGE / item['name']).read_bytes()
    assert sha256(raw).hexdigest() == item['sha256']
    doc = json.loads(raw)
    targets = []
    for goal in doc['Цели']['Наблюдаемость']:
        indicator = goal['IndicatorID']
        criterion = CRITERIA[indicator]
        targets.append({'indicator_id': indicator, 'target_json': goal,
                        **{k: criterion[k] for k in ('m2_version', 'component_id', 'skill_id')}})
    return {'case': {'id': item['case_id'], 'version': item['case_version']},
            'targets': targets, 'source': {'passport': doc}, 'reply': item['reply']}


ROUTE = [_entry(item) for item in MANIFEST['cases']]
PAIRS = [pytest.param(i, j, id=f"{case['case']['id'][-2:]}-{target['indicator_id']}")
         for i, case in enumerate(ROUTE) for j, target in enumerate(case['targets'])]


def _snapshot(index=0, *, text=ANSWER, reason='explicit_submission'):
    mechanism = m6_input.prompt_package(m6_input.ONE_REPLY_VERSION)
    plan = {'execution': MANIFEST['execution'], 'route': ROUTE, 'report_scope': one_reply_scope(),
            'm6_mechanism': mechanism['ref'], 'role': {'code': 'expert', 'name': 'Эксперт'},
            'profile': {'content': 'Скрытый профиль'}}
    case = ROUTE[index]
    scenario = case['source']['passport']['Сценарий']
    reply = {**case['reply'], 'label': 'Автор обращения'}
    titles = {x['ID']: x['Название'] for x in scenario['Материалы']}
    cards = [{'id': key, 'title': titles[key]} for key in scenario['Старт']['Последовательность предъявления']]
    items = {card['id']: 'Сообщение коллеги ' + card['id'] for card in cards}
    history = []

    def event(kind, *, author=None, recipients=(), value=None, **payload):
        n = len(history) + 1
        history.append({'kind': kind, 'id': f'event-{n}', 'sequence_no': n, 'situation_id': 'as-id',
                        'author': author, 'recipients': list(recipients), 'text': value, 'payload': payload})

    event('opened')
    for key, value in items.items():
        event('material', recipients=['participant'], author='system', material_id=key, text=value, complete=True)
    if text:
        event('turn', author='participant', recipients=[reply['author']], value=text, submission=True)
    event('closed', event_id='E_END', submission=reason == 'explicit_submission', has_text=bool(text), reason=reason)
    final = {'position': index, 'assessment_id': 'assessment', 'situation_id': 'as-id', 'plan_checksum': checksum(plan),
             'source': {'case': case['case'], 'targets': case['targets'], 'execution': MANIFEST['execution'],
                        'provider': {}, 'request_parameters': {}, 'allowed_context': 'Скрытый профиль'},
             'generated': {'items': items, 'template': {'proof': 'Скрытая подстановка'},
                           'body': {'materials': cards, 'contract': 'one_reply_v1', 'reply': reply, 'end_event': 'E_END'}},
             'history': history, 'draft': {'text': 'Черновик участника'}, 'close_reason': reason,
             'presented_at': '2026-12-01T10:00:00Z', 'closed_at': '2026-12-01T10:05:00Z'}
    presented = {**{k: final[k] for k in ('position', 'situation_id', 'presented_at', 'closed_at', 'close_reason')},
                 'final_checksum': checksum(final), 'case_id': case['case']['id'], 'case_version': case['case']['version']}
    collection = {'plan': plan, 'plan_checksum': checksum(plan), 'presented': [presented]}
    row = {'assessment_id': 'assessment', 'plan_json': plan, 'plan_checksum': checksum(plan),
           'status': 'collection_closed', 'collection_json': collection, 'collection_checksum': checksum(collection)}
    return row, final, mechanism


def _source(row, final, mechanism, ordinal=0):
    target = final['source']['targets'][ordinal]
    return m6_input.build(row, final, checksum(final), target, CRITERIA[target['indicator_id']], [], mechanism)


@pytest.mark.parametrize(('index', 'ordinal'), PAIRS)
def test_all_targets(index, ordinal):
    row, final, package = _snapshot(index)
    source = _source(row, final, package, ordinal)
    messages = m6_input.messages(source)
    payload = json.loads(messages[1]['content'].split('\n')[-1])
    assert payload['target'] == source['target']
    target = ROUTE[index]['targets'][ordinal]['target_json']
    assert all(payload['target'][key] == target[key] for key in ('Место', 'Условие', 'Самостоятельное действие'))
    assert payload['criterion'] == CRITERIA[target['IndicatorID']]
    assert payload['context'] == {'role': row['plan_json']['role']}
    recording = payload['as']['recording']
    assert recording['history'][-2]['text'] == ANSWER
    assert recording['reply'] == final['generated']['body']['reply']
    assert recording['opening_delivery']['unconfirmed_count'] == 0
    assert payload['observation']['boundary_history_id'] == final['history'][-2]['id']
    assert [h['payload']['text'] for h in recording['history'] if h['kind'] == 'material'] == list(
        final['generated']['items'].values())
    assert [h['history_id'] for h in payload['observation']['receipts']] == [h['id'] for h in final['history'][1:-2]]
    for forbidden in ('Скрытый профиль', 'Скрытая подстановка', 'Черновик участника', 'trial_feedback', 'conditional'):
        assert forbidden not in messages[1]['content']
    wire = evaluate(messages, {'kind': 'm6_indicator'})
    value, _ = m6.decode_result(wire, source)
    assert value == m6_result.validate(value, source)
    assert value['fragments'][0]['quote'] == 'Предлагаю сверить заявки.'


@pytest.mark.parametrize('reason', ['explicit_submission', 'participant_finished', 'time_budget', 'calendar_deadline'])
def test_empty_and_interrupted_have_no_answer(reason):
    source = _source(*_snapshot(text='', reason=reason))
    messages = m6_input.messages(source)
    wire = json.loads(messages[1]['content'].split('\n')[-1])
    recording = wire['as']['recording']
    assert recording['submission'] is (reason == 'explicit_submission')
    assert not recording['has_text'] and recording['close_reason'] == reason
    assert not wire['participant_fragments'] and not wire['allowed_refs']['participant_turn_ids']
    assert wire['observation']['boundary_history_id'] == recording['history'][-1]['id']
    zero = evaluate(messages, {'kind': 'm6_indicator'}, decision='L0')
    if reason == 'explicit_submission':
        assert m6.decode_result(zero, source)[0]['level'] == 'L0'
    else:
        with pytest.raises(ValueError, match='M6_INTERRUPTED_EPISODE'):
            m6.decode_result(zero, source)
    no_opportunity = evaluate(messages, {'kind': 'm6_indicator'}, decision='no_opportunity')
    assert m6.decode_result(no_opportunity, source)[0]['level'] is None


@pytest.mark.parametrize('defect', ['partial', 'missing', 'wrong_text', 'recipient', 'turn', 'boundary'])
def test_technical_defect_is_not_a_methodological_outcome(defect):
    row, final, package = _snapshot()
    history = final['history']
    if defect == 'partial':
        history[1]['payload']['complete'] = False
    elif defect == 'missing':
        history.pop(1)
    elif defect == 'wrong_text':
        history[2]['payload']['text'] = 'Недоступный текст'
    elif defect == 'recipient':
        history[-2]['recipients'] = ['чужой адресат']
    elif defect == 'turn':
        history[-2]['payload']['submission'] = False
    else:
        history[-1]['payload']['event_id'] = 'undefined'
    with pytest.raises(ValueError, match='M6_'):
        _source(row, final, package)


def test_foreign_quote_false_zero_and_ambiguity():
    source = _source(*_snapshot(7))
    messages = m6_input.messages(source)
    for decision in ('L0', 'L3', 'insufficient_data'):
        answer = evaluate(messages, {'kind': 'm6_indicator'}, decision=decision)
        value, _ = m6.decode_result(answer, source)
        assert value['level'] == (None if decision == 'insufficient_data' else decision)
        if decision == 'L0':
            value['opportunity']['history_ids'] = ['event-1']
            with pytest.raises(ValueError, match='REFERENCE_INVALID'):
                m6_result.validate(value, source)
        else:
            value['fragments'][0]['turn_id'] = 'event-2'
            with pytest.raises(ValueError, match='NOT_PARTICIPANT_TURN'):
                m6_result.validate(value, source)
            raw = json.loads(answer['content'])
            raw['fragments'][0]['fragment_id'] = 'T2.f1'
            with pytest.raises(ValueError, match='REFERENCE_INVALID'):
                m6.decode_result({'content': json.dumps(raw)}, source)


def test_pair_and_decision_cannot_cross_their_basis():
    row, final, package = _snapshot(2)
    source = _source(row, final, package)
    pair = {'input_json': source, 'input_checksum': checksum(source), 'assessment_id': row['assessment_id'],
            'situation_id': final['situation_id'], 'source_checksum': checksum(final), 'ordinal': 0,
            'indicator_id': source['target']['indicator_id']}
    value, _ = m6.decode_result(evaluate(m6_input.messages(source), {'kind': 'm6_indicator'}), source)
    saved = {'contract': 'assessment-m6-result/1', 'assessment_id': row['assessment_id'], 'as_id': final['situation_id'],
             'source_checksum': checksum(final), 'input_checksum': checksum(source), 'case': source['as']['case'],
             'criterion_ref': source['criterion']['ref'], 'mechanism_ref': package['ref'], 'result': value}

    class Frozen:
        def execute(self, query, params):
            return self

        def fetchone(self):
            return {'situation_id': final['situation_id'], 'position': final['position'],
                    'final_json': final, 'final_checksum': checksum(final)}

    def verify(candidate, result):
        m6_binding.verify_pair(Frozen(), row, candidate, criterion=source['criterion'],
                               accepted={'result_json': result, 'result_checksum': checksum(result)})

    verify(pair, saved)
    for key in ('as_id', 'assessment_id', 'source_checksum', 'input_checksum', 'case', 'criterion_ref', 'mechanism_ref'):
        with pytest.raises(ValueError, match='M6_ACCEPTED_SOURCE_MISMATCH'):
            verify(pair, {**saved, key: 'other'})
    for key in ('target', 'collection_checksum', 'plan_checksum', 'as'):
        changed = deepcopy(pair)
        changed['input_json'][key] = 'foreign'
        changed['input_checksum'] = checksum(changed['input_json'])
        with pytest.raises(ValueError, match='M6_PAIR_INPUT_CHANGED'):
            verify(changed, saved)


def test_no_numeric_evidence_preserves_scope_and_no_result():
    assert len(PAIRS) == 40
    plan = _snapshot()[0]['plan_json']
    targets = sorted({t['indicator_id'] for entry in ROUTE for t in entry['targets']})
    hierarchy = [{'skill_id': skill['id'], 'components': [
        {'component_id': component['id'], 'indicator_ids': [i['id'] for i in component['indicators']]}
        for component in skill['components']]}
        for k in METHODOLOGY['competencies'] for skill in k['skills']]
    catalog = {skill['id']: {'competency_id': k['id']}
               for k in METHODOLOGY['competencies'] for skill in k['skills']}
    observations = [{'indicator_id': t['indicator_id'], 'assessment_situation_id': n, 'revision_id': f'{n}-{ordinal}',
                     'outcome': 'no_opportunity', 'level': None, 'opportunity': 'absent'}
                    for n, entry in enumerate(ROUTE) for ordinal, t in enumerate(entry['targets'])]
    calculated = aggregation.calculate(hierarchy=hierarchy, observations=observations,
                                       planned_indicator_ids=targets, composition_version='fixture',
                                       package=aggregation.load_package())
    context = total._coverage_context(CRITERIA, targets, calculated)
    partial = {'limitation_reasons': [], 'is_incomplete': False, 'plan_completed': True}
    total._written_scope(plan, calculated, partial, context, catalog, {'expected_pairs': 40, 'accepted_pairs': 40})
    assert context['assessment_plan']['skills_with_score'] == {'numerator': 0, 'denominator': 14}
    assert context['assessment_plan']['competencies_with_data'] == {'numerator': 0, 'denominator': 4}
    assert calculated['indicator_contributions'] == [] and len(calculated['non_numeric_observations']) == 40
    assert 'written_scope_missing' in {x['code'] for x in partial['limitation_reasons']}
    outcome = results.cabinet_outcome({
        'outcome_state': 'ready', 'partial_result': partial, 'report_status': 'no_result',
        'report_id': 'synthetic', 'report_revision': 1, 'report_created_at': None,
        'result_revision_id': 'revision', 'result_revision_no': 1, 'latest_results_revision_id': 'revision',
        'latest_results_revision_no': 1, 'outcomes': [s['outcome'] for s in calculated['skill_outcomes']],
    })
    assert outcome['result_summary']['kind'] == 'insufficient'
    assert outcome['state'] == 'report_ready'
