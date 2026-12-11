"""Schema of saved processing runs; no Cycle orchestration."""
from Api import preparation_observation as observation


def ensure_schema(connection) -> None:
    observation.ensure_schema(connection)
    # The frozen M6 QA package keeps its synthetic-only enqueue contract intact.
    # Product requests are enabled here as a separate adapter-owned migration.
    connection.execute("ALTER TABLE IF EXISTS m6_processing_requests DROP CONSTRAINT IF EXISTS m6_processing_requests_synthetic_confirmed_check")
    connection.execute("ALTER TABLE IF EXISTS m6_assessment_requests DROP CONSTRAINT IF EXISTS m6_assessment_requests_synthetic_confirmed_check")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_pipeline_runs(
        cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id), status TEXT NOT NULL,
        stage TEXT NOT NULL, error_code TEXT, latest_calculation_id UUID,
        latest_results_revision_id UUID, latest_report_id UUID,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_report_claims(
        cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id),
        token UUID NOT NULL, lease_until TIMESTAMPTZ NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_pipeline_revisions(
        id BIGSERIAL PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id), revision_no INTEGER NOT NULL,
        status TEXT NOT NULL, stage TEXT NOT NULL, error_code TEXT, calculation_id UUID,
        results_revision_id UUID, report_id UUID, contract_version TEXT NOT NULL,
        origin TEXT NOT NULL, created_by BIGINT REFERENCES users(id), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE(cycle_db_id,revision_no))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_processing_recoveries(
        id UUID PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, status TEXT NOT NULL,
        frozen_input_json JSONB NOT NULL, frozen_input_checksum TEXT NOT NULL,
        source_pipeline_revision_no INTEGER NOT NULL, mechanism_version TEXT NOT NULL,
        created_by BIGINT NOT NULL REFERENCES users(id), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, calculation_id UUID,
        results_revision_id UUID, report_id UUID, error_code TEXT,
        UNIQUE(created_by,idempotency_key))""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m10_processing_history_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M10 processing history is immutable'; END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m10_pipeline_revisions ON m10_pipeline_revisions")
    connection.execute("CREATE TRIGGER immutable_m10_pipeline_revisions BEFORE UPDATE OR DELETE ON m10_pipeline_revisions "
                       "FOR EACH ROW EXECUTE FUNCTION prevent_m10_processing_history_change()")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_finished_m10_recovery_change() RETURNS trigger AS $$
        BEGIN IF TG_OP='DELETE' OR OLD.status IN ('succeeded','failed') THEN
          RAISE EXCEPTION 'Finished M10 recovery is immutable'; END IF;
          IF NEW.cycle_db_id IS DISTINCT FROM OLD.cycle_db_id
             OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
             OR NEW.request_hash IS DISTINCT FROM OLD.request_hash
             OR NEW.frozen_input_json IS DISTINCT FROM OLD.frozen_input_json
             OR NEW.frozen_input_checksum IS DISTINCT FROM OLD.frozen_input_checksum
             OR NEW.source_pipeline_revision_no IS DISTINCT FROM OLD.source_pipeline_revision_no
             OR NEW.mechanism_version IS DISTINCT FROM OLD.mechanism_version
             OR NEW.created_by IS DISTINCT FROM OLD.created_by
             OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'M10 recovery frozen input is immutable'; END IF;
          RETURN NEW; END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m10_processing_recoveries ON m10_processing_recoveries")
    connection.execute("""CREATE TRIGGER immutable_m10_processing_recoveries BEFORE UPDATE OR DELETE
        ON m10_processing_recoveries FOR EACH ROW EXECUTE FUNCTION prevent_finished_m10_recovery_change()""")
