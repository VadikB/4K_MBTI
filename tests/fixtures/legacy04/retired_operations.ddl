-- Historical DDL from 9ec43e8e4cdd802d59374971759564c64f82f019.
-- Api/m5_equivalent_generation.py:111 and Api/m7_return_integration.py:108.
-- Synthetic rehearsal fixture. Columns, indexes, PK and FKs were compared with C132.
CREATE TABLE m5_equivalent_generation_operations (
    id UUID PRIMARY KEY,
    request_key TEXT NOT NULL,
    request_checksum TEXT NOT NULL,
    cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
    position_id UUID NOT NULL REFERENCES m7_route_positions(id),
    expected_as_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
    requested_by BIGINT NOT NULL REFERENCES users(id),
    variability_ref_json JSONB NOT NULL,
    input_json JSONB NOT NULL,
    input_checksum TEXT NOT NULL,
    provider_config_json JSONB NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','leased','completed','failed','rejected_late')),
    lease_token UUID,
    lease_expires_at TIMESTAMPTZ,
    attempt_no INTEGER NOT NULL DEFAULT 0,
    output_json JSONB,
    output_checksum TEXT,
    validation_json JSONB,
    candidate_as_db_id BIGINT REFERENCES m5_assessment_situations(id),
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    UNIQUE(cycle_db_id,request_key)
);

CREATE TABLE m7_return_presence_clients (
    cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
    client_id UUID NOT NULL,
    owner_user_id BIGINT NOT NULL,
    assessment_situation_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
    last_seen_at TIMESTAMPTZ NOT NULL,
    lease_expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY(cycle_db_id,client_id)
);
