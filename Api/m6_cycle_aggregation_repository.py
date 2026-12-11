from __future__ import annotations

import json
from uuid import UUID, uuid4

from Api.m5_case_runtime import checksum
from Api.assessment_configuration import definition_checksum
from Api.assessment.history import read_cycle_record


def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS m6_cycle_calculations (
        id UUID PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id), revision_no INTEGER NOT NULL,
        request_key TEXT NOT NULL, request_hash TEXT NOT NULL, composition_checksum TEXT NOT NULL,
        input_json JSONB NOT NULL, input_hash TEXT NOT NULL, result_json JSONB NOT NULL, result_hash TEXT NOT NULL,
        c56_json JSONB NOT NULL, c56_hash TEXT NOT NULL, created_by BIGINT NOT NULL REFERENCES users(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(cycle_db_id,revision_no), UNIQUE(cycle_db_id,request_key))""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m6_cycle_calculation_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M6 cycle calculation is immutable'; END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m6_cycle_calculation ON m6_cycle_calculations")
    connection.execute("""CREATE TRIGGER immutable_m6_cycle_calculation BEFORE UPDATE OR DELETE ON m6_cycle_calculations
        FOR EACH ROW EXECUTE FUNCTION prevent_m6_cycle_calculation_change()""")






def read(connection, calculation_id):
    row = connection.execute("SELECT * FROM m6_cycle_calculations WHERE id=%s", (UUID(str(calculation_id)),)).fetchone()
    if not row: raise ValueError("M6_CYCLE_CALCULATION_NOT_FOUND")
    for value, digest in ((row["input_json"], row["input_hash"]), (row["result_json"], row["result_hash"]), (row["c56_json"], row["c56_hash"])):
        if checksum(value) != digest: raise ValueError("CHECKSUM_MISMATCH")
    return {"id": str(row["id"]), "revision_no": row["revision_no"], "created_at": row["created_at"], "c56": row["c56_json"]}


def read_latest_for_cycle(connection, cycle_id):
    cycle = read_cycle_record(connection, cycle_id)
    row = connection.execute("SELECT id FROM m6_cycle_calculations WHERE cycle_db_id=%s ORDER BY revision_no DESC LIMIT 1", (cycle["id"],)).fetchone()
    if not row: raise ValueError("M6_CYCLE_CALCULATION_NOT_FOUND")
    return read(connection, row["id"])
