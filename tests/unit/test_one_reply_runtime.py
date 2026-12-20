"""OR-04. Адресат и материалы закреплены до действий участника."""
import pytest

from Api.assessment import addressing, participant_opening, recovery, runtime, submission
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


@pytest.mark.parametrize(('phase', 'position', 'case_state', 'explicit_error', 'legacy_error'), [
    ('preparing', 0, 'preparing', 'ASSESSMENT_CASE_NOT_READY', None),
    ('ready', 0, 'ready', None, None),
    ('between', 1, None, 'ASSESSMENT_CASE_NOT_READY', None),
    ('between', 1, 'preparing', 'ASSESSMENT_CASE_NOT_READY', None),
    ('between', 1, 'failed', 'ASSESSMENT_CASE_NOT_READY', None),
    ('between', 1, 'ready', None, None),
    ('waiting', 1, 'ready', 'ASSESSMENT_START_STATE_INVALID', 'ASSESSMENT_START_STATE_INVALID'),
    ('active', 1, 'active', 'ASSESSMENT_START_STATE_INVALID', 'ASSESSMENT_START_STATE_INVALID'),
])
def test_opening_gate_uses_saved_contract(phase, position, case_state, explicit_error, legacy_error):
    written = {**SOURCE, **submission.freeze()}
    explicit = {**written, participant_opening.FIELD: participant_opening.CONTRACT}
    row = {'status': phase, 'position': position, 'continue_requested': phase == 'waiting'}
    situation = {'state': case_state, 'presented_at': None} if case_state else None
    assert runtime._transition_error({**row, 'plan_json': explicit}, situation) == explicit_error
    assert runtime._transition_error({**row, 'plan_json': written}, situation) == legacy_error


def test_recovery_scope_includes_opted_in_failed_next_case():
    plan = {**SOURCE, **submission.freeze()}
    row = {'status': 'between', 'position': 1, 'continue_requested': False, 'plan_json': plan}
    failed = {'state': 'failed', 'presented_at': None}
    assert not recovery.participant_preparation(row, failed)
    row['plan_json'] = {**plan, participant_opening.FIELD: participant_opening.CONTRACT}
    assert recovery.participant_preparation(row, failed)
    assert not recovery.participant_preparation(row, {**failed, 'presented_at': 'already delivered'})
