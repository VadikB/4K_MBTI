"""Принятие переоценки через очередь, историю и расчёт на той же AS."""
import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import m6, problems, results, total, worker
from Api.llm.contracts import LlmGatewayError
from Api.m5_case_runtime import checksum
from scripts.release_specialist_test import install_working_on_stand
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_p4k_s24_02_db import open_case
from tests.integration.test_p4k_s24_03_db import inputs, packet
from tests.integration.test_p4k_s24_03a_db import assess, submit_first, work_ids
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import issue, or_db, organization, prepare  # noqa: F401


pytestmark = pytest.mark.integration
CONFLICT = 'M6_EPISODE_DECISION_CONFLICT'


def conflicting(messages, job):
    response = evaluate(messages, job, decision='L0')
    source = json.loads(messages[1]['content'].splitlines()[-1])
    wire = json.loads(response['content'])
    wire['fragments'] = [{'fragment_id': source['participant_fragments'][0]['fragments'][0][0]}]
    wire['rationale'] = 'Контрольный маркер прошлого ответа'
    return {**response, 'content': json.dumps(wire, ensure_ascii=False)}


def read_attempts(s, work):
    with s.connect() as c:
        return c.execute("""SELECT messages_json, response_json, error_code, disposition
          FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at,id""", (work,)).fetchall()


@pytest.mark.parametrize('resolution', ['accepted', 'repeated_conflict', 'after_repair', 'transport'])
def test_written_conflict_keeps_pair_and_existing_budgets(or_db, monkeypatch, resolution):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.COMPLETENESS_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code='m6-conflict') as s:
        s.assignment = issue(s, program, s.participant, 'm6-conflict')
        prepare(s)
        first = submit_first(s)
        *other_works, work = work_ids(s, 0)
        terminal = resolution in {'repeated_conflict', 'after_repair'}

        def same_scalar(messages, job):
            response = evaluate(messages, job)
            content = response['content'].replace('"decision": "L2"', '"decision": "L2", "decision": "L2"', 1)
            assert content != response['content']
            return {**response, 'content': content}

        neighbor, *remaining = other_works
        assert assess(s, neighbor, same_scalar)['result_json']['result']['level'] == 'L2'
        [neighbor_attempt] = read_attempts(s, neighbor)
        assert neighbor_attempt['response_json']['wire_normalization'] == [
            {'path': ['decision'], 'reason': 'identical_json_key'}]
        for other in remaining:
            assert assess(s, other, evaluate)['state'] == 'completed'
        if not terminal:
            open_case(s, 1)
            journey.step(s, 'finish', 1)
        before = {item['id']: item for item in inputs(s)}
        assert packet(s)['collection_closed'] is not terminal
        assert not packet(s)['ready_for_total']
        calls = []
        previous_job = None

        def provider(messages, job):
            nonlocal previous_job
            assert job['id'] == work and job['priority'] == 3
            previous_job = job
            calls.append(messages)
            if len(calls) == 1 and resolution == 'transport':
                raise LlmGatewayError('synthetic timeout', sent={}, provider={
                    'transport_attempts': [{'outcome': 'timeout'}]})
            if len(calls) == 1 and resolution == 'after_repair':
                response = evaluate(messages, job, decision='L0')
                return {**response, 'content': json.dumps({**json.loads(response['content']), 'unknown': True})}
            if len(calls) == 1 or resolution in {'repeated_conflict', 'after_repair'} or (
                    resolution == 'transport' and len(calls) == 2):
                return conflicting(messages, job)
            feedback = json.loads(messages[-1]['content'].splitlines()[-1])['feedback']
            assert feedback['class'] == 'reassessment' and feedback['code'] == CONFLICT
            assert 'previous_decision' not in feedback
            assert 'Контрольный маркер' not in messages[-1]['content']
            assert '{"decision":"L0"' not in messages[-1]['content']
            return evaluate(messages, job, decision='L3')

        first_attempt = assess(s, work, provider)
        assert (first_attempt['state'], first_attempt['attempt'], first_attempt['result_json']) == ('queued', 1, None)
        assert first_attempt['error_code'] == {
            'transport': 'M6_PROVIDER_TEMPORARY', 'after_repair': 'M6_OUTPUT_SCHEMA_INVALID',
        }.get(resolution, CONFLICT)
        with s.connect() as c:
            assert total.register(c, s.identity) is None and results.logical(c, s.identity) is None
            if resolution == 'transport':
                assert worker.claim(c, work, at=s.clock.now) is None
        if resolution == 'transport':
            # The worker sets the lease using the database clock.
            with s.connect() as c:
                lease = c.execute('SELECT lease_until FROM assessment_work WHERE id=%s', (work,)).fetchone()['lease_until']
                claimed = worker.claim(c, work, at=lease)
                assert claimed and claimed['attempt'] == 2
            worker.process(s.connect, claimed, provider, at=lease)
            with s.connect() as c:
                current = c.execute('SELECT state, attempt, error_code FROM assessment_work WHERE id=%s', (work,)).fetchone()
            assert current == {'state': 'queued', 'attempt': 2, 'error_code': CONFLICT}

        at_budget = assess(s, work, provider)
        attempts = read_attempts(s, work)
        assert len(attempts) == len(calls) == (3 if resolution == 'transport' else 2)
        assert calls[0][:2] == calls[-1][:2]
        assert [row['messages_json'] for row in attempts] == calls
        assert attempts[-1]['response_json']['m6_repair_request']['m6_repair']['class'] == (
            'response' if resolution == 'after_repair' else 'reassessment')
        rejected = attempts[-2] if resolution != 'after_repair' else attempts[-1]
        assert rejected['error_code'] == CONFLICT and rejected['disposition'] == 'rejected'
        issue_data, = rejected['response_json']['m6_feedback']['issues']
        assert issue_data['path'] == ['fragments']
        original = {item['id']: item for item in inputs(s)}
        for identity, item in before.items():
            if item['result_checksum']:
                assert original[identity] == item
            else:
                assert original[identity]['input_checksum'] == item['input_checksum']
                assert (original[identity]['input_json']['as']['snapshot_checksum']
                        == item['input_json']['as']['snapshot_checksum'])

        no_provider = Mock(side_effect=AssertionError('Повторная доставка не обращается к LLM'))
        worker.process(s.connect, previous_job, no_provider)
        assert not no_provider.called and read_attempts(s, work) == attempts
        with s.connect() as c:
            assert worker.claim(c, work) is None

        if terminal:
            next_situation = open_case(s, 1)
            assert next_situation['state'] == 'active'
            journey.step(s, 'finish', 1)
            assert at_budget['state'] == 'failed' and at_budget['result_json'] is None
            assert at_budget['error_code'] == CONFLICT and not packet(s)['ready_for_total']
            assert s.platform.post(f'{s.url}/m6/{work}/revalidate').status_code == 409
            with s.connect() as c:
                problems.reconcile(c)
            support = '/users/admin/support/preparation'
            [problem] = payload(s.platform.get(support, params={'organization_id': s.organization}))['items']
            detail = payload(s.platform.get(f"{support}/{problem['reference']}"))
            [failure] = detail['diagnosis']['work']
            assert failure['work_id'] == str(work) and failure['error_code'] == CONFLICT
            assert detail['operator_actions'][0]['path'].endswith(f'/m6/{work}/retry')
            status = payload(s.owner.get(f'/users/assessment/m8/assessments/{s.identity}/status'))
            assert status['report_id'] is None and status['result_summary'] is None
            with s.connect() as c:
                assert total.register(c, s.identity) is None and not results.logical(c, s.identity)
            return

        accepted = at_budget['result_json']
        assert at_budget['state'] == 'completed' and accepted['result']['level'] == 'L3'
        [fragment] = accepted['result']['fragments']
        assert fragment['quote']
        read = packet(s)
        assert read['ready_for_total'] and read['expected_pairs'] == read['accepted_pairs'] == len(other_works) + 1
        with s.connect() as c:
            saved = total.register(c, s.identity)
            assert total.register(c, s.identity)['revision_id'] == saved['revision_id']
            assert results.latest(c, s.identity)['revision_id'] == saved['revision_id']
            assert accepted['as_id'] == first['situation_id']


