"""One saved result through PostgreSQL, the owner API and PDF."""
from copy import deepcopy
from io import BytesIO
import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from pypdf import PdfReader

from Api import m5_one_reply_catalog as bank
from Api.assessment import aggregation, m6, results, storage, total, worker
from Api.m5_case_runtime import checksum
from scripts.release_specialist_test import install_working_on_stand
from tests.assessment_assignment_fixtures import payload
from tests.assessment_report_fixture import publish_registered_result
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_p4k_s24_02_db import open_case
from tests.integration.test_p4k_s24_03_db import first_job, packet
from tests.integration.test_p4k_s24_03a_db import QUOTE, ambiguity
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
        assert status['result_summary'].get('program_coverage') == (None if empty else 'full')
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


@pytest.mark.parametrize(('scenario', 'expected_pairs', 'with_level', 'summary_coverage'), [
    ('single-gap', 40, 28, 'partial'),
    ('empty-situation', 36, 26, 'partial'),
    ('empty-and-interrupted', 29, 26, 'partial'),
    ('all-text-without-levels', 40, 0, None),
    ('unpresented-without-levels', 35, 0, None),
    ('interrupted-without-levels', 35, 0, None),
])
def test_program_reasons_and_published_coverage(or_db, monkeypatch, scenario, expected_pairs, with_level, summary_coverage):
    no_levels = scenario.endswith('without-levels')
    route_size = 7 if scenario == 'unpresented-without-levels' else 8
    empty_position = {'empty-situation': 2, 'empty-and-interrupted': 4}.get(scenario)
    interrupt_last = scenario in {'empty-and-interrupted', 'interrupted-without-levels'}

    def evaluate_pair(messages, job):
        target = json.loads(messages[1]['content'].split("\n")[-1])['target']['indicator_id']
        if no_levels and target == 'K3.I07':
            return evaluate(messages, job, decision='no_opportunity')
        if no_levels or (scenario == 'single-gap' and target == 'K3.I01'):
            return ambiguity(messages, job)
        return evaluate(messages, job)

    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.COMPLETENESS_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code=scenario) as s:
        s.assignment = issue(s, program, s.participant, scenario)
        prepare(s)
        for position in range(route_size):
            current = open_case(s, position)['current_situation']
            if interrupt_last and position == 7:
                journey.step(s, 'finish', position)
            elif position == empty_position:
                journey.step(s, 'submit', position, confirmation='empty', text='')
            else:
                journey.submit(s, current)
        if route_size == 7:
            journey.step(s, 'finish', route_size)
        url = f'/users/assessment/m8/assessments/{s.identity}'
        waiting = payload(s.owner.get(url + '/status'))
        assert waiting['result_summary'] is None and waiting['report_id'] is None
        with s.connect() as c:
            m6.fanout_pending(c)
        assert len(journey.drive(s, ['m6_indicator'], evaluate_pair)) == expected_pairs
        with s.connect() as c:
            collected = m6.collection(c, s.identity)
            assert collected['ready_for_total']
            assert collected['accepted_pairs'] == collected['expected_pairs'] == expected_pairs
            saved = total.register(c, s.identity)

        calculated = payload(s.owner.get(url + '/status'))
        assert calculated['results_status'] == 'ready' and calculated['result_summary'] is None
        assert calculated['latest_results_revision_id'] == saved['revision_id']
        public = payload(s.owner.get(url + '/results'))
        assert public == payload(s.owner.get(url + '/results'))
        assert public['revision_id'] == saved['revision_id']
        assert s.admin.get(url + '/results').status_code == 403
        cuts = public['results']['coverage']['cycle_plan']
        assert cuts == saved['results']['coverage']['cycle_plan']
        assert (cuts['indicator_assessments']['numerator'], cuts['indicator_assessments']['denominator']) == (with_level, 29)
        missing = cuts['indicator_assessments']['missing_reasons']
        expected_missing = {
            'single-gap': {'K3.I01': 'insufficient_data'},
            'empty-situation': dict.fromkeys(('K2.I01', 'K2.I07', 'K2.I13'), 'no_answer_text'),
            'empty-and-interrupted': dict.fromkeys(('K3.I01', 'K3.I07', 'K4.I08'), 'no_answer_text'),
        }.get(scenario)
        if expected_missing is not None:
            assert missing == expected_missing
        else:
            assert set(missing) == {target['indicator_id'] for target in saved['results']['planned_target_set']}
            assert 'no_opportunity' in missing['K3.I07'].split(',')
            assert {item['outcome'] for item in saved['results']['observations']} == {'insufficient_data', 'no_opportunity'}
            if route_size == 7 or interrupt_last:
                last_reason = 'interrupted' if interrupt_last else 'not_presented'
                for target in saved['results']['actual_route'][-1]['target_ids']:
                    assert set(missing[target].split(',')) in (
                        {last_reason, 'insufficient_data'}, {last_reason, 'no_opportunity'})
        skills = saved['results']['assessed_skill_profile']
        component_targets = {component['component_id']: component['missing_indicator_ids']
                             for skill in skills for component in skill['components']}
        skill_targets = {skill['skill_id']: [target for component in skill['components']
                                            for target in component['missing_indicator_ids']]
                         for skill in skills}
        for key, targets in [('components_with_score', component_targets), ('complete_components', component_targets),
                             ('skills_with_score', skill_targets), ('complete_skills', skill_targets)]:
            assert cuts[key]['missing_reasons'] == {
                item: ','.join(sorted({code for target in targets[item] for code in missing[target].split(',')}))
                for item in cuts[key]['missing_ids']
            }

        published = publish_registered_result(s.connect, saved, at=s.clock.now)
        ready = payload(s.owner.get(url + '/status'))
        assert ready['state'] == 'report_ready' and ready['report_id'] == published['id']
        assert ready['written_submission_progress']['answers_submitted'] == (
            route_size - (empty_position is not None) - interrupt_last)
        assert ready['partial_result']['progress']['interrupted'] == int(interrupt_last)
        assert ready['result_summary'].get('program_coverage') == summary_coverage
        assert not ready['result_summary']['technical_failure']
        report_url = f"/users/assessment/m8/reports/{published['id']}"
        report = payload(s.owner.get(report_url))
        assert report['results_revision_id'] == ready['results_revision_id'] == saved['revision_id']
        if no_levels:
            assert ready['result_summary']['kind'] == 'insufficient'
            assert ready['result_summary']['label'] == 'Недостаточно оснований для результата'
            assert ready['report_has_no_skill_results']
            assert all(skill['score'] is None for skill in report['c67']['skills'])
        if scenario != 'single-gap':
            return
        assert (cuts['components_with_score']['numerator'], cuts['complete_components']['numerator']) == (22, 21)
        assert (cuts['skills_with_score']['numerator'], cuts['complete_skills']['numerator']) == (14, 13)
        assert cuts['complete_components']['missing_reasons'] == {'K3.C01': 'insufficient_data'}
        assert cuts['complete_skills']['missing_reasons'] == {'K3.1': 'insufficient_data'}
        result = saved['results']
        ambiguous, = (item for item in result['observations'] if item['level'] is None)
        assert ambiguous['indicator_id'] == 'K3.I01' and ambiguous['opportunity'] == 'present'
        assert ambiguous['m6_result']['result']['fragments'][0]['quote'] == QUOTE
        assert ambiguous['m6_result']['result']['opportunity']['history_ids']
        assert {item['level'] for item in result['observations'] if item is not ambiguous} == {'L2'}
        assert all(component['score']['value'] == skill['score']['value'] == 2
                   for skill in result['assessed_skill_profile'] for component in skill['components'])
        assert all(item['score']['value'] == 2 for item in result['indicator_contributions'])
        pdf = s.owner.get(report_url + '/pdf')
        assert pdf.status_code == 200 and s.admin.get(report_url + '/pdf').status_code == 403
        pdf_text = ' '.join(' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages).split())
        assert 'Индикаторы, учтённые в расчёте баллов: 28/29' in pdf_text
        assert 'Ответы, которые можно учесть в результате' not in pdf_text

        # Синтетическая ревизия B с другим сохранённым охватом без опубликованного C-67.
        second_id = str(uuid4())
        second = deepcopy(saved['results'])
        second['result_ref']['id'] = second_id
        second_indicator_cut = second['coverage']['cycle_plan']['indicator_assessments']
        second_indicator_cut.update(numerator=29, ratio=1.0, missing_ids=[], missing_reasons={})
        second_indicator_cut['included_ids'].append('K3.I01')
        second['partial_result']['observation_limited'] = False
        for skill in second['assessed_skill_profile']:
            skill['outcome'] = 'full_score'
        with s.connect() as c:
            c.execute('''INSERT INTO m8_result_revisions
                (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
                VALUES (%s,%s,2,%s,%s,%s,'synthetic unpublished revision',%s)''',
                (second_id, saved['id'], second['composition_checksum'], Jsonb(second),
                 checksum(second), s.participant))
        still_published = payload(s.owner.get(url + '/status'))
        assert still_published['latest_results_revision_id'] == second_id
        assert still_published['latest_results_revision_no'] == 2
        assert still_published['results_revision_id'] == saved['revision_id']
        assert still_published['report_id'] == published['id']
        assert still_published['result_summary'] == ready['result_summary']
        [history] = payload(s.owner.get('/users/assessment/m8/history'))['assessments']
        assert history['result_summary'] == ready['result_summary']
        assert history['results_revision_id'] == saved['revision_id']
        assert payload(s.owner.get(report_url))['results_revision_id'] == saved['revision_id']
        with s.connect() as c:
            assert results.read(c, saved['revision_id'])['results'] == saved['results']
