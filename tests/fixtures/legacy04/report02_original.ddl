-- Historical DDL from 32a13d3da6c7c63f33f13b126773aeb8861099e6.
-- Api/database.py and Api/m8_report_access.py before REPORT-02 (#227).
ALTER TABLE questionnaire_response_revisions ADD COLUMN recipient_mapping_json JSONB;

CREATE TABLE m8_report_access_revisions (
    id BIGSERIAL PRIMARY KEY,
    organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    assignment_ref TEXT NOT NULL,
    questionnaire_revision_id BIGINT NOT NULL REFERENCES questionnaire_response_revisions(id) ON DELETE RESTRICT,
    revision_no INTEGER NOT NULL,
    participant_required BOOLEAN NOT NULL DEFAULT TRUE CHECK (participant_required),
    customer_enabled BOOLEAN NOT NULL,
    source_author TEXT NOT NULL,
    confirmed_by_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    confirmed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    contract_version TEXT NOT NULL,
    UNIQUE(organization_id,assignment_ref,revision_no),
    UNIQUE(questionnaire_revision_id)
);

CREATE TABLE m8_report_access_recipients (
    access_revision_id BIGINT NOT NULL REFERENCES m8_report_access_revisions(id) ON DELETE RESTRICT,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    PRIMARY KEY(access_revision_id,user_id)
);

CREATE TABLE m8_cycle_report_access (
    cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id) ON DELETE RESTRICT,
    access_revision_id BIGINT REFERENCES m8_report_access_revisions(id) ON DELETE RESTRICT,
    participant_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
    assignment_ref TEXT,
    frozen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    contract_version TEXT NOT NULL
);

CREATE TABLE m8_cycle_report_recipients (
    cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id) ON DELETE RESTRICT,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    PRIMARY KEY(cycle_db_id,user_id)
);

CREATE TRIGGER immutable_m8_report_access_revisions BEFORE UPDATE OR DELETE ON m8_report_access_revisions
    FOR EACH ROW EXECUTE FUNCTION prevent_m8_report_access_history_change();
CREATE TRIGGER immutable_m8_report_access_recipients BEFORE UPDATE OR DELETE ON m8_report_access_recipients
    FOR EACH ROW EXECUTE FUNCTION prevent_m8_report_access_history_change();
CREATE TRIGGER immutable_m8_cycle_report_access BEFORE UPDATE OR DELETE ON m8_cycle_report_access
    FOR EACH ROW EXECUTE FUNCTION prevent_m8_report_access_history_change();
CREATE TRIGGER immutable_m8_cycle_report_recipients BEFORE UPDATE OR DELETE ON m8_cycle_report_recipients
    FOR EACH ROW EXECUTE FUNCTION prevent_m8_report_access_history_change();
