"""Адресная диагностика конфликтов одного завершённого эпизода."""
import json
from uuid import uuid4

import pytest

from Api.assessment import m6, m6_fragments, m6_input, m6_retry
from Api.assessment.m6_result import ONE_REPLY_OPPORTUNITY_VERSION
from tests.one_reply_m6 import evaluate
from tests.unit.test_one_reply_m6 import _snapshot, _source


CONFLICT = 'M6_EPISODE_DECISION_CONFLICT'


@pytest.mark.parametrize(('defect', 'path'), [
    ('uncertain_absence', ['decision']),
    ('absence_with_reference', ['fragments']),
    ('unspecified_absence', ['action_proof', 'manifestation']),
])
def test_conflict_feedback_addresses_the_first_failed_rule(defect, path):
    source = _source(*_snapshot(mechanism_version=ONE_REPLY_OPPORTUNITY_VERSION))
    messages = m6_input.messages(source)
    model = json.loads(evaluate(messages, {'kind': 'm6_indicator'}, decision='L0')['content'])
    if defect == 'uncertain_absence':
        model['decision'] = 'insufficient_data'
    elif defect == 'absence_with_reference':
        model['fragments'] = [{'fragment_id': next(iter(m6_fragments.catalog(source)[0]))}]
    else:
        model['action_proof']['manifestation'] = 'none'
    model['rationale'] = 'Контрольный маркер предыдущего объяснения'
    content = json.dumps(model, ensure_ascii=False)
    with pytest.raises(ValueError, match=CONFLICT) as rejected:
        m6.decode_result({'content': content}, source)
    feedback = m6_retry.response_feedback(rejected.value, content, source)
    issue, = feedback['issues']
    assert issue['path'] == path and issue['code'] == CONFLICT
    assert issue['expected']
    feedback = m6_retry.factual_feedback(feedback, content, source)
    assert feedback['class'] == 'reassessment' and 'previous_decision' not in feedback
    queued, delay = m6_retry.next_attempt({}, feedback, uuid4())
    assert queued['m6_repair'] == feedback and not delay
    reassessment = m6_input.messages(source, repair=feedback, previous=content)
    assert reassessment[:2] == messages
    instruction = reassessment[-1]['content']
    assert 'Контрольный маркер' not in instruction and '{"decision":"L0"' not in instruction
    assert json.loads(instruction.splitlines()[-1]) == {'feedback': feedback}
    assert m6_retry.next_attempt(queued, feedback, uuid4()) == (None, False)


def test_l0_with_exact_reference_and_earlier_action_validation():
    source = _source(*_snapshot(mechanism_version=ONE_REPLY_OPPORTUNITY_VERSION))
    response = evaluate(m6_input.messages(source), {'kind': 'm6_indicator'})
    wire = json.loads(response['content'])
    accepted, _ = m6.decode_result({'content': json.dumps({**wire, 'decision': 'L0'})}, source)
    assert accepted['level'] == 'L0' and accepted['fragments'][0]['quote'] == 'Предлагаю сверить заявки.'
    wire['action_proof']['manifestation'] = 'absent_in_complete_episode'
    with pytest.raises(ValueError, match='M6_ACTION_UNSUPPORTED'):
        m6.decode_result({'content': json.dumps(wire)}, source)


def test_wire_duplicate_scalar_preserves_only_an_identical_decision():
    source = _source(*_snapshot(mechanism_version=ONE_REPLY_OPPORTUNITY_VERSION))
    response = evaluate(m6_input.messages(source), {'kind': 'm6_indicator'})
    good, _ = m6.decode_result(response, source)
    duplicate = response['content'].replace('"decision": "L2"', '"decision": "L2", "decision": "L2"', 1)
    audit = []
    accepted, _ = m6.decode_result({'content': duplicate}, source, wire_audit=audit)
    assert accepted == good
    entry, = audit
    assert entry['reason'] == 'identical_json_key' and entry['path'] == ['decision']
    with pytest.raises(ValueError, match='AS_DUPLICATE_JSON_FIELD'):
        m6.decode_result({'content': duplicate.replace('"decision": "L2",', '"decision": "L1",', 1)}, source)
