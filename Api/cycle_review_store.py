"""Private, additive storage for explicitly registered assessment runs."""

from __future__ import annotations

import gzip
import hashlib
import json
import tomllib
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from psycopg.types.json import Jsonb

from Api.platform_access import require_platform_permission


PERMISSION = "assessment.internal_run"


@lru_cache(maxsize=1)
def app_release() -> str:
    path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    return tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"]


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
    queue_exists = connection.execute(
        "SELECT to_regclass(current_schema()||'.internal_cycle_review_pending') AS relation"
    ).fetchone()["relation"]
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
    if not queue_exists:
        # A one-time upgrade catch-up for a terminal state saved by the previous writer.
        connection.execute("""INSERT INTO internal_cycle_review_pending(run_no,state_key)
            SELECT run_no,'upgrade' FROM internal_cycle_review_runs
            ON CONFLICT(run_no,state_key) DO NOTHING""")
    connection.execute("""INSERT INTO platform_permissions(code,description)
        VALUES(%s,'Регистрация и выгрузка собственных внутренних прогонов') ON CONFLICT(code) DO NOTHING""",
        (PERMISSION,))


def available(connection):
    return bool(connection.execute(
        "SELECT to_regclass(current_schema()||'.internal_cycle_review_runs') AS relation"
    ).fetchone()["relation"])


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8", errors="backslashreplace",
    )


def pack(body: bytes) -> bytes:
    return gzip.compress(body, compresslevel=5, mtime=0)


def unpack(body: bytes) -> bytes:
    return gzip.decompress(bytes(body))


def put(connection, run_no: str, value) -> str:
    return put_bytes(connection, run_no, encoded(value))


def put_bytes(connection, run_no: str, body: bytes) -> str:
    key = digest(body)
    connection.execute("""INSERT INTO internal_cycle_review_content(run_no,sha256,body)
        VALUES(%s,%s,%s) ON CONFLICT(run_no,sha256) DO NOTHING""", (run_no, key, pack(body)))
    return key


def append(connection, run_no: str, kind: str, scope: dict, body) -> int:
    key = put(connection, run_no, body)
    return connection.execute("""INSERT INTO internal_cycle_review_events(run_no,kind,scope,body_sha256)
        VALUES(%s,%s,%s,%s) RETURNING id""", (run_no, kind, Jsonb(scope), key)).fetchone()["id"]


def messages_for(connection, run_no: str, events: list) -> dict:
    keys = sorted({item["content_sha256"] for event in events
                   for item in event["scope"].get("messages", ()) if "content_sha256" in item})
    if not keys:
        return {}
    rows = connection.execute("""SELECT sha256,body FROM internal_cycle_review_content
        WHERE run_no=%s AND sha256=ANY(%s)""", (run_no, keys)).fetchall()
    return {row["sha256"]: json.loads(unpack(row["body"])) for row in rows}


def read_events(connection, run_no: str, *, through=None) -> list:
    rows = connection.execute("""SELECT e.id,e.kind,e.scope,e.recorded_at,e.body_sha256,c.body
        FROM internal_cycle_review_events e JOIN internal_cycle_review_content c
          ON c.run_no=e.run_no AND c.sha256=e.body_sha256
        WHERE e.run_no=%s AND (%s::bigint IS NULL OR e.id<=%s)
        ORDER BY e.id""", (run_no, through, through)).fetchall()
    for row in rows:
        row["body"] = json.loads(unpack(row["body"]))
    return rows


def for_assignment(connection, assignment_id, *, user_id=None, cycle_id=None):
    if assignment_id is None or not available(connection):
        return None
    row = connection.execute("""SELECT r.run_no,r.cycle_id
        FROM internal_cycle_review_runs r
        JOIN organization_assessment_assignments a ON a.id=r.assignment_id
        WHERE r.assignment_id=%s AND (%s::bigint IS NULL OR a.recipient_user_id=%s)
          AND (%s::uuid IS NULL OR r.cycle_id=%s)""",
        (assignment_id, user_id, user_id, cycle_id, cycle_id)).fetchone()
    return row


