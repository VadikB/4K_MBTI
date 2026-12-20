"""One saved result through PostgreSQL, the owner API and PDF."""
import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import aggregation, m6, results, storage, total, worker
from Api.m5_case_runtime import checksum
from scripts.release_specialist_test import install_working_on_stand
from tests.assessment_assignment_fixtures import payload
from tests.assessment_report_fixture import publish_registered_result
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_p4k_s24_02_db import open_case
from tests.integration.test_p4k_s24_03_db import first_job, packet
from tests.integration.test_p4k_s24_03a_db import ambiguity
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import issue, or_db, organization, prepare  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('empty', [False, True], ids=['early-full-coverage', 'empty-no-m6'])
def test_frozen_plan_coverage_and_report_availability(or_db, monkeypatch, empty):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.COMPLETENESS_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code='program-coverage') as s:
        s.assignment = issue(s, program, s.participant, 'program-coverage')
        prepare(s)
        failed_work = None
        for position in range(8 if empty else 7):
            current = open_case(s, position)['current_situation']
            if empty:
                journey.step(s, 'submit', position, confirmation='empty', text='')
                continue
            journey.submit(s, current)
            with s.connect() as c:
                m6.fanout_pending(c)
            if position == 0:
                for _ in range(2):
                    job = first_job(s)
                    worker.process(s.connect, job, lambda messages, requested: ambiguity(
                        messages, requested, status='unknown'))
                failed_work = job['id']
            journey.drive(s, ['m6_indicator'], evaluate)
        if not empty:
            journey.step(s, 'finish', 7)
            assert packet(s)['accepted_pairs'] == 34 and not packet(s)['ready_for_total']
            with s.connect() as c:
                assert total.register(c, s.identity) is None
            payload(s.platform.post(f'{s.url}/m6/{failed_work}/retry'))
            assert len(journey.drive(s, ['m6_indicator'], evaluate)) == 1

        counts = packet(s)
        expected = 0 if empty else 35
        assert counts['ready_for_total'] and counts['accepted_pairs'] == counts['expected_pairs'] == expected
        with s.connect() as c:
            assessment = storage.assessment(c, s.identity)
            rule = assessment['plan_json']['calculation_rule']
            saved = total.register(c, s.identity)
            assert saved['results']['calculation_rule']['ref'] == rule
            assert rule['version'] == aggregation.PROGRAM_VERSION
            assert total.register(c, s.identity)['revision_id'] == saved['revision_id']
            if empty:
                assert not c.execute("""SELECT 1 FROM assessment_work WHERE assessment_id=%s
                    AND kind IN ('m6','m6_indicator')""", (s.identity,)).fetchone()
        published = publish_registered_result(s.connect, saved, at=s.clock.now)
        assert published['results_revision_id'] == saved['revision_id']
        status = payload(s.owner.get(f'/users/assessment/m8/assessments/{s.identity}/status'))
        assert status['report_id'] == published['id']
        assert status['result_summary']['kind'] == ('insufficient' if empty else 'full')
        assert status['partial_result']['plan_completed'] is empty
        assert status['partial_result']['progress']['completed'] == (8 if empty else 7)

        report_url = f"/users/assessment/m8/reports/{published['id']}"
        report = payload(s.owner.get(report_url))
        assert report['results_revision_id'] == saved['revision_id']
        assert set(report['c67']['coverage']) == {'cycle_plan'}
        assert 'full_m2' in saved['results']['coverage']
        coverage = report['c67']['coverage']['cycle_plan']
        for field, numeric in [('indicator_assessments', 29), ('complete_components', 22), ('complete_skills', 14)]:
            assert coverage[field]['denominator'] == numeric
            assert coverage[field]['numerator'] == (0 if empty else numeric)
        assert all(('score' not in skill or skill['score'] is None) if empty else skill['score']['value'] == 2
                   for skill in report['c67']['skills'])
        assert s.admin.get(report_url).status_code == 403
        pdf = s.owner.get(report_url + '/pdf')
        assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-')
        assert s.admin.get(report_url + '/pdf').status_code == 403
        with s.connect() as c:
            assert checksum(results.latest(c, s.identity)['results']) == checksum(saved['results'])
