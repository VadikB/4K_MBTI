"""Проверки общего реестра на опубликованных локальных Specialist/Student."""
from datetime import datetime, timezone

from fastapi import HTTPException
import pytest

from Api import m8_results, routes, support_preparation
from Api.assessment import incidents, m6, problems, report, results, total, worker
from Api.assessment import storage as db
from tests.assessment_report_fixture import ControlledReportGateway


def active(c, identity, stage):
    problems.reconcile(c)
    scope=incidents.assessment_scope(c,identity)
    found=[item for item in support_preparation.list_failures(c,organization_id=scope['organization_id'])['items']
           if item['assessment_id']==str(identity) and item['stage_label']==stage]
    problem,=found
    return problem


def verify_incident_position(c, identity, expected_number, expected_total, at):
    row = db.assessment(c, identity)
    situation = db.current(c, row)
    operation = f"synthetic-position-{expected_number}"
    incidents.transition(c, row, 'transition', operation, 'failed', situation=situation, at=at)
    item = active(c, identity, 'Переход')
    assert (item['position'], item['position_number'], item['route_length']) == (
        expected_number - 1, expected_number, expected_total,
    )
    detail = support_preparation.read(c, item['reference'])
    assert (detail['position_number'], detail['current_position_number']) == (expected_number, expected_number)
    incidents.transition(c, row, 'transition', operation, 'resolved', situation=situation, at=at)
    problems.reconcile(c)


def verify_terminal_m6(connect, identity, pairs, *, provider=None):
    with connect() as c:
        work=c.execute("""SELECT work_id FROM assessment_m6_pairs WHERE assessment_id=%s
            ORDER BY created_at,ordinal LIMIT 1""",(identity,)).fetchone()['work_id']

    from tests.integration.test_assessment_m6_db import evaluate
    responder = provider or evaluate

    def inject(request, job):
        return {'content':'{}'} if job['id']==work else responder(request,job)

    pairs(connect,inject)
    with connect() as c:
        packet=m6.collection(c,identity)
        original=c.execute("SELECT id,result_checksum FROM assessment_m6_results ORDER BY id").fetchall()
        before=[item['source_checksum'] for item in packet['closed_as']]
        assert packet['accepted_pairs']==packet['expected_pairs']-1
        issue=active(c,identity,'М6')
        assert issue['outcome']=='failed'
        m6.retry(c,identity,work)
        assert active(c,identity,'М6')['outcome']=='recovering'
    assert pairs(connect,responder)==1
    with connect() as c:
        problems.reconcile(c)
        assert support_preparation.read(c,issue['reference'])['outcome']=='resolved'
        packet=m6.collection(c,identity)
        assert packet['ready_for_total'] and before==[item['source_checksum'] for item in packet['closed_as']]
        assert all(c.execute("SELECT result_checksum FROM assessment_m6_results WHERE id=%s",(item['id'],)).fetchone()==
                   {'result_checksum':item['result_checksum']} for item in original)


def verify_result_chain(connect, identity, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError('synthetic private detail')

    with monkeypatch.context() as environment:
        environment.setattr(total,'register',fail)
        with connect() as c:
            total.pending(c)
            issue=active(c,identity,'Расчёт')
            assert issue['outcome']=='failed'
            assert 'synthetic private detail' not in str(support_preparation.read(c,issue['reference']))
            total.retry(c,identity)
            assert active(c,identity,'Расчёт')['outcome']=='recovering'
    with connect() as c:
        total.pending(c)
        problems.reconcile(c)
        assert support_preparation.read(c,issue['reference'])['outcome']=='resolved'
        saved=results.latest(c,identity)
        key=c.execute("SELECT id FROM assessment_work WHERE assessment_id=%s AND kind='report'",(identity,)).fetchone()['id']
    at=datetime.now(timezone.utc)
    with monkeypatch.context() as environment:
        environment.setattr(m8_results,'create_report_detached',fail)
        for _ in range(3):
            with connect() as c:
                job=worker.claim(c,key,at=at)
            report.process(connect,job)
    with connect() as c:
        issue=active(c,identity,'Отчёт')
        assert issue['outcome']=='failed'
        assert results.latest(c,identity)==saved
        report.retry(c,identity)
        assert active(c,identity,'Отчёт')['outcome']=='recovering'
        job=worker.claim(c,key,at=at)
    report.process(connect,job,gateway=ControlledReportGateway())
    with connect() as c:
        problems.reconcile(c)
        assert support_preparation.read(c,issue['reference'])['outcome']=='resolved'
        published=results.latest_report(c,identity)
        assert published['results_revision_id']==saved['revision_id']
    def unavailable_pdf(_report, *, audience):
        raise routes.TypstRenderError('synthetic PDF failure')

    monkeypatch.setattr(routes, 'get_connection', connect)
    with monkeypatch.context() as environment:
        environment.setattr(m8_results, 'render_pdf', unavailable_pdf)
        with pytest.raises(HTTPException) as unavailable:
            routes._render_saved_report_pdf(published)
        assert unavailable.value.status_code == 503
    with connect() as c:
        degradation=active(c,identity,'PDF')
        assert results.latest_report(c,identity)['id']==published['id']
        assert results.latest(c,identity)==saved
    assert routes._render_saved_report_pdf(published).startswith(b'%PDF')
    with connect() as c:
        problems.reconcile(c)
        assert support_preparation.read(c,degradation['reference'])['outcome']=='resolved'
        assert incidents.list_active(c,assessment_id=identity)==[]
