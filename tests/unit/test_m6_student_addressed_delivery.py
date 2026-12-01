import pytest

from Api.m6_input_resolver_v2 import _battery_delivery


@pytest.mark.parametrize('recipients, recorded, allowed', [
    (['assessee'], ['assessee'], True),
    (['assessee', 'DASHA'], ['assessee', 'DASHA'], True),
    (['assessee', 'DASHA'], ['assessee'], False),
    (['DASHA'], ['DASHA'], False),
    (['assessee', 'ARTEM'], ['assessee', 'ARTEM'], False),
    (['assessee', 'DASHA', 'DASHA'], ['assessee', 'DASHA', 'DASHA'], False),
])
def test_student_m6_delivery_binds_recipients_to_saved_turn_decision(recipients, recorded, allowed):
    material = {'Название': 'Исправленная сводка', 'Текст': 'Данные и основание исправления.'}
    design = {
        'student': True, 'roles': {'ARTEM': {}, 'DASHA': {}}, 'concrete_materials': {'M06': material},
        'events': [{
            'id': 'R03', 'kind': 'delivery', 'delivery_id': 'M06', 'audience': 'addressed',
            'addressed_delivery': True, 'speaker_ids': ['ARTEM'], 'author_id': 'ARTEM',
        }],
    }
    event = {
        'sequence_no': 2, 'material_id': 'M06',
        'cause': {'rule_id': 'R03', 'turn_id': 'turn', 'decision_id': 'decision'},
        'payload': {
            'scenario_event_id': 'R03', 'recipient_ids': recipients, 'speaker_id': 'ARTEM', 'author_id': 'ARTEM',
            'content': {'material_id': 'M06', 'title': material['Название'], 'text': material['Текст']},
        },
    }
    turns = {'turn': {'turn_id': 'turn', 'speaker_type': 'assessee', 'sequence_no': 1}}
    decisions = {'decision': {
        'rule_id': 'R03', 'outcome': 'TRUE',
        'decision': {'code': 'MATCH', 'turn_ids': ['turn'], 'details': {'recipient_ids': recorded}},
    }}

    if allowed:
        assert _battery_delivery(design, event, turns, decisions, 'document') == material
    else:
        with pytest.raises(ValueError, match=r'^SOURCE_UNRESOLVED:document\.payload\.recipient_ids$'):
            _battery_delivery(design, event, turns, decisions, 'document')
