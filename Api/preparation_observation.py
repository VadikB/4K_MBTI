"""Хранение и идентификаторы действующей диагностики Assessment."""

import hashlib

from Api.config import settings


def delay_seconds():
    # Infrastructure UX setting, not methodology or worker timeout. Never later than 5min.
    return max(1, min(300, settings.preparation_delay_notice_seconds))


def ensure_schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS preparation_observations (
        id BIGSERIAL PRIMARY KEY, source TEXT NOT NULL, operation_id TEXT NOT NULL,
        attempt_token TEXT NOT NULL, kind TEXT NOT NULL, stage TEXT NOT NULL,
        started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), stage_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        heartbeat_at TIMESTAMPTZ, history_json JSONB NOT NULL DEFAULT '[]',
        delay_events TEXT[] NOT NULL DEFAULT '{}',
        scope_json JSONB NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'running', error_category TEXT,
        UNIQUE(source,operation_id,attempt_token))''')


def reference(source, operation_id):
    source = 'report' if source == 'recovery' else source
    return 'P4K-' + hashlib.sha256(f'{source}:{operation_id}'.encode()).hexdigest()[:24].upper()
