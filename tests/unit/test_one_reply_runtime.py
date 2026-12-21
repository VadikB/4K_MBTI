"""OR-04. Адресат и материалы закреплены до действий участника."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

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


@pytest.fixture
def final_record(monkeypatch):
    assessment_id, situation_id = uuid4(), uuid4()
    at = datetime(2026, 12, 20, tzinfo=timezone.utc)
    last = {'situation_id': situation_id, 'position': 1, 'case_id': 'case-2', 'case_version': '2',
            'presented_at': at, 'closed_at': at, 'close_reason': submission.TEXT, 'final_checksum': 'case-2-sum'}
    previous = {**last, 'situation_id': uuid4(), 'position': 0, 'case_id': 'case-1'}
    composition = runtime.db.encoded({'plan_checksum': 'plan-sum', 'presented': [previous, last]})
    row = {'assessment_id': assessment_id, 'position': 1, 'collection_json': composition,
           'plan_checksum': 'plan-sum', 'collection_checksum': checksum(composition)}
    c = MagicMock()
    c.execute.return_value.fetchone.return_value = {**last, 'state': 'closed'}
    material = {'title': 'Задание', 'text': 'Выберите шаг.', 'question': True}
    monkeypatch.setattr(runtime, '_written_projection', lambda *_: {'materials': [material]})
    return c, row, last, material


@pytest.mark.parametrize(('events', 'answer'), [
    ([{'text': '  Ответ 🚀\n', 'submission': True}], '  Ответ 🚀\n'),
    ([], None),
    ([{'text': 'Ответ', 'submission': 'true'}], None),
    ([{'text': ' \t', 'submission': True}], None),
    ([{'text': 'Один', 'submission': True}, {'text': 'Другой', 'submission': True}], None),
])
def test_final_projection_uses_only_single_confirmed_answer(final_record, events, answer, caplog):
    c, row, last, material = final_record
    c.execute.return_value.fetchall.return_value = events
    view = runtime._final_written_situation(c, row)
    assert view == {'situation_id': str(last['situation_id']), 'position': 1, 'case_id': 'case-2',
                    'case_version': '2', 'close_reason': submission.TEXT, 'state': 'closed',
                    'materials': [material], 'accepted_reply': answer}
    assert [query.args[1] for query in c.execute.call_args_list] == [
        (row['assessment_id'], last['situation_id'], last['position']), (last['situation_id'], 2)]
    assert ('ASSESSMENT_FINAL_SUBMISSION_UNCONFIRMED' in caplog.messages) == (answer is None)


@pytest.mark.parametrize('bad_source', ['checksum', 'order', 'identity', 'case_outcome'])
def test_inconsistent_collection_never_falls_back_to_another_situation(final_record, bad_source, caplog):
    c, row, last, _ = final_record
    composition = row['collection_json']
    if bad_source == 'checksum':
        row['collection_checksum'] = 'mismatched'
    elif bad_source == 'order':
        composition['presented'].reverse()
        row['collection_checksum'] = checksum(composition)
    elif bad_source == 'identity':
        c.execute.return_value.fetchone.return_value = None
    else:
        c.execute.return_value.fetchone.return_value = {**last, 'state': 'closed', 'close_reason': submission.SKIPPED}
    assert runtime._final_written_situation(c, row) is None
    assert 'ASSESSMENT_FINAL_SITUATION_UNAVAILABLE' in caplog.messages
    assert c.execute.call_count <= 1


@pytest.mark.parametrize('hours', [3, -4])
def test_final_projection_checks_instants_across_database_time_zones(final_record, hours):
    c, row, last, _ = final_record
    selected = c.execute.return_value.fetchone.return_value
    zone = timezone(timedelta(hours=hours))
    for field in ('presented_at', 'closed_at'):
        selected[field] = last[field].astimezone(zone)
    assert runtime._last_presented_situation(c, row) == selected
    for field in ('presented_at', 'closed_at'):
        selected[field] += timedelta(microseconds=1)
        with pytest.raises(ValueError, match='ASSESSMENT_FINAL_SITUATION_MISMATCH'):
            runtime._last_presented_situation(c, row)
        selected[field] = last[field].astimezone(zone)


@pytest.mark.parametrize('bad_date', [None, 'invalid', '2026-12-20T00:00:00', '0001-01-01T00:00:00+03:00'],
                         ids=['missing', 'invalid', 'without-timezone', 'out-of-range-in-utc'])
def test_final_projection_with_invalid_saved_timestamp_is_unavailable(final_record, bad_date, caplog):
    c, row, _, _ = final_record
    composition = row['collection_json']
    composition['presented'][-1]['closed_at'] = bad_date
    row['collection_checksum'] = checksum(composition)
    assert runtime._final_written_situation(c, row) is None
    assert 'ASSESSMENT_FINAL_SITUATION_UNAVAILABLE' in caplog.messages


def test_calendar_deadline_during_next_case_preserves_the_working_budget():
    started = datetime(2026, 12, 20, tzinfo=timezone.utc)
    deadline = started + timedelta(hours=72)
    row = {'started_at': started,
           'plan_json': {'timing': {'time_budget_seconds': 7200, 'calendar_window_seconds': 259200}}}
    active = {'kind': 'active', 'started_at': started}
    continuous = runtime.clock.inspect(row, [active], deadline)
    assert continuous['reason'] == 'time_budget' and continuous['remaining_seconds'] == 0

    next_opened = deadline - timedelta(minutes=1)
    intervals = [{**active, 'ended_at': started}, {**active, 'started_at': next_opened}]
    before = runtime.clock.inspect(row, intervals, next_opened)
    assert before['reason'] is None and before['remaining_seconds'] == 7200
    after = runtime.clock.inspect(row, intervals, deadline)
    assert after['reason'] == 'calendar_deadline' and after['expired_at'] == deadline
    assert after['remaining_seconds'] == 7140
