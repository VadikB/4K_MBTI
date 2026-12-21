"""OR-06/07. Замороженные цели, контроль авторства и отдельный запрос для каждой пары."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import aggregation, m6, m6_binding, m6_input, m6_result, results, submission, total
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


def _snapshot(index=0, *, text=ANSWER, reason='explicit_submission', mechanism_version=m6_result.ONE_REPLY_VERSION):
    mechanism = m6_input.prompt_package(mechanism_version)
    manifest = (bank.trusted_manifest(bank.OPPORTUNITY_PACKAGE_VERSION)
                if mechanism_version == m6_result.ONE_REPLY_OPPORTUNITY_VERSION else MANIFEST)
    plan = {'execution': manifest['execution'], 'route': ROUTE, 'report_scope': one_reply_scope(),
            'm6_mechanism': mechanism['ref'], 'role': {'code': 'expert', 'name': 'Эксперт'},
            'profile': {'content': 'Скрытый профиль'}}
    if mechanism_version == m6_result.ONE_REPLY_OPPORTUNITY_VERSION:
        plan.update(program=manifest['program'], **submission.freeze())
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
    event('closed', event_id='E_END', submission=reason in {submission.TEXT, submission.EMPTY}, has_text=bool(text), reason=reason)
    final = {'position': index, 'assessment_id': 'assessment', 'situation_id': 'as-id', 'plan_checksum': checksum(plan),
             'source': {'case': case['case'], 'targets': case['targets'], 'execution': manifest['execution'],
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


@pytest.fixture
def opportunity_snapshot():
    return _snapshot(mechanism_version=m6_result.ONE_REPLY_OPPORTUNITY_VERSION)


def _ambiguity(source):
    raw = evaluate(m6_input.messages(source), {'kind': 'm6_indicator'}, decision='insufficient_data')
    reply = json.loads(raw['content'])
    reply['opportunity']['history_ids'] = [source['observation']['receipts'][-1]['history_id']]
    return reply


@pytest.mark.parametrize('status', ['present', 'unknown', 'absent'])
@pytest.mark.parametrize('version', [m6_result.ONE_REPLY_VERSION, m6_result.ONE_REPLY_OPPORTUNITY_VERSION])
def test_insufficiency_requires_proven_opportunity_only_for_new_package(status, version):
    source = _source(*_snapshot(mechanism_version=version))
    wire = _ambiguity(source)
    wire['opportunity']['status'] = status
    if status == 'unknown':
        wire['opportunity']['history_ids'] = []
    response = {'content': json.dumps(wire)}
    if status == 'present' or (status == 'unknown' and version == m6_result.ONE_REPLY_VERSION):
        result, _ = m6.decode_result(response, source)
        assert result['level'] is None and result['outcome'] == 'insufficient_data'
        assert result['fragments'][0]['quote'] == 'Предлагаю сверить заявки.'
        assert m6_result.validate(result, source) == result
        return
    with pytest.raises(ValueError, match='M6_INSUFFICIENT_DATA'):
        m6.decode_result(response, source)


@pytest.mark.parametrize(('defect', 'code'), [
    ('no_material', 'M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN'),
    ('only_answer', 'M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN'),
    ('foreign_as', 'M6_OPPORTUNITY_REFERENCE_INVALID'),
    ('no_quote', 'M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS'),
    ('other_author', 'M6_FRAGMENT_REFERENCE_INVALID'),
    ('level', 'Extra inputs are not permitted'),
    ('blank_basis', 'M6_RATIONALE_REQUIRED'),
    ('blank_rationale', 'M6_RATIONALE_REQUIRED'),
])
def test_insufficiency_rejects_missing_or_inconsistent_evidence(opportunity_snapshot, defect, code):
    source = _source(*opportunity_snapshot)
    wire = _ambiguity(source)
    if defect == 'no_material':
        wire['opportunity']['history_ids'] = []
    elif defect == 'only_answer':
        wire['opportunity']['history_ids'] = [source['observation']['boundary_history_id']]
    elif defect == 'foreign_as':
        wire['opportunity']['history_ids'] = ['other-as-event']
    elif defect == 'no_quote':
        wire['fragments'] = []
    elif defect == 'other_author':
        source['as']['recording']['history'][-2]['author'] = 'character'
    elif defect == 'level':
        wire['level'] = 'L0'
    elif defect == 'blank_basis':
        wire['opportunity']['basis'] = ' '
    elif defect == 'blank_rationale':
        wire['rationale'] = ' '
    with pytest.raises(ValueError, match=code):
        m6.decode_result({'content': json.dumps(wire)}, source)


def test_lost_delivery_and_old_package_are_rejected_before_provider(opportunity_snapshot):
    row, final, package = opportunity_snapshot
    with pytest.raises(ValueError, match='M6_FROZEN_ROUTE_MISMATCH'):
        _source(row, final, m6_input.prompt_package(m6_result.ONE_REPLY_VERSION))
    final['history'][2]['payload']['complete'] = False
    with pytest.raises(ValueError, match='M6_OPENING_DELIVERY_UNCONFIRMED'):
        _source(row, final, package)


@pytest.mark.parametrize(('decision', 'outcome', 'level'), [
    ('L0', 'level', 'L0'), ('no_opportunity', 'no_opportunity', None),
])
def test_new_mechanism_retains_other_outcomes(opportunity_snapshot, decision, outcome, level):
    source = _source(*opportunity_snapshot)
    wire = evaluate(m6_input.messages(source), {'kind': 'm6_indicator'}, decision=decision)
    accepted, _ = m6.decode_result(wire, source)
    assert (accepted['outcome'], accepted['level'], accepted['fragments']) == (outcome, level, [])


def test_process_reassesses_invalid_proof_and_revalidates_saved_pair(opportunity_snapshot, monkeypatch):
    row, final, package = opportunity_snapshot
    source = _source(row, final, package)
    accepted = []
    attempts = {}
    issues = []
    pair = {'id': uuid4(), 'input_json': source, 'input_checksum': checksum(source),
            'assessment_id': row['assessment_id'], 'situation_id': final['situation_id'],
            'source_checksum': checksum(final), 'ordinal': 0, 'indicator_id': source['target']['indicator_id']}
    situation = {**row['collection_json']['presented'][0], 'final_json': final}
    for key in ('presented_at', 'closed_at'):
        situation[key] = datetime.fromisoformat(final[key])
    job = {'id': uuid4(), 'kind': 'm6_indicator', 'assessment_id': row['assessment_id'],
           'situation_id': final['situation_id'], 'state': 'running', 'attempt': 1,
           'attempt_token': uuid4(), 'payload': {'pair_id': str(pair['id'])}}

    class Frozen:
        def execute(self, query, params):
            if 'pg_advisory_xact_lock' in query:
                return None
            if 'LEFT JOIN assessment_problem_outbox' in query:
                return Rows({**situation, 'problem': None})
            if 'LEFT JOIN assessment_m6_pairs' in query:
                return Rows([{**job, **situation, 'indicator_id': pair['indicator_id'],
                              'package': source['mechanism']['ref']}])
            if 'FROM assessment_m6_pairs WHERE work_id' in query:
                return Rows(pair)
            if 'FROM assessment_situations' in query:
                return Rows(situation)
            if query.startswith('SELECT') and 'FROM assessment_work' in query:
                return Rows(dict(job))
            if query.startswith('SELECT') and 'FROM assessment_m6_results' in query:
                return Rows(next((value for value in accepted if value['pair_id'] == params[0]), None))
            if query.startswith('SELECT') and 'FROM assessment_llm_attempts' in query:
                return Rows(attempts[params[1]])
            if 'INSERT INTO assessment_m6_results' in query:
                accepted.append({'pair_id': params[1], 'result_json': json.loads(params[2]), 'result_checksum': params[3]})
            elif 'INSERT INTO assessment_llm_attempts' in query:
                attempts[params[2]] = {'response_json': json.loads(params[4]), 'disposition': params[6]}
            elif "SET state='completed'" in query:
                job['state'] = 'completed'
            elif 'UPDATE assessment_work SET state=%s' in query:
                job.update(state=params[0], error_code=params[1], payload=json.loads(params[3]))
            else:
                pytest.fail(query)

        def transaction(self):
            return nullcontext()

    class Rows:
        def __init__(self, value):
            self.value = value

        def fetchone(self):
            return self.value

        def fetchall(self):
            return self.value

    c = Frozen()
    monkeypatch.setattr(m6.db, 'assessment', lambda *_args, **_kwargs: row)
    monkeypatch.setattr(m6_input, 'resolve_criteria', lambda *_: CRITERIA)
    monkeypatch.setattr(m6.db, 'now', lambda *_: situation['closed_at'])
    monkeypatch.setattr(m6.problems, 'record', lambda _c, _row, _anchor, cause, **_: issues.append(cause))

    correct = _ambiguity(source)
    wrong = deepcopy(correct)
    wrong['opportunity']['status'] = 'unknown'
    for attempt, wire in enumerate((wrong, correct), start=1):
        job.update(state='running', attempt=attempt, attempt_token=uuid4())
        m6.process(lambda: nullcontext(c), dict(job), lambda *_: {'content': json.dumps(wire)})
        if attempt == 1:
            assert job['state'] == 'queued' and not accepted
            assert job['payload']['m6_repair']['class'] == 'reassessment'
        else:
            assert job['state'] == 'completed' and len(accepted) == 1

    saved, = accepted
    assert saved['result_json']['result']['level'] is None
    assert saved['result_json']['result']['fragments'][0]['quote'] == 'Предлагаю сверить заявки.'
    assert saved['result_json']['mechanism_ref'] == package['ref']
    assert [item['disposition'] for item in attempts.values()] == ['rejected', 'applied']
    assert not issues
    m6_binding.verify_pair(c, row, pair, criterion=source['criterion'], accepted=saved)
    tampered = deepcopy(saved['result_json'])
    tampered['result']['opportunity']['status'] = 'unknown'
    with pytest.raises(ValueError, match='M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN'):
        m6_binding.verify_pair(c, row, pair, criterion=source['criterion'],
                               accepted={'result_json': tampered, 'result_checksum': checksum(tampered)})

    criterion = source['criterion']
    hierarchy = [{'skill_id': criterion['skill_id'], 'components': [
        {'component_id': criterion['component_id'], 'indicator_ids': [pair['indicator_id']]}
    ]}]
    result = saved['result_json']['result']
    observation = {'revision_id': str(pair['id']), 'assessment_situation_id': pair['situation_id'],
                   'indicator_id': pair['indicator_id'], 'outcome': result['outcome'],
                   'level': result['level'], 'opportunity': result['opportunity']['status'],
                   'm6_result': saved['result_json']}
    calculated = aggregation.calculate(hierarchy=hierarchy, observations=[observation],
                                       planned_indicator_ids=[pair['indicator_id']], composition_version='fixture',
                                       package=aggregation.load_package())
    assert calculated['indicator_contributions'] == []
    preserved, = calculated['non_numeric_observations']
    assert preserved['outcome'] == 'insufficient_data'
    assert preserved['m6_result']['result']['rationale'] == correct['rationale']
    assert preserved['m6_result']['result']['fragments'] == result['fragments']

    # The same rejected response exhausts an independently queued pair at the budget boundary.
    other_source = _source(row, final, package, ordinal=1)
    pair = {**pair, 'id': uuid4(), 'ordinal': 1, 'input_json': other_source,
            'indicator_id': other_source['target']['indicator_id'], 'input_checksum': checksum(other_source)}
    job.update(id=uuid4(), state='running', attempt=3, attempt_token=uuid4(), payload={'pair_id': str(pair['id'])})
    invalid = _ambiguity(other_source)
    invalid['opportunity']['status'] = 'unknown'
    m6.process(lambda: nullcontext(c), dict(job), lambda *_: {'content': json.dumps(invalid)})
    assert job['state'] == 'failed' and accepted == [saved]
    assert job['error_code'] == 'M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN'
    issue, = issues
    evidence, = issue['evidence']['work']
    assert evidence['situation_id'] == final['situation_id']
    assert evidence['indicator_id'] == pair['indicator_id']
    assert evidence['package'] == package['ref']
    assert evidence['error_code'] == job['error_code']

@pytest.mark.parametrize('index', [5, 6], ids=['spec06-v0.9', 'spec07-v0.9'])
@pytest.mark.parametrize('text', [ANSWER, ''], ids=['text', 'empty'])
def test_written_m6_preserves_history_with_service_events(index, text):
    row, final, package = _snapshot(index, text=text, reason=submission.TEXT if text else submission.EMPTY,
                                    mechanism_version=m6_result.ONE_REPLY_OPPORTUNITY_VERSION)
    history = final['history']
    for offset, phase in [(0, 'admission'), (3, 'participant_report')]:
        history.insert(offset, {'kind': 'problem', 'id': f'problem-{offset}', 'situation_id': final['situation_id'],
                                'author': None, 'recipients': [], 'text': None, 'payload': {'phase': phase}})
    for number, event in enumerate(history, 1):
        event['sequence_no'] = number
    original = deepcopy(final)

    source = _source(row, final, package)
    payload = json.loads(m6_input.messages(source)[1]['content'].split('\n')[-1])
    visible = payload['as']['recording']['history']
    expected = [entry for entry in history if entry['kind'] != 'problem']
    assert [(entry['id'], entry['sequence_no'], entry['kind']) for entry in visible] == [
        (entry['id'], entry['sequence_no'], entry['kind']) for entry in expected]
    assert payload['allowed_refs']['history_ids'] == [entry['id'] for entry in expected]
    assert [entry['text'] for entry in visible if entry['kind'] == 'turn'] == ([text] if text else [])
    assert original == final and source['as']['snapshot_checksum'] == checksum(original)


@pytest.mark.parametrize(('defect', 'code'), [
    ('foreign_problem', 'M6_RECORDING_CROSS_AS'),
    ('duplicate_problem_id', 'M6_RECORDING_DUPLICATE_ID'),
    ('duplicate_problem_sequence', 'M6_RECORDING_DUPLICATE_ID'),
    ('missing_sequence', 'M6_RECORDING_INCOMPLETE'),
    ('foreign_material', 'M6_RECORDING_CROSS_AS'),
    ('swapped_materials', 'M6_OPENING_DELIVERY_UNCONFIRMED'),
    ('missing_material', 'M6_RECORDING_INCOMPLETE'),
    ('extra_turn', 'M6_RECORDING_INCOMPLETE'),
    ('unexpected_event', 'M6_RECORDING_INCOMPLETE'),
    ('wrong_author', 'M6_SUBMISSION_MISMATCH'),
])
def test_written_projection_rejects_damaged_history(defect, code):
    _, final, _ = _snapshot(5)
    history = final['history']
    problem = {'kind': 'problem', 'id': 'admission-note', 'situation_id': final['situation_id']}
    history.insert(0, problem)
    if defect == 'foreign_problem':
        problem['situation_id'] = 'another-as'
    elif defect == 'duplicate_problem_id':
        problem['id'] = history[1]['id']
    elif defect == 'foreign_material':
        history[2]['situation_id'] = 'another-as'
    elif defect == 'swapped_materials':
        history[2]['payload'], history[3]['payload'] = history[3]['payload'], history[2]['payload']
    elif defect == 'missing_material':
        history.pop(2)
    elif defect == 'extra_turn':
        history.insert(-1, {**history[-2], 'id': 'extra-turn'})
    elif defect == 'unexpected_event':
        problem['kind'] = 'unregistered_event'
    elif defect == 'wrong_author':
        history[-2]['author'] = 'system'
    for number, event in enumerate(history, 1):
        event['sequence_no'] = number
    if defect == 'duplicate_problem_sequence':
        problem['sequence_no'] = history[1]['sequence_no']
    elif defect == 'missing_sequence':
        history[-1]['sequence_no'] += 1
    with pytest.raises(ValueError, match=code):
        m6_input.recording(final, [])
