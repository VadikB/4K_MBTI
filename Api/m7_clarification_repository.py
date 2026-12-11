from __future__ import annotations
import json
from uuid import UUID,uuid4
from Api.m5_case_runtime import checksum

def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_clarification_decisions(
        id UUID PRIMARY KEY,assessment_situation_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        c54_revision_id UUID NOT NULL REFERENCES m6_c54_revisions(id),status TEXT NOT NULL CHECK(status IN('ASK','NO_QUESTION','NEW_AS','WAIT_TECHNICAL','STOP')),
        input_json JSONB NOT NULL,input_checksum TEXT NOT NULL,mechanism_json JSONB,mechanism_checksum TEXT,
        question_json JSONB,explanation_json JSONB NOT NULL,trace_json JSONB NOT NULL DEFAULT '{}',created_by BIGINT NOT NULL REFERENCES users(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),UNIQUE(assessment_situation_db_id,c54_revision_id),UNIQUE(id,assessment_situation_db_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_clarification_keys(assessment_situation_db_id BIGINT NOT NULL,key TEXT NOT NULL,
        request_hash TEXT NOT NULL,decision_id UUID NOT NULL REFERENCES m7_clarification_decisions(id),PRIMARY KEY(assessment_situation_db_id,key))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_clarification_deliveries(decision_id UUID PRIMARY KEY REFERENCES m7_clarification_decisions(id),
        question_turn_id UUID NOT NULL UNIQUE,sequence_no INTEGER NOT NULL,delivered_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_clarification_responses(decision_id UUID PRIMARY KEY REFERENCES m7_clarification_decisions(id),
        outcome TEXT NOT NULL CHECK(outcome IN('answered','no_answer','refused')),request_id TEXT NOT NULL,answer_turn_id UUID UNIQUE,sequence_no INTEGER,
        handoff_id UUID REFERENCES m5_c45_handoffs(handoff_id),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CHECK((outcome='answered' AND answer_turn_id IS NOT NULL) OR (outcome<>'answered' AND answer_turn_id IS NULL)))""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m7_clarification_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M7 clarification history is immutable';END;$$ LANGUAGE plpgsql""")
    for table in ('m7_clarification_decisions','m7_clarification_deliveries','m7_clarification_responses'):
        connection.execute(f'DROP TRIGGER IF EXISTS immutable_m7_clarification ON {table}')
        connection.execute(f'CREATE TRIGGER immutable_m7_clarification BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION prevent_m7_clarification_change()')



def read(connection,decision_id):
    row=connection.execute("""SELECT d.*,q.question_turn_id,q.sequence_no AS question_sequence,r.outcome AS response_outcome,r.request_id AS response_request_id,
        r.answer_turn_id,r.sequence_no AS answer_sequence,r.handoff_id FROM m7_clarification_decisions d
        LEFT JOIN m7_clarification_deliveries q ON q.decision_id=d.id LEFT JOIN m7_clarification_responses r ON r.decision_id=d.id WHERE d.id=%s""",(UUID(str(decision_id)),)).fetchone()
    if not row:raise ValueError('M7_CLARIFICATION_NOT_FOUND')
    if checksum(row['input_json'])!=row['input_checksum']:raise ValueError('CHECKSUM_MISMATCH')
    return dict(row)
