"""Уже захваченную работу нельзя продолжить после снятия старого диалога."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from Api.assessment import m6, recovery, retirement, storage, worker


@pytest.fixture
def withdrawn(monkeypatch):
    row = {'assessment_id': 'old', 'status': 'active',
           'plan_json': {'program': {'code': 'specialist_pilot', 'version': '2.3'}}}
    monkeypatch.setattr(storage, 'assessment', lambda *args, **kwargs: row)
    for service in (worker, recovery):
        monkeypatch.setattr(service, 'lock_purge', lambda c: None)
        monkeypatch.setattr(service, 'assignment_scope',
                            lambda *args, **kwargs: {'status': 'active', 'revoked_at': None})
    return row


@pytest.mark.parametrize('status', ['active', 'collection_closed'])
@pytest.mark.parametrize('kind', ['prepare', 'review', 'dialogue', 'character'])
def test_stale_job_cannot_resume_dialogue(withdrawn, status, kind):
    withdrawn['status'] = status
    c, provider = Mock(), Mock()
    worker.process(lambda: nullcontext(c), {'kind': kind, 'assessment_id': 'old'}, provider)
    provider.assert_not_called()
    c.execute.assert_not_called()


@pytest.mark.parametrize('status', ['active', 'collection_closed'])
@pytest.mark.parametrize('operator', [False, True])
def test_retry_cannot_return_old_dialogue_receipt(withdrawn, status, operator):
    withdrawn['status'] = status
    c = Mock()
    with pytest.raises(recovery.Conflict, match=retirement.ERROR) as failure:
        recovery.retry(c, 'old', 1, 'same-request', {}, problem_reference='ref' if operator else None)
    assert failure.value.state['recovery']['state'] == 'obsolete'
    assert 'runtime' not in failure.value.state
    c.execute.assert_not_called()


def test_direct_m6_and_revalidation_wait_for_closed_assessment(withdrawn):
    c, provider = Mock(), Mock()
    m6.fanout(c, withdrawn, {})
    m6.process(lambda: nullcontext(c), {'kind': 'm6_indicator', 'assessment_id': 'old'}, provider)
    with pytest.raises(ValueError, match=retirement.ERROR):
        m6.retry(c, 'old', 'work', revalidate=True)
    provider.assert_not_called()
    c.execute.assert_not_called()
    withdrawn['status'] = 'collection_closed'
    assert not m6._waiting(withdrawn)
    withdrawn['status'] = 'active'
    withdrawn['plan_json']['program']['code'] = 'student_pilot'
    assert not m6._waiting(withdrawn)
