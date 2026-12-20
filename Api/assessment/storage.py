"""Хранение единого исполнения Assessment; старые Cycle/Session здесь не используются."""
from __future__ import annotations

from datetime import datetime
import json
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from Api.m5_case_runtime import checksum
from Api.assessment.submission import EMPTY


COMPLETED_AS_REASONS = ("explicit_submission", "clear_submission", "passport_alternative", EMPTY)
WITHDRAWN_ACTION = 'withdrawn'


def encoded(value):
    return jsonable_encoder(value)


def dump(value):
    return json.dumps(encoded(value), ensure_ascii=False)


def ensure_schema(c):
    c.execute("ALTER TABLE assessments DROP CONSTRAINT IF EXISTS assessment_plan_state")
    c.execute("""ALTER TABLE assessments ADD CONSTRAINT assessment_plan_state CHECK (
        (status='awaiting_profile' AND profile_id IS NULL AND plan_json IS NULL AND plan_checksum IS NULL)
        OR (status IN ('planned','preparing','ready','active','between','waiting','collection_closed')
            AND profile_id IS NOT NULL AND plan_json IS NOT NULL AND plan_checksum IS NOT NULL))""")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS close_reason TEXT")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS collection_json JSONB")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS collection_checksum TEXT")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS elapsed_offset_seconds INTEGER NOT NULL DEFAULT 0")
    c.execute("ALTER TABLE assessments ADD COLUMN IF NOT EXISTS continue_requested BOOLEAN NOT NULL DEFAULT FALSE")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_situations (
        situation_id UUID PRIMARY KEY, assessment_id UUID NOT NULL REFERENCES assessments(assessment_id),
        position INTEGER NOT NULL CHECK(position>=0), case_id TEXT NOT NULL, case_version TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('preparing','ready','active','closed','failed','cancelled')),
        input_json JSONB NOT NULL,input_checksum TEXT NOT NULL,
        generated_json JSONB,generated_checksum TEXT,admission_json JSONB,
        runtime_json JSONB NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 0,
        draft_json JSONB NOT NULL DEFAULT '{}',
        presented_at TIMESTAMPTZ,closed_at TIMESTAMPTZ,close_reason TEXT,
        final_json JSONB,final_checksum TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(assessment_id,position))""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_history (
        id UUID PRIMARY KEY,situation_id UUID NOT NULL REFERENCES assessment_situations(situation_id),
        sequence_no INTEGER NOT NULL,kind TEXT NOT NULL,author TEXT,recipients TEXT[] NOT NULL DEFAULT '{}',
        text TEXT,payload JSONB NOT NULL DEFAULT '{}',occurred_at TIMESTAMPTZ NOT NULL,
        UNIQUE(situation_id,sequence_no))""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_material_deliveries (
        situation_id UUID NOT NULL REFERENCES assessment_situations(situation_id),material_id TEXT NOT NULL,
        recipient TEXT NOT NULL,history_id UUID NOT NULL REFERENCES assessment_history(id),
        PRIMARY KEY(situation_id,material_id,recipient,history_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_actions (
        id UUID PRIMARY KEY,assessment_id UUID NOT NULL REFERENCES assessments(assessment_id),
        situation_id UUID REFERENCES assessment_situations(situation_id),request_id TEXT NOT NULL,
        request_checksum TEXT NOT NULL,request_json JSONB NOT NULL,state TEXT NOT NULL,
        result_json JSONB,created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(assessment_id,request_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_work (
        id UUID PRIMARY KEY,assessment_id UUID NOT NULL REFERENCES assessments(assessment_id),
        situation_id UUID REFERENCES assessment_situations(situation_id),action_id UUID REFERENCES assessment_actions(id),
        kind TEXT NOT NULL,priority INTEGER NOT NULL CHECK(priority IN (1,2,3)),
        work_key TEXT NOT NULL UNIQUE,payload JSONB NOT NULL,state TEXT NOT NULL DEFAULT 'queued',
        attempt INTEGER NOT NULL DEFAULT 0,attempt_token UUID,lease_until TIMESTAMPTZ,
        error_code TEXT,created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),finished_at TIMESTAMPTZ)""")
    c.execute("CREATE INDEX IF NOT EXISTS assessment_work_pending ON assessment_work(priority,created_at) WHERE state='queued'")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_recovery_receipts (
        organization_id BIGINT NOT NULL REFERENCES organizations(id),
        assessment_id UUID NOT NULL REFERENCES assessments(assessment_id),
        work_id UUID NOT NULL REFERENCES assessment_work(id),
        failure_version INTEGER NOT NULL CHECK(failure_version > 0),
        actor_kind TEXT NOT NULL CHECK(actor_kind IN ('operator','participant')),
        actor_user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
        request_id TEXT NOT NULL CHECK(length(request_id) BETWEEN 1 AND 160),
        request_fingerprint TEXT NOT NULL CHECK(request_fingerprint ~ '^[0-9a-f]{64}$'),
        receipt_json JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(work_id,failure_version),
        UNIQUE(assessment_id,actor_kind,actor_user_id,request_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_llm_attempts (
        id UUID PRIMARY KEY,work_id UUID NOT NULL REFERENCES assessment_work(id),attempt_token UUID NOT NULL,
        messages_json JSONB NOT NULL,response_json JSONB,error_code TEXT,disposition TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),UNIQUE(work_id,attempt_token))""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_clock_intervals (
        id UUID PRIMARY KEY,assessment_id UUID NOT NULL REFERENCES assessments(assessment_id),
        situation_id UUID NOT NULL REFERENCES assessment_situations(situation_id),
        kind TEXT NOT NULL CHECK(kind IN ('active','blocking')),operation_id UUID,
        started_at TIMESTAMPTZ NOT NULL,ended_at TIMESTAMPTZ,
        CHECK(ended_at IS NULL OR ended_at>=started_at))""")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS assessment_one_active_clock
        ON assessment_clock_intervals(assessment_id) WHERE kind='active' AND ended_at IS NULL""")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS assessment_one_block_per_operation
        ON assessment_clock_intervals(assessment_id,operation_id) WHERE kind='blocking'""")
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_problem_outbox (
        problem_id UUID PRIMARY KEY,situation_id UUID NOT NULL REFERENCES assessment_situations(situation_id),
        cause_key TEXT NOT NULL,payload JSONB NOT NULL,revision INTEGER NOT NULL DEFAULT 1,
        delivered_revision INTEGER NOT NULL DEFAULT 0,last_error TEXT,
        UNIQUE(situation_id,cause_key))""")
    c.execute("""CREATE OR REPLACE FUNCTION protect_assessment_situation() RETURNS trigger AS $$ BEGIN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'AS history cannot be deleted'; END IF;
        IF (NEW.situation_id,NEW.assessment_id,NEW.position,NEW.case_id,NEW.case_version,NEW.input_json,NEW.input_checksum)
           IS DISTINCT FROM (OLD.situation_id,OLD.assessment_id,OLD.position,OLD.case_id,OLD.case_version,OLD.input_json,OLD.input_checksum)
           OR (OLD.generated_json IS NOT NULL AND (NEW.generated_json,NEW.generated_checksum,NEW.admission_json)
               IS DISTINCT FROM (OLD.generated_json,OLD.generated_checksum,OLD.admission_json))
           OR (OLD.final_json IS NOT NULL AND NEW IS DISTINCT FROM OLD) THEN
            RAISE EXCEPTION 'AS input, admitted content and closed snapshot are immutable'; END IF;
        RETURN NEW; END $$ LANGUAGE plpgsql""")
    c.execute('DROP TRIGGER IF EXISTS immutable_assessment_situation ON assessment_situations')
    c.execute("""CREATE TRIGGER immutable_assessment_situation BEFORE UPDATE OR DELETE ON assessment_situations
        FOR EACH ROW EXECUTE FUNCTION protect_assessment_situation()""")
    c.execute("""CREATE OR REPLACE FUNCTION protect_assessment_recording() RETURNS trigger AS $$ BEGIN
        IF TG_OP IN ('UPDATE','DELETE') THEN RAISE EXCEPTION 'Assessment recording is immutable'; END IF;
        IF TG_TABLE_NAME='assessment_history' THEN
            IF EXISTS (SELECT 1 FROM assessment_situations WHERE situation_id=NEW.situation_id AND state='closed') THEN
                RAISE EXCEPTION 'Closed AS cannot receive new history'; END IF; END IF;
        RETURN NEW; END $$ LANGUAGE plpgsql""")
    for table in ('assessment_history','assessment_llm_attempts'):
        c.execute(f'DROP TRIGGER IF EXISTS immutable_assessment_recording ON {table}')
        c.execute(f'''CREATE TRIGGER immutable_assessment_recording BEFORE INSERT OR UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_assessment_recording()''')
    c.execute("""CREATE OR REPLACE FUNCTION protect_assessment_collection() RETURNS trigger AS $$ BEGIN
        IF OLD.collection_json IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
            RAISE EXCEPTION 'Closed Assessment collection is immutable'; END IF;
        RETURN NEW; END $$ LANGUAGE plpgsql""")
    c.execute('DROP TRIGGER IF EXISTS immutable_assessment_collection ON assessments')
    c.execute("""CREATE TRIGGER immutable_assessment_collection BEFORE UPDATE ON assessments
        FOR EACH ROW EXECUTE FUNCTION protect_assessment_collection()""")
    from Api.assessment.m6 import ensure_schema as ensure_m6_schema
    ensure_m6_schema(c)
    from Api.assessment.results import ensure_schema as ensure_result_schema
    ensure_result_schema(c)


def now(c):
    return c.execute('SELECT clock_timestamp() AS value').fetchone()['value']


def assessment(c, identity, *, owner=None, lock=True):
    row = c.execute('SELECT * FROM assessments WHERE assessment_id=%s'+(' FOR NO KEY UPDATE' if lock else ''),
                    (UUID(str(identity)),)).fetchone()
    if row is None or (owner is not None and row['owner_user_id'] != owner):
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    if row['plan_json'] is None or checksum(row['plan_json']) != row['plan_checksum']:
        raise ValueError('ASSESSMENT_PLAN_NOT_READY_OR_CHANGED')
    from Api.assessment.one_reply import require_plan
    require_plan(c, row['plan_json'])
    assignment=c.execute('SELECT organization_id FROM organization_assessment_assignments WHERE id=%s',
                         (row['assignment_id'],)).fetchone()
    if assignment is None:
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    result=dict(row)
    result['organization_id']=assignment['organization_id']
    return result


def current(c, row):
    value = c.execute('SELECT * FROM assessment_situations WHERE assessment_id=%s AND position=%s',
                      (row['assessment_id'],row['position'])).fetchone()
    return dict(value) if value else None


def event(c, situation_id, kind, at, *, author=None, recipients=(), text=None, payload=None, identity=None):
    eid = identity or uuid4()
    sequence = c.execute('SELECT COALESCE(MAX(sequence_no),0)+1 AS n FROM assessment_history WHERE situation_id=%s',
                         (situation_id,)).fetchone()['n']
    c.execute('''INSERT INTO assessment_history(id,situation_id,sequence_no,kind,author,recipients,text,payload,occurred_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)''',
        (eid,situation_id,sequence,kind,author,list(recipients),text,dump(payload or {}),at))
    return str(eid)


def history(c, situation_id):
    return encoded(c.execute('SELECT * FROM assessment_history WHERE situation_id=%s ORDER BY sequence_no',
                              (situation_id,)).fetchall())


def enqueue(c, row, *, kind, key, payload, situation_id=None, action_id=None):
    priority = {'dialogue':1,'character':1,'prepare':2,'review':2,'m6':3,'m6_indicator':3,'report':3}[kind]
    result = c.execute('''INSERT INTO assessment_work(id,assessment_id,situation_id,action_id,kind,priority,work_key,payload)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(work_key) DO NOTHING RETURNING *''',
        (uuid4(),row['assessment_id'],situation_id,action_id,kind,priority,key,dump(payload))).fetchone()
    if result:
        from Api.assessment import incidents
        incidents.enqueued(c,row,result)
    return dict(result) if result else None


def receipt(c, row, request_id, request):
    saved = c.execute('SELECT * FROM assessment_actions WHERE assessment_id=%s AND request_id=%s',
                       (row['assessment_id'],request_id)).fetchone()
    if saved and saved['state'] == WITHDRAWN_ACTION:
        raise ValueError('ASSESSMENT_COMMAND_WITHDRAWN')
    if saved and saved['request_checksum'] != checksum(encoded(request)):
        raise ValueError('ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT')
    return dict(saved) if saved else None


def participant_receipt(c, identity, owner, request_id):
    row = c.execute('''SELECT action.state AS action_state, action.request_json->>'kind' AS kind,
            recovery.work_id IS NOT NULL AS retry
        FROM assessments assessment
        JOIN organization_assessment_assignments assignment ON assignment.id=assessment.assignment_id
        LEFT JOIN assessment_actions action ON action.assessment_id=assessment.assessment_id AND action.request_id=%s
        LEFT JOIN assessment_recovery_receipts recovery ON recovery.assessment_id=assessment.assessment_id
            AND recovery.actor_kind='participant' AND recovery.actor_user_id=assessment.owner_user_id
            AND recovery.request_id=%s
        WHERE assessment.assessment_id=%s AND assessment.owner_user_id=%s
            AND assignment.status='active' AND assignment.revoked_at IS NULL
            AND assignment.recipient_user_id=assessment.owner_user_id
            AND EXISTS (SELECT 1 FROM organization_memberships m
                        JOIN organizations o ON o.id=m.organization_id AND o.is_active
                        WHERE m.user_id=assessment.owner_user_id AND m.organization_id=assignment.organization_id)''',
        (request_id, request_id, identity, owner)).fetchone()
    if row is None:
        return None
    if row['retry']:
        return {'accepted': True, 'kind': 'retry'}
    if row['action_state'] == WITHDRAWN_ACTION:
        return {'accepted': False, 'withdrawn': True}
    result = {'accepted': row['action_state'] is not None}
    if row['kind'] is not None:
        result['kind'] = row['kind']
    return result


def new_action(c, row, request_id, request, *, situation_id=None, state='pending'):
    identity = uuid4()
    c.execute('''INSERT INTO assessment_actions(id,assessment_id,situation_id,request_id,request_checksum,request_json,state)
        VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s)''',
        (identity,row['assessment_id'],situation_id,request_id,checksum(encoded(request)),dump(request),state))
    return identity


def finish_action(c, action_id, result):
    c.execute("UPDATE assessment_actions SET state='completed',result_json=%s::jsonb WHERE id=%s",
              (dump(result),action_id))


def recovery_receipt(c, assessment_id, actor_kind, actor_user_id, request_id):
    return c.execute("""SELECT * FROM assessment_recovery_receipts
        WHERE assessment_id=%s AND actor_kind=%s AND actor_user_id=%s AND request_id=%s""",
        (assessment_id, actor_kind, actor_user_id, request_id)).fetchone()


def save_recovery_receipt(c, *, assessment_id, work_id, failure_version, organization_id,
                          actor_kind, actor_user_id, request_id, request_fingerprint, receipt, at):
    saved = c.execute("""INSERT INTO assessment_recovery_receipts
            (organization_id,assessment_id,work_id,failure_version,actor_kind,actor_user_id,
             request_id,request_fingerprint,receipt_json,created_at)
        SELECT assignment.organization_id,work.assessment_id,work.id,%s,%s,%s,%s,%s,%s::jsonb,%s
        FROM assessment_work work
        JOIN assessments assessment ON assessment.assessment_id=work.assessment_id
        JOIN organization_assessment_assignments assignment ON assignment.id=assessment.assignment_id
        WHERE work.id=%s AND work.assessment_id=%s AND assignment.organization_id=%s AND work.attempt=%s
        RETURNING *""", (failure_version, actor_kind, actor_user_id, request_id, request_fingerprint,
                          dump(receipt), at, work_id, assessment_id, organization_id, failure_version)).fetchone()
    if saved is None:
        raise ValueError('ASSESSMENT_RECOVERY_RECEIPT_SCOPE_CHANGED')
    return saved


def latest_recovery_receipt(c, work_id):
    return c.execute("""SELECT * FROM assessment_recovery_receipts WHERE work_id=%s
        ORDER BY failure_version DESC LIMIT 1""", (work_id,)).fetchone()
