"""Preserve verified decisions when a model repairs the response shape."""
import json
from uuid import uuid4

import pytest

from Api.assessment import m6, m6_fragments, m6_input, m6_retry
from Api.assessment.m6_result import ONE_REPLY_OPPORTUNITY_VERSION
from tests.one_reply_m6 import evaluate
from tests.unit.test_one_reply_m6 import _snapshot, _source


def frozen_source():
    return _source(*_snapshot(mechanism_version=ONE_REPLY_OPPORTUNITY_VERSION))


def rejected_and_feedback(source, raw=None):
    if raw is None:
        request = m6_input.messages(source)
        raw = json.loads(evaluate(request, {'kind': 'm6_indicator'})['content'])
    assert m6.decode_result({'content': json.dumps(raw)}, source)[0]['level'] == raw['decision']
    invalid = json.dumps({**raw, 'unknown_field': True})
    with pytest.raises(ValueError) as failure:
        m6.decode_result({'content': invalid}, source)
    feedback = m6_retry.response_feedback(failure.value, invalid, source)
    assert feedback['code'] == 'M6_OUTPUT_SCHEMA_INVALID'
    assert [issue['code'] for issue in feedback['issues']] == ['extra_forbidden']
    return raw, invalid, m6_retry.factual_feedback(feedback, invalid, source)


@pytest.mark.parametrize('level', ['L1', 'L3', 'L2'])
def test_linked_technical_repair_preserves_confirmed_decision(level):
    source = frozen_source()
    raw, invalid, feedback = rejected_and_feedback(source)
    assert feedback['previous_decision'] == {
        'outcome': 'level', 'level': 'L2', 'fragments': raw['fragments'],
        'opportunity': {'history_ids': raw['opportunity']['history_ids']},
    }
    attempt_token = uuid4()
    repair, delayed = m6_retry.next_attempt({}, feedback, attempt_token)
    assert repair['m6_repair_attempt_token'] == str(attempt_token) and not delayed
    messages = m6_input.messages(source, repair=feedback, previous=invalid)
    template, instructions = messages[-1]['content'].rsplit('\n', 1)
    assert template.rstrip() == source['mechanism']['files']['repair.txt'].rstrip()
    assert '{"decision":"L0"' in template
    assert json.loads(instructions)['previous_decision'] == feedback['previous_decision']
    assert invalid not in messages[-1]['content']

    class SavedAttempt:
        def execute(self, query, parameters):
            assert 'assessment_llm_attempts' in query and parameters == (work_id, attempt_token)
            return self

        def fetchone(self):
            return {'response_json': {'content': invalid}}

    work_id = uuid4()
    saved_repair = {'messages_json': messages, 'response_json': {'m6_repair_request': repair}}
    previous = m6_retry.previous_wire(source, repair, json.loads(invalid))
    replay, replay_previous = m6.replay_context(SavedAttempt(), work_id, saved_repair, source)
    assert replay == messages and replay_previous == previous
    response = {'content': json.dumps({**raw, 'decision': level})}
    if level == 'L2':
        assert m6.decode_result(response, source, previous)[0]['level'] == 'L2'
        assert m6.decode_result(response, source, replay_previous)[0]['level'] == 'L2'
    else:
        with pytest.raises(ValueError, match='M6_REPAIR_CHANGED_LEVEL'):
            m6.decode_result(response, source, previous)
        with pytest.raises(ValueError, match='M6_REPAIR_CHANGED_LEVEL'):
            m6.decode_result(response, source, replay_previous)


