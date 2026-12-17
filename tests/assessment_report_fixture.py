"""Controlled descriptive report transport; execution contract, not methodology acceptance."""
import json


class ControlledReportGateway:
    enabled=True

    def chat(self,messages,**kwargs):
        body=json.loads(messages[1]['content'])
        if 'candidate' in body:
            return json.dumps({kind+'_decisions':[{'index':n,'decision':'supported','reason_code':'CONTROLLED'}
                for n,_ in enumerate(body['candidate'][plural])] for kind,plural in [('claim','claims'),('summary','summary')]})
        basis=next(x for x in body['bases'] if x['fragments'])
        if 'limitation_catalog' in body:
            return json.dumps({'summary_claim_indexes': [], 'claims': [
                {'kind': 'quote', 'skill_ids': [basis['skill_id']], 'basis_refs': [basis['ref']],
                 'source_ref': basis['fragments'][0]['ref'], 'limitation_refs': [], 'context_refs': []}]},
                ensure_ascii=False)
        return json.dumps({'summary':[], 'claims':[{'kind':'quote','skill_ids':[basis['skill_id']],
            'basis_refs':[basis['ref']],'text':basis['fragments'][0]['quote'],'limitations':[],'context_refs':[]}]},ensure_ascii=False)



def publish_controlled_result(connect, identity, *, at):
    """Run actual M6, calculation and Report workers with controlled transports."""
    saved = register_controlled_result(connect, identity, at=at)
    return saved, publish_registered_result(connect, saved, at=at)


def register_controlled_result(connect, identity, *, at):
    from Api.assessment import m6, total, worker
    from tests.integration.test_assessment_assignment_db import _controlled_m6

    with connect() as connection:
        m6.fanout_pending(connection)
    while True:
        with connect() as connection:
            candidate = connection.execute("""SELECT id FROM assessment_work
                WHERE assessment_id=%s AND kind='m6_indicator' AND state='queued'
                ORDER BY created_at,id LIMIT 1""", (identity,)).fetchone()
            if candidate is None:
                break
            job = worker.claim(connection, candidate["id"], at=at)
            assert job is not None
        worker.process(connect, job, _controlled_m6, at=at)
    with connect() as connection:
        packet = m6.collection(connection, identity)
        assert packet["ready_for_total"] and packet["accepted_pairs"] == packet["expected_pairs"]
        return total.register(connection, identity)


def process_registered_report(connect, saved, *, at, gateway):
    from Api.assessment import report, worker

    with connect() as connection:
        candidate = connection.execute("""SELECT id FROM assessment_work
            WHERE assessment_id=%s AND kind='report' AND state='queued'""", (saved['assessment_id'],)).fetchone()
        assert candidate
        job = worker.claim(connection, candidate["id"], at=at)
        assert job is not None
    report.process(connect, job, gateway=gateway)


def publish_registered_result(connect, saved, *, at):
    from Api.assessment import results

    process_registered_report(connect, saved, at=at, gateway=ControlledReportGateway())
    with connect() as connection:
        published = results.latest_report(connection, saved['assessment_id'])
        assert published["results_revision_id"] == saved["revision_id"]
        return published
