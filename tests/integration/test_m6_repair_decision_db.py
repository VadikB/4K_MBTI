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


def test_repair_of_verified_basis_preserves_neighbor_and_rejects_replay(or_db, monkeypatch):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.COMPLETENESS_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code='m6-repair-basis') as s:
        s.assignment = issue(s, program, s.participant, 'm6-repair-basis')
        prepare(s)
        submit_first(s)
        neighbor, material, absence = work_ids(s, 0)
        assert assess(s, neighbor, evaluate)['state'] == 'completed'
        before = inputs(s)

        for work, level, reason, path in (
            (material, 'L2', 'M6_REPAIR_DROPPED_OPPORTUNITY_REFERENCE', ['opportunity', 'history_ids']),
            (absence, 'L0', 'M6_REPAIR_CHANGED_L0_BASIS', ['action_proof', 'manifestation']),
        ):
            def initial(messages, job):
                result = evaluate(messages, job, decision=level)
                wire = json.loads(result['content'])
                return {**result, 'content': json.dumps({**wire, 'unknown': True})}

            attempts = []

            def repair(messages, job):
                attempts.append(messages)
                context = json.loads(messages[1]['content'].splitlines()[-1])
                decision = json.loads(messages[-1]['content'].splitlines()[-1])['previous_decision']
                anchors = decision['opportunity']['history_ids']
                assert set(anchors).issubset(context['allowed_refs']['history_ids'])
                result = evaluate(messages, job)
                wire = json.loads(result['content'])
                if work == material:
                    other = next(entry['id'] for entry in context['as']['recording']['history']
                                 if entry['kind'] == 'material' and entry['id'] not in anchors)
                    wire['opportunity']['history_ids'] = [other]
                else:
                    assert decision['action_proof']['manifestation'] == 'absent_in_complete_episode'
                    wire['decision'] = 'L0'
                return {**result, 'content': json.dumps(wire)}

            first = assess(s, work, initial)
            assert first['state'] == 'queued' and first['error_code'] == 'M6_OUTPUT_SCHEMA_INVALID'
            if work == absence:
                # Имитируем ещё не отправленный repair из очереди прежней версии.
                with s.connect() as c:
                    c.execute("""UPDATE assessment_work SET payload=payload
                        #- '{m6_repair,previous_decision,opportunity}' #- '{m6_repair,previous_decision,action_proof}'
                        WHERE id=%s""", (work,))
            final = assess(s, work, repair)
            assert final['state'] == 'failed' and final['result_json'] is None
            assert final['error_code'] == reason and len(attempts) == 1
            reply = s.platform.post(f'{s.url}/m6/{work}/revalidate')
            assert reply.status_code == 409 and reply.json()['detail'] == reason
            with s.connect() as c:
                stored = c.execute("""SELECT disposition, messages_json, response_json
                    FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at,id""", (work,)).fetchall()
                assert [attempt['disposition'] for attempt in stored] == ['rejected', 'rejected']
                assert worker.claim(c, work) is None
            assert stored[-1]['messages_json'] == attempts[0]
            [problem] = stored[-1]['response_json']['m6_feedback']['issues']
            assert problem['code'] == reason and problem['path'] == path

        assert packet(s)['accepted_pairs'] == 1 and inputs(s) == before
