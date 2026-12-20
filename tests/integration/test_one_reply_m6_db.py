"""OR-06/07. Только PostgreSQL 16 v2 одноразового стенда и управляемые ответы."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from Api.assessment import incidents, m6, results, storage, total, worker
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_assessment_m6_db import pairs
from tests.integration.test_assessment_runtime_db import drain
from tests.one_reply_m6 import evaluate, evaluate_mixed, publish_registered_result
from tests.one_reply_stand import controlled_as, historical_one_reply_ready, or_db  # noqa: F401

pytestmark = pytest.mark.integration


def _command(scenario, kind, position, **fields):
    return payload(scenario.owner.post(scenario.url + '/runtime/commands', json={
        'request_id': f'm6-{kind}-{position}', 'kind': kind, 'expected_position': position, **fields}))


def _finish(scenario, count, *, interrupt=False):
    for position in range(count):
        drain(scenario.connect, provider=controlled_as, at=scenario.clock.now)
        state = _command(scenario, 'next' if position else 'start', position)
        current = state['current_situation']
        _command(scenario, 'submit', position, situation_id=current['situation_id'],
                 expected_revision=current['revision'],
                 text='Предлагаю проверить две заявки. Какой срок подтверждён?')
    if count < 8:
        # Новый Dispatcher подхватывает долговечную очередь без запуска потока провайдера.
        dispatcher = worker.Dispatcher()
        try:
            dispatcher.sync(maintenance=False)
        finally:
            dispatcher.stop()
        with scenario.connect() as c:
            row = storage.assessment(c, scenario.identity)
            job = c.execute("SELECT * FROM assessment_work WHERE kind='m6' ORDER BY created_at LIMIT 1").fetchone()
            assert job['state'] == 'queued'
            m6.fanout(c, row, job)
            m6.fanout_pending(c, limit=1)
            assert not c.execute('SELECT 1 FROM assessment_m6_pairs').fetchone()
            assert total.register(c, scenario.identity) is None
            assert not results.has_saved_completion(c, scenario.identity)
            assert not results.status(c, scenario.identity)['report_id']
            incidents.watchdog(c)
            assert not c.execute("""SELECT 1 FROM preparation_observations o JOIN assessment_work w
                ON o.scope_json->'finding'->'evidence'->>'operation'=w.id::text
                WHERE w.kind='m6' AND w.assessment_id=%s AND o.stage='queue'
                AND o.scope_json->>'outcome'='failed'""", (scenario.identity,)).fetchone()
        if interrupt:
            drain(scenario.connect, provider=controlled_as, at=scenario.clock.now)
            _command(scenario, 'next', count)
        _command(scenario, 'finish', count)
    with scenario.connect() as c:
        packet = m6.collection(c, scenario.identity)
        assert packet['collection_closed'] and not packet['ready_for_total']
        assert not packet['accepted_pairs']


def _concurrent_fanout(scenario):
    def run(_):
        with scenario.connect() as c:
            m6.fanout_pending(c)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, range(2)))
    with scenario.connect() as c:
        row = storage.assessment(c, scenario.identity)
        planned = {(item['situation_id'], target['indicator_id'])
                   for item in row['collection_json']['presented']
                   for target in row['plan_json']['route'][item['position']]['targets']}
        actual = c.execute("SELECT situation_id,indicator_id FROM assessment_m6_pairs").fetchall()
        assert len(actual) == len(planned)
        assert {(str(x['situation_id']), x['indicator_id']) for x in actual} == planned
        return planned


@pytest.mark.parametrize(('interrupt', 'expected'), [(False, 12), (True, 16)])
def test_closed_subset_is_exact(historical_one_reply_ready, interrupt, expected, monkeypatch):
    scenario = historical_one_reply_ready
    monkeypatch.setattr(incidents.observations, 'delay_seconds', lambda: 0)
    _finish(scenario, 2, interrupt=interrupt)
    assert len(_concurrent_fanout(scenario)) == expected

    def controlled(messages, job):
        raw = json.loads(messages[1]['content'].split('\n')[-1])
        recording = raw['as']['recording']
        if not recording['submission']:
            assert interrupt and recording['close_reason'] == 'participant_finished'
            assert not recording['has_text'] and not raw['participant_fragments']
            return evaluate(messages, job, decision='no_opportunity')
        return evaluate(messages, job)

    assert pairs(scenario.connect, controlled) == expected
    with scenario.connect() as c:
        saved = total.register(c, scenario.identity)
        result = saved['results']
        progress = result['partial_result']['progress']
        assert progress['completed'] == 2 and progress['interrupted'] == int(interrupt)
        assert progress['planned'] == 8 and progress['presented'] == 2 + int(interrupt)
        assert len(results.resolve_basis(c, saved)['projections']) == expected


def _replay(scenario, saved):
    with scenario.connect() as c:
        row = storage.assessment(c, scenario.identity)
        job = c.execute("SELECT * FROM assessment_work WHERE kind='m6' ORDER BY created_at LIMIT 1").fetchone()
        m6.fanout(c, row, job)
        item = c.execute("SELECT * FROM assessment_work WHERE kind='m6_indicator' LIMIT 1").fetchone()
        assert total.register(c, scenario.identity)['revision_id'] == saved['revision_id']
        attempts = c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']
    m6.process(scenario.connect, item, lambda *_: pytest.fail('Повторный вызов для принятой пары'))
    with scenario.connect() as c:
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n'] == attempts
        assert results.has_saved_completion(c, scenario.identity)
        assert not results.status(c, scenario.identity)['report_id']


def _evidence(scenario, kind, report, history, pdf):
    if not os.getenv('OR_EVIDENCE'):
        return
    directory = Path(os.environ['OR_EVIDENCE']) / kind
    directory.mkdir(exist_ok=True, parents=True)
    with scenario.connect() as c:
        sample = c.execute("""SELECT a.messages_json AS messages, r.result_json AS accepted
            FROM assessment_m6_pairs p JOIN assessment_m6_results r ON r.pair_id=p.id
            JOIN assessment_llm_attempts a ON a.work_id=p.work_id AND a.disposition='applied'
            JOIN assessment_situations s ON s.situation_id=p.situation_id
            WHERE s.position IN (2,5,7) AND p.ordinal=0 ORDER BY s.position""").fetchall()
    for key, value in [('report', report), ('history', history), ('m6', sample)]:
        (directory / (key + '.json')).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    (directory / 'report.pdf').write_bytes(pdf)


@pytest.mark.parametrize(('count', 'expected'), [(7, 35), (8, 40)])
def test_progress_coverage_recovery_and_publication(historical_one_reply_ready, count, expected):
    scenario = historical_one_reply_ready
    _finish(scenario, count)
    planned = _concurrent_fanout(scenario)
    assert len(planned) == expected and len({indicator for _, indicator in planned}) == 29
    assert sum(indicator == 'K3.I06' for _, indicator in planned) == 3
    if count == 8:
        calls = []

        def fail_once(request, job):
            calls.append(job['id'])
            if len(calls) == 1:
                raise RuntimeError('Управляемый отказ')
            return evaluate_mixed(request, job)

        assert pairs(scenario.connect, fail_once) == 40
        with scenario.connect() as c:
            packet = m6.collection(c, scenario.identity)
            assert packet['accepted_pairs'] == 39 and not packet['ready_for_total']
            assert total.register(c, scenario.identity) is None and not results.status(c, scenario.identity)['report_id']
            m6.retry(c, scenario.identity, calls[0])
        assert pairs(scenario.connect, evaluate_mixed) == 1
    else:
        assert pairs(scenario.connect, evaluate) == expected
    with scenario.connect() as c:
        packet = m6.collection(c, scenario.identity)
        assert packet['ready_for_total'] and packet['accepted_pairs'] == expected
        saved = total.register(c, scenario.identity)
        assert len(results.resolve_basis(c, saved)['projections']) == expected
        result = saved['results']
        progress = result['partial_result']['progress']
        assert progress['planned'] == 8 and progress['completed'] == count
        assert result['partial_result']['plan_completed'] is (count == 8)
        assert all(item['score'] is None for item in result['competencies'])
        coverage = result['coverage']['cycle_plan']
        context = result['coverage_context']['assessment_plan']
        assert context['planned_pairs'] == 40 and context['accepted_pairs'] == context['expected_pairs'] == expected
        assert coverage['scope'] == 'assessment_plan'
        assert result['coverage_context']['full_m2'] == {'components': 35, 'skills': 14}
        assert result['coverage_context']['cycle_plan']['denominator'] == 61
        assert coverage['indicator_assessments']['denominator'] == 29
        assert coverage['indicator_assessments']['numerator'] == (26 if count == 8 else 29)
        assert coverage['components_with_score']['denominator'] == 22
        assert coverage['components_with_score']['numerator'] == (19 if count == 8 else 22)
        assert context['skills_with_score'] == {'numerator': 11 if count == 8 else 14, 'denominator': 14}
        assert context['competencies_with_data'] == {'numerator': 3 if count == 8 else 4, 'denominator': 4}
        if count == 8:
            contribution, = [x for x in result['indicator_contributions'] if x['indicator_id'] == 'K3.I06']
            assert contribution['score'] == {'value': 1.5, 'numerator': 3, 'denominator': 2}
            assert len(result['non_numeric_observations']) == 4
            assert all('score' not in x for x in result['assessed_skill_profile'] if x['competency_id'] == 'K2')
    _replay(scenario, saved)
    published = publish_registered_result(scenario.connect, saved, at=scenario.clock.now)
    history = payload(scenario.owner.get('/users/assessment/m8/history'))
    assert history['assessments'][0]['report_id'] == published['id']
    path = '/users/assessment/m8/reports/' + published['id']
    report = payload(scenario.owner.get(path))
    reasons = {item['code']: item['message'] for item in report['c67']['partial_result']['limitation_reasons']}
    assert 'Реакция коллег' in reasons['written_scope']
    assert ('written_scope_missing' in reasons) is (count == 8)
    assert ('collection_incomplete' in reasons) is (count == 7)
    pdf = scenario.owner.get(path + '/pdf').content
    assert pdf.startswith(b'%PDF')
    _evidence(scenario, 'mixed' if count == 8 else 'early', report, history, pdf)
    if count == 7:
        _revision_selection(scenario, saved, published)


def _revision_selection(scenario, saved, published):
    """R1 остаётся доступной до первой допустимой публикации R2."""
    identity = scenario.identity
    revision = uuid4()
    second = deepcopy(saved['results'])
    second['result_ref']['id'] = str(revision)
    second['partial_result']['messages']['title'] = 'Контроль второй редакции'
    with scenario.connect() as c:
        c.execute("""INSERT INTO m8_result_revisions
            (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
            VALUES(%s,%s,2,%s,%s,%s,'synthetic R2',%s)""", (revision, saved['id'], second['composition_checksum'],
            Jsonb(second), checksum(second), scenario.participant))
        original = c.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (published['id'],)).fetchone()['c67_json']

    def selected(report_id, number):
        with scenario.connect() as c:
            status = results.status(c, identity)
            assert status['latest_results_revision_no'] == 2
            assert status['results_revision_no'] == number and status['report_id'] == report_id
            assert status['partial_result'] == (saved['results'] if number == 1 else second)['partial_result']
            assert results.owned_history(c, scenario.participant)[0]['report_id'] == report_id
        assert payload(scenario.owner.get(f'/users/assessment/m8/cycles/{identity}/reports/latest'))['id'] == report_id
        assert payload(scenario.admin.get(f'/users/admin/m8-access/assessments/{identity}/reports/latest'))['id'] == report_id

    selected(published['id'], 1)
    for n, defect in enumerate(['failed', 'cycle_id', 'assessment_id', 'results_revision_id', 'results_revision_no', None], 1):
        trial = deepcopy(original)
        report_id = str(uuid4())
        trial.update(report_id=report_id, report_revision_no=n, results_revision_id=str(revision),
                     results_revision_no=2, partial_result=second['partial_result'], assessment_id=identity)
        trial['provenance']['result_ref'] = second['result_ref']
        if defect == 'failed':
            trial['processing']['status'] = 'failed'
        elif defect:
            trial[defect] = 9 if defect.endswith('_no') else str(uuid4())
        with scenario.connect() as c:
            c.execute("""INSERT INTO m8_reports(id,result_revision_id,revision_no,audience,template_version,
                c67_json,c67_checksum,status,request_key,request_hash,created_by)
                VALUES(%s,%s,%s,'assessee',%s,%s,%s,'limited',%s,%s,%s)""", (report_id, revision, n,
                trial['template_version'], Jsonb(trial), checksum(trial), f'OR-R2-{n}', checksum(trial), scenario.participant))
        selected(published['id'] if defect else report_id, 1 if defect else 2)
        for client, base in ((scenario.owner, '/users/assessment/m8/reports/'),
                             (scenario.admin, '/users/admin/m8-access/reports/')):
            path = base + report_id
            if defect:
                assert client.get(path).status_code == client.get(path + '/pdf').status_code == 403
            else:
                assert payload(client.get(path))['id'] == report_id
                assert client.get(path + '/pdf').content.startswith(b'%PDF')
