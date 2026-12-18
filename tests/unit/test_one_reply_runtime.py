"""OR-04. Адресат и материалы закреплены до действий участника."""
import pytest

from Api.assessment import addressing, runtime
from Api.assessment.routes import Command, Draft
from Api.m5_case_runtime import checksum


SOURCE = {'execution': {'contract': 'one_reply_v1'}}
BODY = {'contract': 'one_reply_v1', 'reply': {'author': 'C1', 'label': 'Экономист', 'material_id': 'M02'},
        'materials': [{'id': 'P00', 'title': 'Введение'}, {'id': 'M03', 'title': 'Данные'},
                      {'id': 'M02', 'title': 'Обращение'}], 'end_event': 'E_END'}


def test_text_without_audience_is_addressed_only_to_author():
    command = Command(request_id='submit', kind='submit', expected_position=1, text='  Срок?\n')
    request = command.model_dump(exclude_none=True)
    assert 'recipients' not in request
    assert addressing.command_recipients(SOURCE, BODY, request) == ['C1']
    assert addressing.accepted_recipients(SOURCE, BODY, request, ['C1'])
    assert not addressing.accepted_recipients(SOURCE, BODY, request, ['participant'])
    assert not addressing.accepted_recipients(SOURCE, BODY, {**request, 'kind': 'turn'}, ['C1'])
    assert Draft(expected_version=0, text=command.text).recipients == []


@pytest.mark.parametrize('audience', [[], ['participant'], ['C1', 'C1'], ['C3'], ['C1', 'C3']])
def test_wrong_audience_is_rejected(audience):
    with pytest.raises(ValueError, match='ASSESSMENT_AUDIENCE_INVALID'):
        addressing.command_recipients(SOURCE, BODY, {'kind': 'submit', 'recipients': audience})


def test_projection_has_no_unpresented_or_private_data(monkeypatch):
    generated = {'body': BODY, 'items': {'M02': 'Срок?', 'P00': 'Задача', 'M03': 'Смета'},
                 'template': {'приватное': 'условие'}}
    row = {'plan_json': SOURCE}
    situation = {'input_json': SOURCE, 'input_checksum': checksum(SOURCE),
                 'generated_json': generated, 'generated_checksum': checksum(generated)}
    assert runtime._written_projection(None, row, {}, False) == {'materials': [], 'reply_to': None}
    monkeypatch.setattr(runtime, 'visible_items', lambda *args: generated['items'])
    assert runtime._written_projection(None, row, situation, True) == {
        'reply_to': 'Экономист',
        'materials': [{'title': 'Введение', 'text': 'Задача', 'question': False},
                      {'title': 'Данные', 'text': 'Смета', 'question': False},
                      {'title': 'Обращение', 'text': 'Срок?', 'question': True}]}
    monkeypatch.setattr(runtime, 'visible_items', lambda *args: {'P00': 'Задача'})
    with pytest.raises(ValueError, match='ASSESSMENT_UNKNOWN_MATERIAL'):
        runtime._written_projection(None, row, situation, True)
    generated['items']['M02'] = 'Подменено'
    with pytest.raises(ValueError, match='ASSESSMENT_CASE_CHECKSUM_MISMATCH'):
        runtime._written_body(row, situation)