@pytest.mark.parametrize(('tamper', 'code'), [
    ('version', 'M6_PAIR_INPUT_CHANGED'),
    ('input', 'M6_PAIR_SOURCE_CHANGED'),
    ('identity', 'M6_PAIR_NOT_FOUND'),
])
def test_changed_binding_stops_before_provider(or_db, monkeypatch, tamper, code):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.COMPLETENESS_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code='m6-conflict-binding') as s:
        s.assignment = issue(s, program, s.participant, 'm6-conflict-binding')
        prepare(s)
        submit_first(s)
        work = work_ids(s, 0)[0]
        with s.connect() as c:
            job = worker.claim(c, work, at=s.clock.now)
        load_pair = m6.pair

        def changed_pair(connection, requested):
            item = deepcopy(load_pair(connection, requested))
            if tamper == 'version':
                item['input_json']['mechanism'] = m6.m6_input.prompt_package('3.9.0')
                item['input_checksum'] = checksum(item['input_json'])
            else:
                item['source_checksum'] = '0' * 64
            return item

        if tamper == 'identity':
            job['payload']['pair_id'] = str(work)
        else:
            monkeypatch.setattr(m6, 'pair', changed_pair)
        provider = Mock(side_effect=AssertionError('Повреждённая привязка не обращается к LLM'))
        worker.process(s.connect, job, provider)
        assert not provider.called
        [attempt] = read_attempts(s, work)
        assert attempt['error_code'] == code and attempt['messages_json'] == []
        assert attempt['disposition'] == 'rejected'
