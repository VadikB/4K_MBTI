"""Minimal replay protection for operation scopes retired by LEGACY-04."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Operation:
    kind: str
    organization_id: int
    actor_scope: int
    operation_id: str
    request_fingerprint: str
    legacy_hash: bool = False


def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS retired_assessment_operations (
        kind TEXT NOT NULL CHECK (kind IN ('assignment','connection','cancellation')),
        organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
        actor_scope BIGINT NOT NULL CHECK (
            (kind='connection' AND actor_scope=0) OR (kind IN ('assignment','cancellation') AND actor_scope>0)),
        operation_id TEXT NOT NULL,
        request_fingerprint TEXT NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
        legacy_hash BOOLEAN NOT NULL CHECK (NOT legacy_hash OR kind='assignment'),
        PRIMARY KEY(kind,organization_id,actor_scope,operation_id)
    )""")


def read(connection, *, kind, organization_id, actor_scope, operation_id):
    # The existing lightweight caller fixtures and pre-transition schemas may
    # lack this v2 ledger. The runtime startup validates the target contract.
    available = connection.execute("SELECT to_regclass(current_schema()||'.retired_assessment_operations') AS relation").fetchone()
    if not available or not available['relation']:
        return None
    return connection.execute("""SELECT request_fingerprint,legacy_hash FROM retired_assessment_operations
        WHERE (kind,organization_id,actor_scope,operation_id)=(%s,%s,%s,%s)""",
        (kind, organization_id, actor_scope, operation_id)).fetchone()


def record(connection, operation):
    scope = (operation.kind, operation.organization_id, operation.actor_scope, operation.operation_id)
    connection.execute("""INSERT INTO retired_assessment_operations
        (kind,organization_id,actor_scope,operation_id,request_fingerprint,legacy_hash)
        VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (*scope, operation.request_fingerprint, operation.legacy_hash))
    stored = connection.execute("""SELECT request_fingerprint,legacy_hash FROM retired_assessment_operations
        WHERE (kind,organization_id,actor_scope,operation_id)=(%s,%s,%s,%s)""", scope).fetchone()
    if not stored or (stored['request_fingerprint'], stored['legacy_hash']) != (
            operation.request_fingerprint, operation.legacy_hash):
        raise ValueError('LEGACY04_AC8_RETIRED_OPERATION_CONFLICT')
