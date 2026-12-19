"""Independent HTTP/DB regression for two tabs at the written deadline."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest

from Api.assessment import m6, m6_input, storage, submission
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
