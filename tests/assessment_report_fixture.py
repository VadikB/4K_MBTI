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


def ensure_mixed_m8_fixture(connection):
    """Восстановить в тесте минимальный граф источников M8 из схемы 2.2.30."""
    connection.execute('''
        CREATE TABLE IF NOT EXISTS m5_cycles (
            id BIGSERIAL PRIMARY KEY, cycle_id UUID UNIQUE NOT NULL, owner_user_id BIGINT NOT NULL,
            organization_id BIGINT, assignment_id BIGINT, personalized_profile_id BIGINT NOT NULL,
            profile_ref_json JSONB NOT NULL, selected_role_ref_json JSONB NOT NULL,
            target_set_json JSONB NOT NULL, target_set_checksum TEXT NOT NULL, time_budget_seconds INTEGER NOT NULL,
            calendar_window_seconds INTEGER NOT NULL, parameter_sources_json JSONB NOT NULL,
            usage_scope TEXT NOT NULL, status TEXT NOT NULL, created_by BIGINT NOT NULL,
            started_at TIMESTAMPTZ, collection_closed_at TIMESTAMPTZ);
        CREATE TABLE IF NOT EXISTS m6_cycle_calculations (
            id UUID PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
            revision_no INTEGER NOT NULL, request_key TEXT NOT NULL, request_hash TEXT NOT NULL,
            composition_checksum TEXT NOT NULL, input_json JSONB NOT NULL, input_hash TEXT NOT NULL,
            result_json JSONB NOT NULL, result_hash TEXT NOT NULL, c56_json JSONB NOT NULL, c56_hash TEXT NOT NULL,
            created_by BIGINT NOT NULL);
        CREATE TABLE IF NOT EXISTS m7_c46_revisions (
            id UUID PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
            revision_no INTEGER NOT NULL, status TEXT NOT NULL, composition_checksum TEXT NOT NULL,
            payload_json JSONB NOT NULL, payload_checksum TEXT NOT NULL);
        ALTER TABLE m8_results ALTER COLUMN assessment_id DROP NOT NULL;
        ALTER TABLE m8_results ADD COLUMN IF NOT EXISTS cycle_db_id BIGINT UNIQUE REFERENCES m5_cycles(id);
        ALTER TABLE m8_results DROP CONSTRAINT IF EXISTS m8_results_one_source;
        ALTER TABLE m8_results ADD CONSTRAINT m8_results_one_source CHECK(num_nonnulls(cycle_db_id,assessment_id)=1);
        ALTER TABLE m8_result_revisions ADD COLUMN IF NOT EXISTS calculation_id UUID REFERENCES m6_cycle_calculations(id);
        ALTER TABLE m8_result_revisions ADD COLUMN IF NOT EXISTS c46_revision_id UUID REFERENCES m7_c46_revisions(id);
        CREATE TABLE IF NOT EXISTS m8_result_keys (
            cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id), request_key TEXT NOT NULL, request_hash TEXT NOT NULL,
            result_revision_id UUID NOT NULL REFERENCES m8_result_revisions(id), PRIMARY KEY(cycle_db_id,request_key));
        CREATE TABLE IF NOT EXISTS m8_published_reports (
            cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id), report_id UUID UNIQUE NOT NULL REFERENCES m8_reports(id));
        CREATE TABLE IF NOT EXISTS m8_report_correction_candidates (
            id UUID PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
            expected_report_id UUID NOT NULL REFERENCES m8_reports(id),
            result_revision_id UUID NOT NULL REFERENCES m8_result_revisions(id),
            kind TEXT NOT NULL, incident_ref TEXT NOT NULL, participant_reason TEXT NOT NULL,
            c67_json JSONB NOT NULL, c67_checksum TEXT NOT NULL, created_by BIGINT NOT NULL);
        CREATE TABLE IF NOT EXISTS m8_report_corrections (
            id UUID PRIMARY KEY, candidate_id UUID NOT NULL UNIQUE REFERENCES m8_report_correction_candidates(id),
            cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
            previous_report_id UUID NOT NULL REFERENCES m8_reports(id), report_id UUID UNIQUE NOT NULL REFERENCES m8_reports(id),
            request_key TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, created_by BIGINT NOT NULL);
        CREATE OR REPLACE FUNCTION prevent_m8_correction_history_change() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'M8 correction history is immutable'; END; $$ LANGUAGE plpgsql
    ''')