def for_cycle(connection, cycle_db_id):
    if cycle_db_id is None or not available(connection):
        return None
    return connection.execute("""SELECT r.run_no,c.cycle_id FROM m5_cycles c
        JOIN internal_cycle_review_runs r ON r.cycle_id=c.cycle_id AND r.assignment_id=c.assignment_id
        WHERE c.id=%s""", (cycle_db_id,)).fetchone()


def for_situation(connection, as_db_id):
    if not available(connection):
        return None
    return connection.execute("""SELECT r.run_no,c.cycle_id,s.assessment_situation_id,
        cver.case_id,cver.case_version,s.snapshot_checksum
        FROM m5_assessment_situations s
        JOIN m5_cycles c ON c.id=s.cycle_db_id
        JOIN internal_cycle_review_runs r ON r.cycle_id=c.cycle_id AND r.assignment_id=c.assignment_id
        JOIN m5_case_versions cver ON cver.id=s.case_version_id
        WHERE s.id=%s""", (as_db_id,)).fetchone()


def bind_cycle(connection, *, assignment_id, cycle_id) -> None:
    if assignment_id is not None and available(connection):
        connection.execute("""UPDATE internal_cycle_review_runs SET cycle_id=%s
            WHERE assignment_id=%s AND cycle_id IS NULL""", (cycle_id, assignment_id))


def register(connection, actor, *, assignment_id: int, documents: list, release: str):
    require_platform_permission(connection, actor, PERMISSION, global_only=True)
    assignment = connection.execute("""SELECT id,organization_id,recipient_user_id,assignment_ref
        FROM organization_assessment_assignments WHERE id=%s AND status='active'
          AND revoked_at IS NULL AND recipient_user_id IS NOT NULL FOR UPDATE""", (assignment_id,)).fetchone()
    if not assignment:
        raise ValueError("INTERNAL_RUN_ASSIGNMENT_UNAVAILABLE")
    existing = connection.execute("""SELECT * FROM internal_cycle_review_runs
        WHERE assignment_id=%s""", (assignment_id,)).fetchone()
    if existing:
        if existing["owner_user_id"] != actor.id:
            raise PermissionError("INTERNAL_RUN_UNAVAILABLE")
        saved = read_events(connection, existing["run_no"])[0]["body"]
        if saved["documents"] != documents:
            raise ValueError("INTERNAL_RUN_DOCUMENTS_CHANGED")
        return existing
    if connection.execute("""SELECT 1 FROM m5_cycles WHERE assignment_id=%s
        UNION ALL SELECT 1 FROM product_cycle_preparation_operations WHERE request_json->>'assignment_id'=%s
        LIMIT 1""", (assignment_id, str(assignment_id))).fetchone():
        raise ValueError("INTERNAL_RUN_MARK_BEFORE_PREPARATION")

    from Api.assessment_assignment_operations import situation_review_mode
    from Api.m5_situation_review_policy import rule

    run_no = "P4K-RUN-" + uuid4().hex.upper()
    run = connection.execute("""INSERT INTO internal_cycle_review_runs(run_no,assignment_id,owner_user_id)
        VALUES(%s,%s,%s) RETURNING *""", (run_no, assignment_id, actor.id)).fetchone()
    binding = connection.execute("""SELECT b.id,b.operation_id,b.questionnaire_revision_id,
        b.assessment_configuration_id,b.role_profile_version_id,q.assignment_ref,
        q.template_variant,q.template_version,q.answers_json,q.briefing_json,q.raw_source_text,q.source_checksum
        FROM organization_assessment_source_bindings b
        JOIN questionnaire_response_revisions q ON q.id=b.questionnaire_revision_id
        WHERE b.assignment_id=%s ORDER BY b.id DESC LIMIT 1""", (assignment_id,)).fetchone()
    append(connection, run_no, "registration", {}, {
        "assignment": assignment, "documents": documents, "binding": binding,
        "review_rule": rule(situation_review_mode(connection, assignment_id=assignment_id)),
        "release": release,
    })
    return run


def authorized_run(connection, actor, run_no: str):
    require_platform_permission(connection, actor, PERMISSION, global_only=True)
    run = connection.execute("""SELECT * FROM internal_cycle_review_runs
        WHERE run_no=%s AND owner_user_id=%s""", (run_no, actor.id)).fetchone()
    if not run:
        raise PermissionError("INTERNAL_RUN_UNAVAILABLE")
    return run
