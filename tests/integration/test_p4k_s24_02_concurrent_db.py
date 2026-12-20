"""Independent HTTP/DB regression for two tabs at the written deadline."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest

from Api.assessment import m6, m6_input, runtime, storage, submission
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_assessment_runtime_db import drain
from tests.integration.test_assessment_u03_recipients_db import _command, _read, _receipt, _scope
from tests.one_reply_stand import controlled_as, one_reply_ready, or_db  # noqa: F401


pytestmark = pytest.mark.integration


def test_other_tab_draft_wins_before_deadline_and_is_never_submitted(one_reply_ready):
    s = one_reply_ready
    drain(s.connect, provider=controlled_as, at=s.clock.now)
    opened = payload(_command(s, _scope(_read(s), 'start', 'review-open')))
    assert opened['submission_contract'] == submission.CONTRACT
    assert opened['accepted_answers'] == 0
    current = opened['current_situation']
    path = f"{s.url}/runtime/{current['situation_id']}/draft"
    second = s.signed_in(s.participant)
    old_edit = {
        'expected_revision': current['revision'], 'expected_version': current['draft'].get('version', 0),
        'edit_id': str(uuid4()), 'text': 'Черновик старой вкладки',
    }
    old_draft = payload(s.owner.put(path, json=old_edit))
    stale = {
        **_scope(opened, 'submit', 'review-stale-submit'), 'confirmation': 'answer', 'expected_state': 'active',
        'text': old_draft['text'], 'draft_version': old_draft['version'], 'draft_edit_id': old_draft['edit_id'],
    }
    winning_edit = {
        **old_edit, 'expected_version': old_draft['version'],
        'edit_id': str(uuid4()), 'text': 'Новая правка второй вкладки, только черновик',
    }
    deadline = s.clock.now + timedelta(seconds=opened['timing']['time_budget_seconds'])
    s.clock.now = deadline - timedelta(microseconds=1)
    entered, release = Event(), Event()

    def arrive_late():
        entered.set()
        assert release.wait(timeout=10)
        return _command(s, stale)

    with ThreadPoolExecutor(max_workers=1) as pool:
        late = pool.submit(arrive_late)
        try:
            assert entered.wait(timeout=10)
            saved = payload(second.put(path, json=winning_edit))
        finally:
            release.set()
        refused = payload(late.result(timeout=15), 409)

    assert refused['detail'] == 'DRAFT_VERSION_CONFLICT'
    assert not _receipt(s, stale['request_id'])['accepted']
    before_expiry = _read(s)
    assert before_expiry['state'] == 'active' and before_expiry['accepted_answers'] == 0
    assert before_expiry['current_situation']['revision'] == current['revision']
    assert before_expiry['current_situation']['draft'] == saved

    s.clock.now = deadline
    expired = payload(s.owner.put(path, json={**old_edit, 'expected_version': old_draft['version']}), 409)
    assert expired['detail'] == 'ASSESSMENT_COLLECTION_CLOSED'
    assert expired['runtime']['close_reason'] == 'time_budget'
    assert expired['runtime']['accepted_answers'] == 0
    assert not _receipt(s, stale['request_id'])['accepted']

    with s.connect() as c:
        case = c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s',
                         (current['situation_id'],)).fetchone()
        final = case['final_json']
        digest = case['final_checksum']
        assert case['closed_at'] == deadline and final['draft'] == saved
        assert checksum(final) == digest
        assert sum(event['kind'] == 'closed' for event in final['history']) == 1
        facts = m6_input.factual_recording(final)
        assert facts['close_reason'] == 'time_budget'
        assert facts['submission'] is False and facts['has_text'] is False
        assert all(event['kind'] != 'turn' for event in facts['history'])
        collection = m6.collection(c, s.identity)
        assert collection['expected_pairs'] == collection['accepted_pairs'] == 0
        closed, = collection['closed_as']
        assert closed['records'] == []
        assert {item['reason'] for item in closed['unassessed_targets']} == {'interrupted'}

    assert payload(_command(s, stale, client=second), 409)['detail'] == 'ASSESSMENT_COLLECTION_CLOSED'
    assert not _receipt(s, stale['request_id'])['accepted']
    with s.connect() as c:
        row = storage.assessment(c, s.identity, lock=False)
        closed = storage.current(c, row)
        assert closed['final_checksum'] == digest and closed['final_json'] == final
        assert closed['draft_json'] == saved


@pytest.mark.parametrize('submit_first', [False, True])
def test_withdrawal_serializes_with_original_submit(one_reply_ready, monkeypatch, submit_first):
    s = one_reply_ready
    drain(s.connect, provider=controlled_as, at=s.clock.now)
    opened = payload(_command(s, _scope(_read(s), 'start', 'withdraw-open')))
    current = opened['current_situation']
    draft_url = f"{s.url}/runtime/{current['situation_id']}/draft"
    withdraw_url = f'{s.url}/runtime/receipt/withdraw'
    original_id = 'uncertain-submit'
    identifier = {'request_id': original_id}
    original_draft = {
        'expected_revision': current['revision'], 'expected_version': current['draft'].get('version', 0),
        'edit_id': str(uuid4()), 'text': 'Сохранённый черновик до неопределённой отправки.',
    }
    stored = payload(s.owner.put(draft_url, json=original_draft))
    command = {
        **_scope(opened, 'submit', original_id), 'expected_state': 'active', 'confirmation': 'answer',
        'text': stored['text'], 'draft_version': stored['version'], 'draft_edit_id': stored['edit_id'],
    }

    missing = {**identifier, 'accepted': False}
    assert _receipt(s, original_id) == missing
    payload(s.owner.post('/users/session/logout', json={}))
    s.owner = s.signed_in(s.participant)
    second_tab = s.signed_in(s.participant)
    for _ in range(2):
        assert _receipt(s, original_id) == missing
        fresh = _read(s)
        assert fresh['current_situation']['revision'] == current['revision']
        assert fresh['current_situation']['draft'] == stored
    with s.connect() as c:
        assert c.execute('SELECT id FROM assessment_actions WHERE assessment_id=%s AND request_id=%s',
                         (s.identity, original_id)).fetchone() is None
    assert s.signed_in(None).post(withdraw_url, json=identifier).status_code == 401
    assert s.admin.post(withdraw_url, json=identifier).status_code == 404
    assert _receipt(s, original_id) == missing

    first_holds_lock, second_started, release = Event(), Event(), Event()
    new_action = storage.new_action

    def wait_before_write(c, row, request_id, request, **kwargs):
        if request_id == original_id:
            first_holds_lock.set()
            assert release.wait(timeout=10)
        return new_action(c, row, request_id, request, **kwargs)

    second_operation = 'withdraw_command' if submit_first else 'command'
    operation = getattr(runtime, second_operation)

    def observe_second_request(*args, **kwargs):
        second_started.set()
        return operation(*args, **kwargs)

    monkeypatch.setattr(storage, 'new_action', wait_before_write)
    monkeypatch.setattr(runtime, second_operation, observe_second_request)

    def submit():
        return _command(s, command)

    def withdraw():
        return second_tab.post(withdraw_url, json=identifier)

    first, second = (submit, withdraw) if submit_first else (withdraw, submit)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_response = pool.submit(first)
        try:
            assert first_holds_lock.wait(timeout=10)
            second_response = pool.submit(second)
            assert second_started.wait(timeout=10)
            assert _receipt(s, original_id) == missing
            assert not second_response.done()
        finally:
            release.set()
        first_result = first_response.result(timeout=15)
        second_result = second_response.result(timeout=15)

    withdrawal_result = second_result if submit_first else first_result
    assert withdrawal_result.headers['cache-control'] == 'no-store'
    if submit_first:
        assert payload(first_result)['state'] == 'between'
        terminal = {**identifier, 'accepted': True, 'kind': 'submit'}
        submitted_text = command['text']
    else:
        terminal = {**missing, 'withdrawn': True}
        assert payload(second_result, 409)['detail'] == 'ASSESSMENT_COMMAND_WITHDRAWN'
        restored = _read(s)
        assert restored['state'] == 'active' and restored['accepted_answers'] == 0
        assert restored['current_situation']['revision'] == current['revision']
        assert restored['current_situation']['draft'] == stored
        retry = {'kind': 'retry', 'request_id': original_id, 'expected_position': opened['position']}
        assert payload(_command(s, retry), 409)['detail'] == 'ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT'
        updated = payload(s.owner.put(draft_url, json={
            **original_draft, 'expected_version': stored['version'], 'edit_id': str(uuid4()),
            'text': 'Новая редакция сохранена после отмены.'}))
        submitted_text = updated['text']
        command = {**command, 'request_id': 'replacement-submit', 'text': submitted_text,
                   'draft_version': updated['version'], 'draft_edit_id': updated['edit_id']}
        assert payload(_command(s, command))['state'] == 'between'

    assert payload(withdrawal_result) == terminal
    assert payload(withdraw()) == _receipt(s, original_id) == terminal
    assert payload(_command(s, command))['accepted_answers'] == 1
    assert payload(_command(s, {**command, 'text': 'Подмена'}),
                   409)['detail'] == 'ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT'
    with s.connect() as c:
        case = c.execute('SELECT final_json FROM assessment_situations WHERE situation_id=%s',
                         (current['situation_id'],)).fetchone()['final_json']
        assert [event['text'] for event in case['history'] if event['kind'] == 'turn'] == [submitted_text]
