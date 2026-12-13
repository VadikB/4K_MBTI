from copy import deepcopy
import json

import pytest

from Api.assessment import addressing, llm_retry, m6, m6_input, m6_result, m6_retry, runtime


def event(index, kind, author='system', recipients=(), text=None, **payload):
    if kind == 'material':
        payload['text'], text = text, None
    return {'situation_id': 'case', 'id': f'event-{index}', 'sequence_no': index, 'kind': kind,
            'author': author, 'recipients': list(recipients), 'text': text, 'payload': payload}


def factual_source(*, missing=False):
    final = {
        'situation_id': 'case', 'source': {'spec': {'body': {'opening': {'order': ['M01']}}}},
        'generated': {'items': {'M01': 'Начало', 'M02': 'hidden-payload'},
                      'body': {'scene': 'Условия', 'assignment': 'Задача', 'default_recipients': ['peer'],
                               'actors': [{'id': 'peer', 'name': 'Коллега', 'role': 'hidden-role', 'active': True}]}},
        'runtime': {'internal': 'hidden-state'}, 'draft': {'text': 'hidden-draft'},
        'presented_at': None, 'closed_at': None, 'close_reason': 'synthetic',
        'history': [
            event(1, 'opened'),
            event(2, 'material', recipients=['peer' if missing else 'participant'],
                  material_id='M01', text='Начало', basis=['hidden-basis']),
            event(3, 'material', recipients=['peer'], material_id='M02', text='hidden-payload'),
            event(4, 'turn', 'peer', ['peer'], 'hidden-turn'),
            event(5, 'turn', 'peer', ['participant'], 'Вопрос коллеги'),
            event(6, 'turn', 'participant', ['peer'], 'Сверяю обе записи.'),
            event(7, 'closed', reason='hidden-close'),
        ],
    }
    return {
        'schema_version': 2, 'assessment_id': 'synthetic', 'context': {}, 'criterion': {'L1': 'Проверка'},
        'as': {'recording': m6_input.factual_recording(final)},
        'target': {'indicator_id': 'K1.I01', 'm2_version': 'v1.1', 'Место': ['hidden-target']},
        'mechanism': m6_input.prompt_package(m6_input.FACTUAL_PREVIOUS_VERSION),
    }


def decision(*, turn='event-6', level='L1'):
    return {'outcome': 'level', 'level': level, 'rationale': 'Проверка',
            'opportunity': {'status': 'present', 'basis': 'Задание', 'history_ids': ['event-2']},
            'fragments': [{'turn_id': turn, 'quote': 'Сверяю обе записи.'}] if level != 'L0' else []}


def diagnose(value, source):
    content = json.dumps(value, ensure_ascii=False)
    with pytest.raises(ValueError) as error:
        m6.decode_result({'content': content}, source)
    feedback = m6_retry.response_feedback(error.value, content)
    return m6_retry.factual_feedback(feedback, content, source)


def test_factual_request_uses_visible_delivery_and_keeps_reassessment_independent():
    source = factual_source()
    previous = decision(turn='event-5')
    feedback = diagnose(previous, source)
    assert feedback['class'] == 'reassessment'
    assert feedback['code'] == 'M6_FRAGMENT_NOT_PARTICIPANT_TURN'
    wire = m6_input.messages(source, repair=feedback, previous='hidden-provider-response')
    assert all('hidden-' not in message['content'] for message in wire)
    request = json.loads(wire[1]['content'].rsplit('\n', 1)[1])
    assert request['allowed_refs'] == {
        'history_ids': ['event-1', 'event-2', 'event-5', 'event-6', 'event-7'],
        'participant_turn_ids': ['event-6'],
    }
    assert request['as']['recording']['visible_dialogue']['active_addressee_ids'] == ['peer']
    assert request['as']['recording']['opening_delivery'] == {'unconfirmed_count': 0}
    assert m6_result.canonicalize(decision(level='L0'), source)['level'] == 'L0'
    scheduled, _ = llm_retry.next_attempt({}, feedback, 'first')
    assert llm_retry.next_attempt(scheduled, feedback, 'second') == (None, False)


def test_technical_repair_requires_an_already_verifiable_decision():
    source = factual_source()
    value = {**decision(), 'unsupported': 'hidden-provider-extra'}
    feedback = diagnose(value, source)
    assert feedback['class'] == 'response'
    assert feedback['previous_decision']['fragments'] == decision()['fragments']
    wire = m6_input.messages(source, repair=feedback, previous=json.dumps(value))
    assert all('hidden-provider-extra' not in message['content'] for message in wire)
    with pytest.raises(ValueError, match='M6_REPAIR_CHANGED_LEVEL'):
        m6_result.canonicalize(decision(level='L0'), source, value)
    value['fragments'][0]['turn_id'] = 'event-5'
    assert diagnose(value, source)['class'] == 'reassessment'


def test_unconfirmed_opening_cannot_yield_a_level_even_with_an_observed_action():
    source = factual_source(missing=True)
    value = decision()
    value['opportunity']['history_ids'] = ['event-6']
    assert source['as']['recording']['opening_delivery']['unconfirmed_material_ids'] == ['M01']
    with pytest.raises(ValueError, match='M6_OPENING_DELIVERY_UNCONFIRMED'):
        m6_result.canonicalize(value, source)
    value.update(outcome='no_opportunity', level=None, fragments=[])
    value['opportunity']['status'] = 'absent'
    with pytest.raises(ValueError, match='M6_OPENING_DELIVERY_UNCONFIRMED'):
        m6_result.canonicalize(value, source)


def test_addressing_uses_formal_actors_at_admission_and_checks_actual_addresses():
    policy = addressing.compile_policy({
        'ref': {'id': 'synthetic'}, 'start_ids': [], 'material_ids': ['DOC', 'DATA'],
        'roles': {'LEFT': {'known_material_ids': ['DOC', 'DATA']}, 'RIGHT': {'known_material_ids': []}},
        'private_material_ids': ['DOC'],
        'events': [{'id': 'notify', 'kind': 'reply', 'audience': 'addressed'},
                   {'id': 'share', 'kind': 'delivery', 'audience': 'addressed', 'delivery_id': 'DATA'}],
    })
    source = {'spec': {'body': {'material_addressing': policy}}}
    candidate = {'opening': {'items': [], 'recipients': ['participant']}, 'actors': [],
                 'events': [{'id': 'notify', 'kind': 'reveal', 'actor': 'left', 'recipients': ['participant'],
                             'items': ['DOC'], 'audience': 'actual'}]}
    addressing.validate_candidate(source, candidate)
    tampered = deepcopy(candidate)
    tampered['events'][0]['recipients'].append('right')
    with pytest.raises(addressing.AddressingError) as denied:
        addressing.validate_candidate(source, tampered)
    assert denied.value.details['recipient'] == 'right'
    tampered = deepcopy(candidate)
    tampered['events'][0]['actor'] = ['left', 'right']
    with pytest.raises(addressing.AddressingError):
        addressing.validate_candidate(source, tampered)
    share = {'id': 'share', 'kind': 'reveal', 'actor': 'left', 'audience': 'actual'}
    addressing.check(source, share, ['DATA'], ['right'], actual=['right'])
    with pytest.raises(addressing.AddressingError):
        addressing.check(source, share, ['DATA'], ['right'], actual=['left'])
    situation = {'input_json': source,
                 'generated_json': {'items': {'DOC': 'Содержимое'}, 'body': candidate}}
    # No connection is needed to reject a prohibited delivery before its first write.
    with pytest.raises(addressing.AddressingError):
        runtime.deliver(None, situation, ['DOC'], ['right'], None, event_id='notify')
