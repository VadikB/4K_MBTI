from copy import deepcopy
import json
from pathlib import Path

import pytest

from Api.assessment import m6, m6_input, m6_result, m6_retry
from Api.llm.contracts import LlmGatewayError


FIXTURE = Path(__file__).parents[1] / 'fixtures' / 'assessment_m6_rejections_2_2_7.json'
ROWS = json.loads(FIXTURE.read_text())


def source(quotes=('Гипотеза 🧪 проверена.',)):
    return {
        'schema_version': 1, 'assessment_id': 'synthetic', 'context': {},
        'criterion': {}, 'target': {'indicator_id': 'K1.I01', 'm2_version': 'v1.1'},
        'mechanism': m6_input.prompt_package(m6_input.ADDRESSABLE_VERSION),
        'as': {'recording': {'history': [
            {'id': 'opened', 'kind': 'opened', 'sequence_no': 1},
            {'id': 'participant', 'kind': 'turn', 'author': 'participant',
             'sequence_no': 2, 'text': '🔹 ' + ' '.join(quotes)},
            {'id': 'actor', 'kind': 'turn', 'author': 'actor', 'sequence_no': 3, 'text': quotes[0]},
        ]}},
    }


def candidate(level='L2', quotes=('Гипотеза 🧪 проверена.',)):
    return {'outcome': 'level', 'level': level, 'rationale': 'Синтетическое обоснование',
            'opportunity': {'status': 'present', 'basis': 'Синтетическая возможность', 'history_ids': ['opened']},
            'fragments': [{'turn_id': 'participant', 'quote': quote} for quote in quotes]}


@pytest.mark.parametrize('row', ROWS, ids=lambda row: f"{row['case']}-{row['indicator']}-{row['attempt']}")
def test_each_saved_rejection_has_addressable_repair(row):
    raw = json.dumps(row['shape'], ensure_ascii=False)
    quotes = tuple(f'Фрагмент {i:02}.' for i in range(len(row['shape']['fragments'])))
    frozen = source(quotes)
    original = deepcopy(frozen)
    with pytest.raises(ValueError) as rejected:
        m6.decode_result({'content': raw}, frozen)
    feedback = m6_retry.response_feedback(rejected.value, raw)
    assert feedback['code'] == 'M6_OUTPUT_SCHEMA_INVALID'
    paths = {tuple(issue['path']) for issue in feedback['issues']}
    if any(fragment['quote'] == '' for fragment in row['shape']['fragments']):
        assert ('fragments', 0, 'quote') in paths
    else:
        assert len(row['shape']['fragments']) == 20
    assert any(issue['code'] == 'extra_forbidden' for issue in feedback['issues'])
    retry, delay = m6_retry.next_attempt({}, feedback, 'prior-attempt')
    assert not delay
    first = m6_input.messages(frozen)
    repaired = m6_input.messages(frozen, repair=retry['m6_repair'], previous=raw)
    assert repaired[:2] == first
    assert json.loads(repaired[2]['content'].splitlines()[-1])['feedback'] == feedback
    assert m6_retry.next_attempt(retry, feedback, 'again') == (None, False)
    # A controlled provider supplies new evidence from a synthetic closed record.
    corrected = candidate(row['shape']['level'], quotes)
    canonical, _ = m6.decode_result({'content': json.dumps(corrected)}, frozen, row['shape'])
    assert canonical['level'] == row['shape']['level']
    assert [f['quote'] for f in canonical['fragments']] == list(quotes)
    assert canonical['indicator_id'] == frozen['target']['indicator_id']
    assert frozen == original


def test_v2_schema_and_unicode_offsets():
    frozen = source()
    files = frozen['mechanism']['files']
    assert json.loads(files['response.schema.json']) == m6_result.WireResult.model_json_schema()
    result = m6_result.canonicalize(candidate(), frozen)
    fragment, = result['fragments']
    assert fragment['start'] == 2
    assert frozen['as']['recording']['history'][1]['text'][fragment['start']:fragment['end']] == fragment['quote']
    for turn_id, quote, code in [('actor', fragment['quote'], 'NOT_PARTICIPANT'),
                                ('participant', 'выдумка', 'QUOTE_MISMATCH')]:
        bad = candidate()
        bad['fragments'][0].update(turn_id=turn_id, quote=quote)
        with pytest.raises(m6_result.ResponseIssue, match=code):
            m6_result.canonicalize(bad, frozen)
    with pytest.raises(m6_result.ResponseIssue, match='AMBIGUOUS'):
        m6_result.canonicalize(candidate(), source(('Гипотеза 🧪 проверена.',)*2))


def test_addressable_repair_preserves_level_and_existing_citations():
    original = candidate()
    with pytest.raises(m6_result.ResponseIssue, match='CHANGED_LEVEL'):
        m6_result.canonicalize(candidate('L0', ()), source(), original)
    with pytest.raises(m6_result.ResponseIssue, match='DROPPED_FRAGMENT'):
        m6_result.canonicalize(candidate(quotes=('Дополнение.',)),
                               source(('Гипотеза 🧪 проверена.', 'Дополнение.')), original)


    ambiguous = source(('Гипотеза А.', 'Гипотеза Б.', 'Дополнение.'))
    prior = candidate(quotes=('Гипотеза',))
    with pytest.raises(m6_result.ResponseIssue, match='DROPPED_FRAGMENT'):
        m6_result.canonicalize(candidate(quotes=('Дополнение.',)), ambiguous, prior)
    result = m6_result.canonicalize(candidate(quotes=('Гипотеза Б.',)), ambiguous, prior)
    assert result['fragments'][0]['quote'] == 'Гипотеза Б.'


def test_absence_outcomes_and_transport_budget():
    zero = candidate('L0', ())
    assert m6_result.canonicalize(zero, source())['fragments'] == []
    absent = {**zero, 'outcome': 'no_opportunity', 'level': None,
              'opportunity': {**zero['opportunity'], 'status': 'absent'}}
    assert m6_result.canonicalize(absent, source())['level'] is None
    disputed = {**candidate(), 'outcome': 'insufficient_data', 'level': None}
    assert m6_result.canonicalize(disputed, source())['level'] is None
    with pytest.raises(ValueError, match='INCOMPLETE'):
        m6_result.canonicalize({**zero, 'outcome': 'technical_failure', 'level': None}, source())
    for status, category in [(429, 'transport'), (503, 'transport'), (401, 'permanent')]:
        failure = LlmGatewayError('opaque', sent={}, provider={
            'transport_attempts': [{'outcome': 'http_error', 'status': status}]})
        feedback = m6_retry.provider_feedback(failure)
        assert feedback['class'] == category
        state, delay = m6_retry.next_attempt({}, feedback, 'token')
        assert delay is (category == 'transport')
        assert m6_retry.next_attempt(state or {}, feedback, 'token') == (None, False)
