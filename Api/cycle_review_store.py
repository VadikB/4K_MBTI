"""Хранение и контрольная сумма материалов внутренних прогонов."""

import hashlib


PERMISSION = "assessment.internal_run"


def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS internal_cycle_review_runs (
        run_no TEXT PRIMARY KEY,
        assignment_id BIGINT NOT NULL UNIQUE REFERENCES organization_assessment_assignments(id) ON DELETE CASCADE,
        owner_user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
        cycle_id UUID UNIQUE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS internal_cycle_review_content (
        run_no TEXT NOT NULL REFERENCES internal_cycle_review_runs(run_no) ON DELETE CASCADE,
        sha256 TEXT NOT NULL,
        body BYTEA NOT NULL,
        PRIMARY KEY (run_no, sha256)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS internal_cycle_review_events (
        id BIGSERIAL PRIMARY KEY,
        run_no TEXT NOT NULL,
        kind TEXT NOT NULL,
        scope JSONB NOT NULL,
        body_sha256 TEXT NOT NULL,
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        FOREIGN KEY (run_no, body_sha256) REFERENCES internal_cycle_review_content(run_no, sha256) ON DELETE CASCADE
    )""")
    connection.execute("""CREATE INDEX IF NOT EXISTS internal_cycle_review_events_by_run
        ON internal_cycle_review_events (run_no, id)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS internal_cycle_review_files (
        run_no TEXT NOT NULL,
        version INTEGER NOT NULL,
        template_version TEXT NOT NULL,
        state_key TEXT NOT NULL,
        snapshot_sha256 TEXT NOT NULL,
        html BYTEA NOT NULL,
        html_sha256 TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (run_no, version),
        UNIQUE (run_no, state_key, snapshot_sha256),
        FOREIGN KEY (run_no, snapshot_sha256) REFERENCES internal_cycle_review_content(run_no, sha256) ON DELETE CASCADE
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS internal_cycle_review_pending (
        id BIGSERIAL PRIMARY KEY,
        run_no TEXT NOT NULL REFERENCES internal_cycle_review_runs(run_no) ON DELETE CASCADE,
        state_key TEXT NOT NULL,
        state JSONB,
        snapshot_sha256 TEXT,
        event_through BIGINT,
        UNIQUE (run_no, state_key),
        FOREIGN KEY (run_no, snapshot_sha256) REFERENCES internal_cycle_review_content(run_no, sha256)
    )""")
    connection.execute("""INSERT INTO platform_permissions(code,description)
        VALUES(%s,'Регистрация и выгрузка собственных внутренних прогонов') ON CONFLICT(code) DO NOTHING""",
        (PERMISSION,))


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()
