"""Исторический контракт чтения M6/C-54 на отдельной синтетической схеме v1."""
from contextlib import contextmanager
import json
from pathlib import Path
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
import pytest
from tests.legacy_execution import legacy_m6 as history
from Api.assessment_configuration import definition_checksum
from Api.database import ensure_m5_runtime_schema
from tests.historical_assessment_fixture import insert_saved_recording
from tests.unit.test_legacy_m6_assessment import assessment_input,final_output

pytestmark=pytest.mark.integration


def _create_historical_recording_tables(c):
    # Current startup has no legacy execution schema. This historical reader
    # test supplies only the original recording dependencies in its own schema.
    c.execute("""CREATE TABLE m5_cycles (
        id BIGINT PRIMARY KEY, cycle_id UUID UNIQUE NOT NULL, owner_user_id BIGINT NOT NULL REFERENCES users(id),
        personalized_profile_id BIGINT NOT NULL REFERENCES assessment_personalized_profiles(id),
        profile_ref_json JSONB NOT NULL, selected_role_ref_json JSONB NOT NULL, target_set_json JSONB NOT NULL,
        target_set_checksum TEXT NOT NULL, time_budget_seconds INTEGER NOT NULL,
        calendar_window_seconds INTEGER NOT NULL, parameter_sources_json JSONB NOT NULL, usage_scope TEXT NOT NULL,
        status TEXT NOT NULL, created_by BIGINT NOT NULL REFERENCES users(id),
        execution_manifest_json JSONB, execution_manifest_checksum TEXT)""")
    c.execute("""CREATE TABLE m5_cycle_sessions (
        id BIGINT PRIMARY KEY, session_id UUID UNIQUE NOT NULL, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        ordinal INTEGER NOT NULL, status TEXT NOT NULL, created_by BIGINT NOT NULL REFERENCES users(id),
        UNIQUE (cycle_db_id,ordinal))""")
    c.execute("""CREATE TABLE m5_assessment_situations (
        id BIGINT PRIMARY KEY, assessment_situation_id UUID UNIQUE NOT NULL,
        case_version_id BIGINT NOT NULL REFERENCES m5_case_versions(id),
        personalized_profile_id BIGINT NOT NULL REFERENCES assessment_personalized_profiles(id),
        cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id), session_db_id BIGINT NOT NULL REFERENCES m5_cycle_sessions(id),
        usage_scope TEXT NOT NULL, status TEXT NOT NULL, snapshot_json JSONB NOT NULL,
        execution_payload_json JSONB NOT NULL, snapshot_checksum TEXT NOT NULL)""")
    c.execute("""CREATE TABLE m5_c45_handoffs (
        handoff_id UUID PRIMARY KEY, assessment_situation_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        mode TEXT NOT NULL, boundary_sequence INTEGER NOT NULL, envelope_json JSONB NOT NULL,
        envelope_checksum TEXT NOT NULL, receiver_status TEXT NOT NULL)""")


@pytest.fixture
def archived(test_database_url):
    schema='legacy_m6_pytest_'+uuid4().hex
    @contextmanager
    def connect():
        with psycopg.connect(test_database_url,row_factory=dict_row) as c:
            c.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)))
            yield c
    with psycopg.connect(test_database_url) as c:
        c.execute(psycopg.sql.SQL('CREATE SCHEMA {}').format(psycopg.sql.Identifier(schema)))
    try:
        with connect() as c:
            c.execute('CREATE TABLE users(id BIGINT PRIMARY KEY)');c.execute('INSERT INTO users VALUES(99)')
            c.execute('CREATE TABLE assessment_personalized_profiles(id BIGINT PRIMARY KEY,status TEXT,content_json JSONB,provenance_json JSONB,checksum TEXT)')
            ensure_m5_runtime_schema(c)
            assert c.execute("SELECT to_regclass('m5_assessment_situations') AS name").fetchone()['name'] is None
            _create_historical_recording_tables(c)
            history.ensure_schema(c)
            handoff=insert_saved_recording(c)
        yield connect,handoff
    finally:
        with psycopg.connect(test_database_url) as c:
            c.execute(psycopg.sql.SQL('DROP SCHEMA {} CASCADE').format(psycopg.sql.Identifier(schema)))


