"""Письменный маршрут с исправленным допуском SPEC.06 и SPEC.07."""
import json

import pytest

from Api.assessment import incidents, m6, m6_input, problems, results, storage, total
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_assessment_program_installation_db import sources  # noqa: F401
from tests.integration.test_assessment_recovery_db import SUPPORT
from tests.integration.test_one_reply_review_json_db import written_assignment  # noqa: F401
from tests.one_reply_m6 import evaluate
from tests.one_reply_support import provider_response


pytestmark = pytest.mark.integration
AFFECTED = (5, 6)
ERROR = 'M6_RECORDING_INCOMPLETE'
_database_now = storage.now


def _admission_provider(messages, job):
    request = json.loads(messages[0]['content'])
    response = provider_response(messages)
    if 'parameters' in request and not job['payload'].get('repair'):
        keys = set(response)
        slot = ('роль_c3' if {'форма', 'куда', 'роль_c3'} <= keys else
                'владелец' if {'предмет', 'поле', 'владелец'} <= keys else None)
        if slot:
            response[slot] = 'Синтетическое значение, отмеченное рецензентом'
    if 'questions' in request:
        node = next((ref for ref, source in request['sources'].items()
                     if ref.startswith('V-') and source['value'] ==
                     'Синтетическое значение, отмеченное рецензентом'), None)
        if node:
            answer, = [item for item in response['answers'] if item['id'] == 'relationships']
            answer.update(result='conflict', refs=[node, 'P-start'],
                          reason='Синтетическая проверка выявила ошибку в роли.')
    return {'content': json.dumps(response, ensure_ascii=False)}


def _frozen(c, identity):
    row = storage.assessment(c, identity)
    situations = c.execute("""SELECT situation_id,position,final_json,final_checksum
        FROM assessment_situations WHERE assessment_id=%s ORDER BY position""", (identity,)).fetchall()
    for item in situations:
        assert checksum(item['final_json']) == item['final_checksum']
        assert storage.history(c, item['situation_id']) == item['final_json']['history']
    return row['plan_checksum'], row['collection_checksum'], situations


def _accepted(c, identity):
    return {item['id']: item for item in c.execute("""SELECT w.id,w.attempt,p.input_checksum,
        r.id AS result_id,r.result_checksum
        FROM assessment_work w JOIN assessment_m6_pairs p ON p.work_id=w.id
        JOIN assessment_m6_results r ON r.pair_id=p.id WHERE w.assessment_id=%s""", (identity,))}


def _cards(s, *, history=False):
    items = payload(s.platform.get(SUPPORT, params={'history': str(history).lower(), 'organization_id': s.organization}))['items']
    return {item['stage_label']: item for item in items if item.get('assessment_id') == s.identity}


