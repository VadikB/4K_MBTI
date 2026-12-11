"""Read-only исторические M6/C-54; DDL сохраняет прежние данные, обработчиков нет."""
from uuid import UUID
from Api.assessment_configuration import definition_checksum
from Api.assessment.legacy_m6_evidence import validate_analysis
from Api.assessment.legacy_m6_assessment import validate_assessment
SUPPORTED_REFS=frozenset({'m6_indicator_assessment/1.0.1','m6_indicator_assessment/1.0.2'})


def _ensure_assessment_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_assessment_requests (
        id UUID PRIMARY KEY, as_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        evidence_revision_id UUID NOT NULL REFERENCES m6_analysis_revisions(id), mode TEXT NOT NULL CHECK(mode IN ('interim','final')),
        input_json JSONB NOT NULL, input_hash TEXT NOT NULL, mechanism_json JSONB NOT NULL, mechanism_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed')),
        created_by BIGINT NOT NULL REFERENCES users(id), synthetic_confirmed BOOLEAN NOT NULL CHECK(synthetic_confirmed),
        lease_token UUID, lease_expires_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE(as_db_id,evidence_revision_id,mode,mechanism_hash), UNIQUE(id,as_db_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_assessment_request_keys (
        as_db_id BIGINT NOT NULL, key TEXT NOT NULL, request_id UUID NOT NULL,
        PRIMARY KEY(as_db_id,key), FOREIGN KEY(request_id,as_db_id) REFERENCES m6_assessment_requests(id,as_db_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_assessment_attempts (
        id UUID PRIMARY KEY, request_id UUID NOT NULL REFERENCES m6_assessment_requests(id), attempt_no INTEGER NOT NULL,
        lease_token UUID NOT NULL, status TEXT NOT NULL, trace_json JSONB NOT NULL DEFAULT '{}', error_code TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(request_id,attempt_no), UNIQUE(id,request_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_assessment_revisions (
        id UUID PRIMARY KEY, request_id UUID NOT NULL UNIQUE, as_db_id BIGINT NOT NULL, accepted_attempt_id UUID NOT NULL,
        mode TEXT NOT NULL, output_json JSONB NOT NULL, output_hash TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE(id,as_db_id), FOREIGN KEY(request_id,as_db_id) REFERENCES m6_assessment_requests(id,as_db_id),
        FOREIGN KEY(accepted_attempt_id,request_id) REFERENCES m6_assessment_attempts(id,request_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_indicator_assessments (
        id UUID PRIMARY KEY, as_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id), indicator_id TEXT NOT NULL,
        UNIQUE(as_db_id,indicator_id), UNIQUE(id,as_db_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_indicator_assessment_revisions (
        id UUID PRIMARY KEY, indicator_assessment_id UUID NOT NULL, assessment_revision_id UUID NOT NULL,
        as_db_id BIGINT NOT NULL, content_json JSONB NOT NULL, content_hash TEXT NOT NULL,
        FOREIGN KEY(indicator_assessment_id,as_db_id) REFERENCES m6_indicator_assessments(id,as_db_id),
        FOREIGN KEY(assessment_revision_id,as_db_id) REFERENCES m6_assessment_revisions(id,as_db_id),
        UNIQUE(indicator_assessment_id,assessment_revision_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_no_assessment_revisions (
        id UUID PRIMARY KEY, assessment_revision_id UUID NOT NULL, as_db_id BIGINT NOT NULL, indicator_id TEXT NOT NULL,
        content_json JSONB NOT NULL, content_hash TEXT NOT NULL,
        FOREIGN KEY(assessment_revision_id,as_db_id) REFERENCES m6_assessment_revisions(id,as_db_id),
        UNIQUE(assessment_revision_id,indicator_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_c54_revisions (
        id UUID PRIMARY KEY, assessment_revision_id UUID NOT NULL UNIQUE, as_db_id BIGINT NOT NULL,
        handoff_id UUID NOT NULL REFERENCES m5_c45_handoffs(handoff_id), mode TEXT NOT NULL,
        payload_json JSONB NOT NULL, payload_hash TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        FOREIGN KEY(assessment_revision_id,as_db_id) REFERENCES m6_assessment_revisions(id,as_db_id))""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m6_assessment_revision_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M6 assessment revision is immutable'; END; $$ LANGUAGE plpgsql""")
    for table in ("m6_assessment_revisions", "m6_indicator_assessment_revisions", "m6_no_assessment_revisions", "m6_c54_revisions"):
        connection.execute(f"DROP TRIGGER IF EXISTS immutable_m6_assessment ON {table}")
        connection.execute(f"CREATE TRIGGER immutable_m6_assessment BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION prevent_m6_assessment_revision_change()")
    connection.execute("""CREATE OR REPLACE FUNCTION protect_m6_assessment_request_input() RETURNS trigger AS $$
        BEGIN
            IF NEW.as_db_id IS DISTINCT FROM OLD.as_db_id
               OR NEW.evidence_revision_id IS DISTINCT FROM OLD.evidence_revision_id
               OR NEW.mode IS DISTINCT FROM OLD.mode
               OR NEW.input_json IS DISTINCT FROM OLD.input_json
               OR NEW.input_hash IS DISTINCT FROM OLD.input_hash
               OR NEW.mechanism_json IS DISTINCT FROM OLD.mechanism_json
               OR NEW.mechanism_hash IS DISTINCT FROM OLD.mechanism_hash
               OR NEW.created_by IS DISTINCT FROM OLD.created_by
               OR NEW.synthetic_confirmed IS DISTINCT FROM OLD.synthetic_confirmed THEN
                RAISE EXCEPTION 'M6 assessment request input is immutable';
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m6_assessment_request_input ON m6_assessment_requests")
    connection.execute("""CREATE TRIGGER immutable_m6_assessment_request_input BEFORE UPDATE ON m6_assessment_requests
        FOR EACH ROW EXECUTE FUNCTION protect_m6_assessment_request_input()""")


def ensure_schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS m6_processing_requests (
        id UUID PRIMARY KEY, as_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        handoff_id UUID NOT NULL REFERENCES m5_c45_handoffs(handoff_id), mode TEXT NOT NULL,
        input_json JSONB NOT NULL, input_hash TEXT NOT NULL, mechanism_json JSONB NOT NULL,
        mechanism_hash TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed')),
        created_by BIGINT NOT NULL REFERENCES users(id), synthetic_confirmed BOOLEAN NOT NULL CHECK(synthetic_confirmed),
        lease_token UUID, lease_expires_at TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE(as_db_id,mode,input_hash,mechanism_hash), UNIQUE(id,as_db_id))''')
    connection.execute('''CREATE TABLE IF NOT EXISTS m6_request_keys (
        as_db_id BIGINT NOT NULL, key TEXT NOT NULL, request_id UUID NOT NULL,
        PRIMARY KEY(as_db_id,key), FOREIGN KEY(request_id,as_db_id) REFERENCES m6_processing_requests(id,as_db_id))''')
    connection.execute('''CREATE TABLE IF NOT EXISTS m6_processing_attempts (
        id UUID PRIMARY KEY, request_id UUID NOT NULL REFERENCES m6_processing_requests(id),
        attempt_no INTEGER NOT NULL, lease_token UUID NOT NULL, status TEXT NOT NULL,
        trace_json JSONB NOT NULL DEFAULT '{}', error_code TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(request_id,attempt_no), UNIQUE(id,request_id))''')
    connection.execute('''CREATE TABLE IF NOT EXISTS m6_analysis_revisions (
        id UUID PRIMARY KEY, request_id UUID NOT NULL UNIQUE, as_db_id BIGINT NOT NULL,
        accepted_attempt_id UUID NOT NULL, output_json JSONB NOT NULL, output_hash TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(id,as_db_id),
        FOREIGN KEY(request_id,as_db_id) REFERENCES m6_processing_requests(id,as_db_id),
        FOREIGN KEY(accepted_attempt_id,request_id) REFERENCES m6_processing_attempts(id,request_id))''')
    connection.execute('''CREATE TABLE IF NOT EXISTS m6_evidence_bundles (
        id UUID PRIMARY KEY, as_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        indicator_id TEXT NOT NULL, UNIQUE(as_db_id,indicator_id), UNIQUE(id,as_db_id))''')
    connection.execute('''CREATE TABLE IF NOT EXISTS m6_bundle_revisions (
        bundle_id UUID NOT NULL, analysis_revision_id UUID NOT NULL, as_db_id BIGINT NOT NULL,
        content_json JSONB NOT NULL, PRIMARY KEY(bundle_id,analysis_revision_id),
        FOREIGN KEY(bundle_id,as_db_id) REFERENCES m6_evidence_bundles(id,as_db_id),
        FOREIGN KEY(analysis_revision_id,as_db_id) REFERENCES m6_analysis_revisions(id,as_db_id))''')


    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m6_revision_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M6 revision is immutable'; END; $$ LANGUAGE plpgsql""")
    for table in ('m6_analysis_revisions','m6_bundle_revisions','m6_evidence_bundles'):
        connection.execute(f'DROP TRIGGER IF EXISTS immutable_m6 ON {table}')
        connection.execute(f'CREATE TRIGGER immutable_m6 BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION prevent_m6_revision_change()')
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m6_request_input_change() RETURNS trigger AS $$
        BEGIN
            IF (NEW.as_db_id,NEW.handoff_id,NEW.mode,NEW.input_json,NEW.input_hash,
                NEW.mechanism_json,NEW.mechanism_hash,NEW.created_by,NEW.synthetic_confirmed)
               IS DISTINCT FROM
               (OLD.as_db_id,OLD.handoff_id,OLD.mode,OLD.input_json,OLD.input_hash,
                OLD.mechanism_json,OLD.mechanism_hash,OLD.created_by,OLD.synthetic_confirmed)
            THEN RAISE EXCEPTION 'M6 input is immutable'; END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql""")
    connection.execute('DROP TRIGGER IF EXISTS immutable_m6_input ON m6_processing_requests')
    connection.execute('CREATE TRIGGER immutable_m6_input BEFORE UPDATE ON m6_processing_requests FOR EACH ROW EXECUTE FUNCTION prevent_m6_request_input_change()')
    _ensure_assessment_schema(connection)
    from Api.m7_clarification_repository import ensure_schema as ensure_clarification_schema
    ensure_clarification_schema(connection)


def read_request(connection, request_id):
    row=connection.execute('''SELECT r.id,r.status,r.created_at,a.id AS analysis_revision_id
        FROM m6_processing_requests r LEFT JOIN m6_analysis_revisions a ON a.request_id=r.id WHERE r.id=%s''',(UUID(str(request_id)),)).fetchone()
    if not row: raise ValueError('M6_REQUEST_NOT_FOUND')
    return dict(row)


def read_analysis(connection, revision_id):
    row=connection.execute('''SELECT a.*,r.input_json,r.input_hash FROM m6_analysis_revisions a
        JOIN m6_processing_requests r ON r.id=a.request_id WHERE a.id=%s''',(UUID(str(revision_id)),)).fetchone()
    if not row: raise ValueError('M6_ANALYSIS_NOT_FOUND')
    if definition_checksum(row['output_json']) != row['output_hash'] or definition_checksum(row['input_json']) != row['input_hash']:
        raise ValueError('CHECKSUM_MISMATCH')
    validate_analysis(row['output_json'],row['input_json'])
    bundles=connection.execute('SELECT bundle_id,content_json FROM m6_bundle_revisions WHERE analysis_revision_id=%s',(row['id'],)).fetchall()
    return {'id':row['id'],'request_id':row['request_id'],'analysis':row['output_json'],
            'material':row['input_json'],'bundles':[dict(x) for x in bundles]}


def read_assessment_request(connection, request_id):
    row=connection.execute("""SELECT r.id,r.status,r.created_at,a.id AS assessment_revision_id,c.id AS c54_revision_id
        FROM m6_assessment_requests r LEFT JOIN m6_assessment_revisions a ON a.request_id=r.id
        LEFT JOIN m6_c54_revisions c ON c.assessment_revision_id=a.id WHERE r.id=%s""",(UUID(str(request_id)),)).fetchone()
    if not row: raise ValueError("M6_ASSESSMENT_REQUEST_NOT_FOUND")
    return dict(row)


def read_result(connection, revision_id):
    row=connection.execute("""SELECT a.*,r.input_json,r.input_hash,r.mechanism_json->>'ref' AS mechanism_ref,
        c.id AS c54_id,c.payload_json,c.payload_hash
        FROM m6_assessment_revisions a JOIN m6_assessment_requests r ON r.id=a.request_id
        JOIN m6_c54_revisions c ON c.assessment_revision_id=a.id WHERE a.id=%s""",(UUID(str(revision_id)),)).fetchone()
    if not row: raise ValueError("M6_ASSESSMENT_NOT_FOUND")
    if definition_checksum(row["input_json"])!=row["input_hash"] or definition_checksum(row["output_json"])!=row["output_hash"] or definition_checksum(row["payload_json"])!=row["payload_hash"]:
        raise ValueError("CHECKSUM_MISMATCH")
    validate_assessment(row["output_json"], row["input_json"],
                        require_current_bases=row["mechanism_ref"] in SUPPORTED_REFS)
    ia=connection.execute("""SELECT i.indicator_id,r.id AS revision_id,r.content_json FROM m6_indicator_assessment_revisions r
        JOIN m6_indicator_assessments i ON i.id=r.indicator_assessment_id WHERE r.assessment_revision_id=%s""",(row["id"],)).fetchall()
    absent=connection.execute("SELECT indicator_id,id AS revision_id,content_json FROM m6_no_assessment_revisions WHERE assessment_revision_id=%s",(row["id"],)).fetchall()
    return {"id":row["id"],"request_id":row["request_id"],"mode":row["mode"],"input":row["input_json"],
            "output":row["output_json"],"indicator_assessments":[dict(x) for x in ia],
            "no_assessments":[dict(x) for x in absent],"c54":{"id":row["c54_id"],"payload":row["payload_json"]}}