def insert_legacy_crosslinks(connection, scenario, saved, report):
    """Seed one synthetic M8 Cycle and four L01 cross-references in an isolated test."""
    from uuid import uuid4

    from psycopg.types.json import Jsonb

    from Api import m8_report_access
    from Api.m5_case_runtime import checksum

    ensure_mixed_m8_fixture(connection)
    cycle_id, result_id, revision_id, report_id = (uuid4() for _ in range(4))
    profile_id = connection.execute("SELECT profile_id FROM assessments WHERE assessment_id=%s", (
        scenario.identity,
    )).fetchone()["profile_id"]
    cycle = connection.execute("""INSERT INTO m5_cycles
        (cycle_id, owner_user_id, organization_id, assignment_id, personalized_profile_id,
         profile_ref_json, selected_role_ref_json, target_set_json, target_set_checksum, time_budget_seconds,
         calendar_window_seconds, parameter_sources_json, usage_scope, status, created_by, started_at,
         collection_closed_at)
        VALUES (%s,%s,%s,%s,%s,'{}','{}','[]','synthetic',7200,259200,'{}','assessment','calculated',%s,NOW(),NOW())
        RETURNING id""", (cycle_id, scenario.participant, scenario.organization, scenario.assignment,
                           profile_id, scenario.operator)).fetchone()["id"]
    calculation_id, c46_revision_id = uuid4(), uuid4()
    empty_checksum = checksum({})
    connection.execute("""INSERT INTO m6_cycle_calculations
        (id, cycle_db_id, revision_no, request_key, request_hash, composition_checksum, input_json, input_hash,
         result_json, result_hash, c56_json, c56_hash, created_by)
        VALUES (%s,%s,1,'legacy-calculation',%s,%s,'{}',%s,'{}',%s,'{}',%s,%s)""",
        (calculation_id, cycle, empty_checksum, empty_checksum, empty_checksum, empty_checksum, empty_checksum,
         scenario.operator))
    connection.execute("""INSERT INTO m7_c46_revisions
        (id, cycle_db_id, revision_no, status, composition_checksum, payload_json, payload_checksum)
        VALUES (%s,%s,1,'reconciled',%s,'{}',%s)""", (c46_revision_id, cycle, empty_checksum, empty_checksum))
    connection.execute("INSERT INTO m8_results(id,cycle_db_id) VALUES (%s,%s)", (result_id, cycle))
    connection.execute("""INSERT INTO m8_result_revisions
        (id, results_id, revision_no, calculation_id, c46_revision_id, composition_checksum,
         payload_json, payload_checksum, reason, created_by)
        VALUES (%s,%s,1,%s,%s,%s,'{}',%s,'synthetic',%s)""",
        (revision_id, result_id, calculation_id, c46_revision_id, empty_checksum, empty_checksum, scenario.operator))
    c67 = {"cycle_id": str(cycle_id), "report_id": str(report_id), "report_revision_no": 1,
           "results_id": str(result_id), "results_revision_id": str(revision_id), "results_revision_no": 1,
           "audience": "assessee", "template_version": "m8-basic-report/1.5.0"}
    connection.execute("""INSERT INTO m8_reports
        (id, result_revision_id, revision_no, audience, template_version, c67_json, c67_checksum,
         status, request_key, request_hash, created_by)
        VALUES (%s,%s,1,'assessee',%s,%s,%s,'ready','legacy-report',%s,%s)""",
        (report_id, revision_id, c67["template_version"], Jsonb(c67), checksum(c67), empty_checksum, scenario.operator))

    connection.execute("""INSERT INTO m8_result_keys(cycle_db_id,request_key,request_hash,result_revision_id)
        VALUES (%s,'cross-result',%s,%s)""", (cycle, empty_checksum, saved["revision_id"]))
    connection.execute("INSERT INTO m8_published_reports(cycle_db_id,report_id) VALUES (%s,%s)", (cycle, report["id"]))
    candidate_id = uuid4()
    connection.execute("""INSERT INTO m8_report_correction_candidates
        (id, cycle_db_id, expected_report_id, result_revision_id, kind, incident_ref, participant_reason,
         c67_json, c67_checksum, created_by)
        VALUES (%s,%s,%s,%s,'explanation','synthetic','Синтетическая причина','{}',%s,%s)""",
        (candidate_id, cycle, report["id"], revision_id, empty_checksum, scenario.operator))
    connection.execute("""INSERT INTO m8_report_corrections
        (id,candidate_id,cycle_db_id,previous_report_id,report_id,request_key,request_hash,created_by)
        VALUES (%s,%s,%s,%s,%s,'cross-correction',%s,%s)""",
        (uuid4(), candidate_id, cycle, report_id, report["id"], empty_checksum, scenario.operator))
    for identity in (report_id, report["id"]):
        m8_report_access.record_access(connection, report_id=identity, user_id=scenario.participant, channel="api")
    return report_id
