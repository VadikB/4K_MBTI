"""Storage definitions retained for historical return records."""

def ensure_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_return_absence_events (
        id UUID PRIMARY KEY,cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        session_db_id BIGINT NOT NULL REFERENCES m5_cycle_sessions(id),
        position_id UUID NOT NULL REFERENCES m7_route_positions(id),
        assessment_situation_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        source_kind TEXT NOT NULL CHECK(source_kind IN('controlled_fixture','presence_lease')),source_ref TEXT NOT NULL,
        recognized_at TIMESTAMPTZ NOT NULL,policy_ref_json JSONB NOT NULL,
        status TEXT NOT NULL CHECK(status IN('recognized','consumed')),consumed_at TIMESTAMPTZ,
        result_json JSONB,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),UNIQUE(cycle_db_id,source_ref))""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_m7_one_open_return_event
        ON m7_return_absence_events(cycle_db_id) WHERE status='recognized'""")
    connection.execute("ALTER TABLE m7_return_absence_events DROP CONSTRAINT IF EXISTS m7_return_absence_events_source_kind_check")
    connection.execute("""ALTER TABLE m7_return_absence_events ADD CONSTRAINT m7_return_absence_events_source_kind_check
        CHECK(source_kind IN('controlled_fixture','presence_lease'))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_return_commands (
        cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),request_key TEXT NOT NULL,
        request_checksum TEXT NOT NULL,result_json JSONB NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        PRIMARY KEY(cycle_db_id,request_key))""")
