"""Повторная валидация сохранённого repair применяет тот же проверенный уровень."""
import json
from unittest.mock import Mock

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import worker
from scripts.release_specialist_test import install_working_on_stand
from tests.integration.test_p4k_s24_03_db import inputs, packet
from tests.integration.test_p4k_s24_03a_db import assess, submit_first, work_ids
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import issue, or_db, organization, prepare  # noqa: F401


pytestmark = pytest.mark.integration


def test_revalidate_rejects_changed_confirmed_level_and_preserves_saved_pair(or_db, monkeypatch):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.COMPLETENESS_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code='m6-repair') as s:
        s.assignment = issue(s, program, s.participant, 'm6-repair')
        prepare(s)
        submit_first(s)
        changed_work, correct_work, *_ = work_ids(s, 0)
        before = {item['id']: item['input_checksum'] for item in inputs(s)}

        def add_unknown(messages, job):
            result = evaluate(messages, job)
            return {**result, 'content': json.dumps({**json.loads(result['content']), 'unknown': True})}

        def correction(messages, job, *, level):
            instructions = json.loads(messages[-1]['content'].splitlines()[-1])
            assert instructions['previous_decision']['level'] == 'L2'
            assert '{"decision":"L0"' in messages[-1]['content']
            return evaluate(messages, job, decision=level)

        for work, level in ((changed_work, 'L3'), (correct_work, 'L2')):
            initial = assess(s, work, add_unknown)
            assert initial['state'] == 'queued' and initial['result_json'] is None
            assert initial['error_code'] == 'M6_OUTPUT_SCHEMA_INVALID'
            final = assess(s, work, lambda m, j: correction(m, j, level=level))
            if level == 'L3':
                assert final['state'] == 'failed' and final['result_json'] is None
                assert final['error_code'] == 'M6_REPAIR_CHANGED_LEVEL'
            else:
                assert final['state'] == 'completed' and final['result_json']['result']['level'] == 'L2'

        after = inputs(s)
        assert {item['id']: item['input_checksum'] for item in after} == before
        assert packet(s)['accepted_pairs'] == 1
        for work, reason in ((changed_work, 'M6_REPAIR_CHANGED_LEVEL'), (correct_work, 'M6_NOT_RETRYABLE')):
            revalidate = s.platform.post(f'{s.url}/m6/{work}/revalidate')
            assert revalidate.status_code == 409 and revalidate.json()['detail'] == reason
        with s.connect() as c:
            for work in (changed_work, correct_work):
                assert worker.claim(c, work) is None
                attempts = c.execute(
                    'SELECT disposition FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at,id',
                    (work,)).fetchall()
                assert [entry['disposition'] for entry in attempts] == [
                    'rejected', 'applied' if work == correct_work else 'rejected']
            saved_job = dict(c.execute('SELECT * FROM assessment_work WHERE id=%s', (correct_work,)).fetchone())
        provider = Mock(side_effect=AssertionError('Принятая пара повторно не обрабатывается'))
        worker.process(s.connect, {**saved_job, 'state': 'running'}, provider)
        assert not provider.called and inputs(s) == after