@pytest.mark.parametrize('mode', ['calculate', 'recover-current', 'recover-legacy'])
def test_repaired_written_admission_reaches_calculation(written_assignment, monkeypatch, mode):
    recover = mode != 'calculate'
    with written_assignment(new_w02=True) as s, monkeypatch.context() as legacy:
        if recover:
            recording = m6_input._written_recording

            def before_fix(final, history):
                if any(event['kind'] == 'problem' for event in history):
                    raise ValueError(ERROR)
                return recording(final, history)

            legacy.setattr(m6_input, '_written_recording', before_fix)

        for position in range(8):
            attempts = journey.drive(s, ['prepare', 'review'], _admission_provider)
            expected_kinds = ['prepare', 'review', 'review', 'prepare', 'review'] if position in AFFECTED else [
                'prepare', 'review']
            assert [attempt['kind'] for attempt in attempts] == expected_kinds
            current = journey.step(s, 'next' if position else 'start', position)['current_situation']
            if position in AFFECTED:
                assert current['case_id'] == f'CASE.SPEC.{position + 1:02d}'
                assert current['case_version'] == 'v0.9'
            journey.submit(s, current)
            with s.connect() as c:
                m6.fanout_pending(c)
            journey.drive(s, ['m6_indicator'], evaluate)

        with s.connect() as c:
            frozen = _frozen(c, s.identity)
            for position in AFFECTED:
                history = frozen[2][position]['final_json']['history']
                assert [event['payload']['phase'] for event in history[:2]] == ['admission', 'admission']
                assert [event['payload']['revision'] for event in history[:2]] == [1, 2]
                assert [event['kind'] for event in history[:3]] == ['problem', 'problem', 'opened']
            roots = c.execute("""SELECT w.id,w.state,w.error_code,s.position,s.situation_id
                FROM assessment_work w JOIN assessment_situations s ON s.situation_id=w.situation_id
                WHERE w.assessment_id=%s AND w.kind='m6' ORDER BY s.position""", (s.identity,)).fetchall()
            initial = _accepted(c, s.identity)
            with monkeypatch.context() as incident_writer:
                # The failure table and the incident timestamp must share the same clock.
                incident_writer.setattr(storage, 'now', _database_now)
                if mode == 'recover-legacy':
                    incident_writer.delitem(incidents._REASONS, ERROR)
                total.pending(c)
            failure = c.execute('SELECT error_code,errors_json FROM assessment_result_failures WHERE assessment_id=%s',
                                (s.identity,)).fetchone()
            problems.reconcile(c)

        if recover:
            failures = [root for root in roots if root['state'] == 'failed']
            assert [(root['position'], root['error_code']) for root in failures] == [(5, ERROR), (6, ERROR)]
            assert failure['error_code'] == ERROR and [item['error_code'] for item in failure['errors_json']] == [ERROR]
            cards = _cards(s)
            m6_card = payload(s.platform.get(f"{SUPPORT}/{cards['М6']['reference']}"))
            assert [(item['work_id'], item['error_code']) for item in m6_card['diagnosis']['work']] == [
                (str(root['id']), ERROR) for root in failures]
            calculation = payload(s.platform.get(f"{SUPPORT}/{cards['Расчёт']['reference']}"))
            assert calculation['diagnosis']['error_code'] == ERROR
            if mode == 'recover-legacy':
                with s.connect() as c, c.transaction(force_rollback=True):
                    c.execute("""UPDATE assessment_result_failures SET errors_json=errors_json||errors_json
                        WHERE assessment_id=%s""", (s.identity,))
                    projected = problems.project(problems.read(c, calculation['reference']), connection=c, detail=True)
                    assert projected['diagnosis']['error_code'] is None
            legacy.undo()
            for root in failures:
                root_url = f"{s.url}/m6/{root['id']}/retry"
                payload(s.platform.post(root_url))
                assert s.platform.post(root_url).status_code == 409
            with s.connect() as c:
                m6.fanout_pending(c)
            assert len(initial) == 32
            assert len(journey.drive(s, ['m6_indicator'], evaluate)) == 8
            with s.connect() as c:
                assert not results.logical(c, s.identity)
            payload(s.platform.post(s.url + '/total/retry'))
        else:
            assert failure is None, (failure, [(r['position'], r['state'], r['error_code']) for r in roots])
            assert all(root['state'] == 'completed' for root in roots)

        with s.connect() as c:
            total.pending(c)
            problems.reconcile(c)
            saved = results.latest(c, s.identity)
            assert saved['results']['calculation_rule']['ref'] == saved['results']['plan']['calculation_rule']
            assert saved['results']['partial_result']['progress']['answers_submitted'] == 8
            accepted = _accepted(c, s.identity)
            assert len(accepted) == 40
            assert all(accepted[work_id] == row for work_id, row in initial.items())
            assert _frozen(c, s.identity) == frozen
            final_failure = c.execute('SELECT error_code,errors_json FROM assessment_result_failures WHERE assessment_id=%s',
                                      (s.identity,)).fetchone()
            assert final_failure == failure
        assert payload(s.platform.get(s.url + '/m6'))['ready_for_total']
        if recover:
            updated = _cards(s, history=True)
            assert updated['М6']['reference'] == cards['М6']['reference']
            assert updated['Расчёт']['reference'] == cards['Расчёт']['reference']
            calculation = payload(s.platform.get(f"{SUPPORT}/{updated['Расчёт']['reference']}"))
            assert calculation['diagnosis']['error_code'] == ERROR
            assert [item['outcome'] for item in calculation['history']] == ['failed', 'recovering', 'resolved']