def test_saved_evidence_and_c54_survive_schema_and_read_only_adapter(archived):
    connect,handoff=archived
    candidate=json.loads((Path(__file__).parents[1]/'fixtures/m6_gc/v1/candidates/independent.json').read_text())
    material=candidate['material'];analysis=candidate['draft_analysis'];as_id=candidate['resolver_input']['row']['id']
    request,attempt,revision,assessment_request,assessment_attempt,assessment_revision,c54=[uuid4() for _ in range(7)]
    payload=assessment_input();payload.update(evidence_revision_id=str(revision),evidence_hash=definition_checksum(analysis))
    output=final_output(payload);c54_payload={'status':'final','historical':True}
    with connect() as c:
        c.execute('''INSERT INTO m6_processing_requests(id,as_db_id,handoff_id,mode,input_json,input_hash,mechanism_json,
            mechanism_hash,status,created_by,synthetic_confirmed) VALUES(%s,%s,%s,'final',%s::jsonb,%s,'{}','archived','succeeded',99,TRUE)''',
            (request,as_id,handoff['handoff_id'],json.dumps(material),definition_checksum(material)))
        c.execute("INSERT INTO m6_processing_attempts(id,request_id,attempt_no,lease_token,status) VALUES(%s,%s,1,%s,'succeeded')",(attempt,request,uuid4()))
        c.execute('''INSERT INTO m6_analysis_revisions(id,request_id,as_db_id,accepted_attempt_id,output_json,output_hash)
            VALUES(%s,%s,%s,%s,%s::jsonb,%s)''',(revision,request,as_id,attempt,json.dumps(analysis),definition_checksum(analysis)))
        for bundle in analysis['bundles']:
            bid=uuid4()
            c.execute('INSERT INTO m6_evidence_bundles VALUES(%s,%s,%s)',(bid,as_id,bundle['indicator_id']))
            c.execute('INSERT INTO m6_bundle_revisions VALUES(%s,%s,%s,%s::jsonb)',(bid,revision,as_id,json.dumps(bundle)))
        c.execute('''INSERT INTO m6_assessment_requests(id,as_db_id,evidence_revision_id,mode,input_json,input_hash,
            mechanism_json,mechanism_hash,status,created_by,synthetic_confirmed) VALUES(%s,%s,%s,'final',%s::jsonb,%s,'{}','archived','succeeded',99,TRUE)''',
            (assessment_request,as_id,revision,json.dumps(payload),definition_checksum(payload)))
        c.execute("INSERT INTO m6_assessment_attempts(id,request_id,attempt_no,lease_token,status) VALUES(%s,%s,1,%s,'succeeded')",(assessment_attempt,assessment_request,uuid4()))
        c.execute('''INSERT INTO m6_assessment_revisions(id,request_id,as_db_id,accepted_attempt_id,mode,output_json,output_hash)
            VALUES(%s,%s,%s,%s,'final',%s::jsonb,%s)''',(assessment_revision,assessment_request,as_id,assessment_attempt,json.dumps(output),definition_checksum(output)))
        c.execute('''INSERT INTO m6_c54_revisions(id,assessment_revision_id,as_db_id,handoff_id,mode,payload_json,payload_hash)
            VALUES(%s,%s,%s,%s,'final',%s::jsonb,%s)''',(c54,assessment_revision,as_id,handoff['handoff_id'],json.dumps(c54_payload),definition_checksum(c54_payload)))
        for item in output['targets']:
            iid=uuid4()
            c.execute('INSERT INTO m6_indicator_assessments VALUES(%s,%s,%s)',(iid,as_id,item['indicator_id']))
            c.execute('INSERT INTO m6_indicator_assessment_revisions VALUES(%s,%s,%s,%s,%s::jsonb,%s)',
                (uuid4(),iid,assessment_revision,as_id,json.dumps(item),definition_checksum(item)))
    with connect() as c:
        history.ensure_schema(c)
        assert history.read_request(c,request)['status']=='succeeded'
        saved=history.read_analysis(c,revision)
        assert saved['analysis']==analysis and len(saved['bundles'])==len(analysis['bundles'])
        assert history.read_assessment_request(c,assessment_request)['status']=='succeeded'
        assessed=history.read_result(c,assessment_revision)
        assert assessed['output']==output and assessed['c54']['payload']==c54_payload
        assert len(assessed['indicator_assessments'])==len(output['targets'])
        with pytest.raises(Exception):
            with c.transaction():c.execute("UPDATE m6_analysis_revisions SET output_json='{}'")