def test_confirmed_reference_compared_by_resolved_span():
    source = frozen_source()
    raw, invalid, feedback = rejected_and_feedback(source)
    initial = m6.decode_result({'content': json.dumps(raw)}, source)[0]
    repair, _ = m6_retry.next_attempt({}, feedback, uuid4())
    previous = m6_retry.previous_wire(source, repair, json.loads(invalid))
    spans, [catalog] = m6_fragments.catalog(source)
    first_clause = initial['fragments'][0]
    words = [ref for ref, _ in catalog['word_boundaries']]
    start = next(ref for ref in words if spans[ref]['start'] == first_clause['start'])
    end = next(ref for ref in words if spans[ref]['end'] == first_clause['end'])
    later = next(ref for ref in words if spans[ref]['start'] > first_clause['end'])
    equivalent = [{'fragment_id': start, 'last_fragment_id': end}]
    substituted = [{'fragment_id': later}]

    changed = {'content': json.dumps({**raw, 'fragments': substituted})}
    with pytest.raises(ValueError, match='M6_REPAIR_DROPPED_FRAGMENT'):
        m6.decode_result(changed, source, previous)
    same = {'content': json.dumps({**raw, 'fragments': equivalent})}
    assert m6.decode_result(same, source, previous)[0]['fragments'] == [first_clause]


@pytest.mark.parametrize('mode', ['response', 'reassessment'])
def test_unconfirmed_decision_does_not_bind_retry(mode):
    source = frozen_source()
    raw, invalid, feedback = rejected_and_feedback(source)
    feedback = {key: value for key, value in feedback.items() if key != 'previous_decision'}
    feedback['class'] = mode
    repair, _ = m6_retry.next_attempt({}, feedback, uuid4())
    msg = m6_input.messages(source, repair=feedback, previous=invalid)
    assert ('{"decision":"L0"' in msg[-1]['content']) is (mode == 'response')
    assert json.loads(msg[-1]['content'].splitlines()[-1]).get('previous_decision') is None
    previous = m6_retry.previous_wire(source, repair, raw)
    assert previous is None
    assert m6.decode_result({'content': json.dumps({**raw, 'decision': 'L3'})}, source, previous)[0]['level'] == 'L3'


def test_legacy_outcome_and_level_keep_the_verified_result():
    from tests.unit.test_assessment_fragment_references import episode, response

    source = episode()
    wire = response([{'fragment_id': 'T1.f1'}])
    invalid = json.dumps({**wire, 'unknown_field': True})
    with pytest.raises(ValueError) as failure:
        m6.decode_result({'content': invalid}, source)
    feedback = m6_retry.response_feedback(failure.value, invalid, source)
    feedback = m6_retry.factual_feedback(feedback, invalid, source)
    assert feedback['previous_decision']['level'] == 'L2'
    repair, _ = m6_retry.next_attempt({}, feedback, uuid4())
    previous = m6_retry.previous_wire(source, repair, json.loads(invalid))
    assert m6.decode_result({'content': json.dumps(wire)}, source, previous)[0]['level'] == 'L2'
    with pytest.raises(ValueError, match='M6_REPAIR_CHANGED_LEVEL'):
        m6.decode_result({'content': json.dumps({**wire, 'level': 'L1'})}, source, previous)


@pytest.mark.parametrize('historical', [False, True], ids=['current', 'historical-replay'])
@pytest.mark.parametrize(('level', 'change', 'reason'), [
    ('L2', 'material', 'M6_REPAIR_DROPPED_OPPORTUNITY_REFERENCE'),
    ('L0', 'material', 'M6_REPAIR_DROPPED_OPPORTUNITY_REFERENCE'),
    ('L0', 'absence-to-action', 'M6_REPAIR_CHANGED_L0_BASIS'),
    ('L0', 'action-to-absence', 'M6_REPAIR_CHANGED_L0_BASIS'),
])
def test_repair_rejects_replaced_basis_and_revalidates_saved_request(historical, level, change, reason):
    source = frozen_source()
    request = m6_input.messages(source)
    absent = json.loads(evaluate(request, {'kind': 'm6_indicator'}, decision='L0')['content'])
    observed = json.loads(evaluate(request, {'kind': 'm6_indicator'})['content'])
    original = absent if level == 'L0' else observed
    if change == 'absence-to-action':
        changed = {**observed, 'decision': 'L0'}
    elif change == 'action-to-absence':
        original, changed = {**observed, 'decision': 'L0'}, absent
    else:
        [original_id] = original['opportunity']['history_ids']
        replacement = next(item['id'] for item in source['as']['recording']['history']
                           if item['kind'] == 'material' and item['id'] != original_id)
        changed = {**original, 'opportunity': {**original['opportunity'], 'history_ids': [replacement]}}

    _, invalid, feedback = rejected_and_feedback(source, original)
    decision = feedback['previous_decision']
    assert decision['opportunity']['history_ids'] == original['opportunity']['history_ids']
    if level == 'L0':
        assert decision['action_proof']['manifestation'] == original['action_proof']['manifestation']
    if historical:
        feedback['previous_decision'] = {key: decision[key] for key in ('outcome', 'level', 'fragments')}
        # Ранее допущенный одинаковый дубль не лишает replay проверенной опоры.
        invalid = invalid.replace(f'"decision": "{level}"', f'"decision": "{level}", "decision": "{level}"', 1)

    work = uuid4()
    token = uuid4()
    repair, _ = m6_retry.next_attempt({}, feedback, token)
    messages = m6_input.messages(source, repair=feedback, previous=invalid)
    supplied = json.loads(messages[-1]['content'].splitlines()[-1])['previous_decision']
    if not historical:
        visible = json.loads(messages[1]['content'].splitlines()[-1])['allowed_refs']['history_ids']
        assert set(supplied['opportunity']['history_ids']).issubset(visible)
    else:
        assert 'opportunity' not in supplied

    class SavedAttempt:
        def execute(self, query, parameters):
            assert 'assessment_llm_attempts' in query and parameters == (work, token)
            return self

        def fetchone(self):
            return {'response_json': {'content': invalid}}

    saved = {'messages_json': messages, 'response_json': {'m6_repair_request': repair}}
    regenerated, previous = m6.replay_context(SavedAttempt(), work, saved, source)
    assert regenerated == messages and previous == decision
    initial = {'content': json.dumps(original)}
    corrected = {'content': json.dumps(changed)}
    assert m6.decode_result(initial, source, previous)[0]['level'] == level
    assert m6.decode_result(corrected, source)[0]['level'] == level
    with pytest.raises(ValueError, match=reason):
        m6.decode_result(corrected, source, previous)


def test_repair_keeps_original_spans_and_materials_in_any_order():
    source = frozen_source()
    raw, _, _ = rejected_and_feedback(source)
    second_span = next(ref for ref in m6_fragments.catalog(source)[0] if ref.endswith('.f2'))
    materials = [entry['id'] for entry in source['as']['recording']['history'] if entry['kind'] == 'material']
    original = {**raw, 'opportunity': {**raw['opportunity'], 'history_ids': materials[:2]}}
    _, _, feedback = rejected_and_feedback(source, original)
    repair, _ = m6_retry.next_attempt({}, feedback, uuid4())
    previous = m6_retry.previous_wire(source, repair, original)
    reordered = {**original, 'opportunity': {**original['opportunity'], 'history_ids': materials[1::-1]}}
    added = {**reordered, 'fragments': [{'fragment_id': second_span}, *original['fragments']]}
    accepted, _ = m6.decode_result({'content': json.dumps(added)}, source, previous)
    assert accepted['opportunity']['history_ids'] == materials[1::-1]
    assert len(accepted['fragments']) == 2

    _, _, feedback = rejected_and_feedback(source, added)
    repair, _ = m6_retry.next_attempt({}, feedback, uuid4())
    previous = m6_retry.previous_wire(source, repair, added)
    reordered = {**added, 'fragments': added['fragments'][::-1]}
    assert m6.decode_result({'content': json.dumps(reordered)}, source, previous)[0] == accepted
