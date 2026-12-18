"""Immutable command receipts; current assignment state is a separate projection."""
from __future__ import annotations

import hashlib
import json

from Api import retired_assessment_operations


def command_request(*, assignment_ref, user_ids, role_profile_version_id=None,
                    assessment_configuration_id=None, situation_review_mode=None,
                    program_definition_id=None) -> dict:
    return {'assignment_ref': str(assignment_ref).strip(),
            'user_ids': sorted(set(int(value) for value in user_ids)),
            'role_profile_version_id': role_profile_version_id,
            'assessment_configuration_id': assessment_configuration_id,
            **({'program_definition_id': program_definition_id} if program_definition_id is not None else {}),
            **({'situation_review_mode': situation_review_mode} if situation_review_mode is not None else {})}


def situation_review_mode(connection, *, assignment_id: int) -> str:
    """Read the parameter of the command that actually created this assignment."""
    if not _results_available(connection):
        return "standard"
    row = connection.execute('''SELECT receipt.request_json->>'situation_review_mode' AS mode
        FROM organization_assessment_assignments assignment
        JOIN organization_assessment_source_bindings source
          ON source.assignment_id=assignment.id AND source.operation_id=assignment.operation_id
        JOIN organization_assessment_assignment_operation_results receipt
          ON receipt.organization_id=assignment.organization_id
         AND receipt.actor_user_id=source.assigned_by_user_id
         AND receipt.operation_id=assignment.operation_id
        WHERE assignment.id=%s AND receipt.result_json->'items' @>
            jsonb_build_array(jsonb_build_object('assignment_id',assignment.id,'status','assigned'))''',
        (assignment_id,)).fetchone()
    return row['mode'] if row and row['mode'] is not None else 'standard'


def _results_available(connection) -> bool:
    row = connection.execute(
        "SELECT to_regclass(current_schema()||'.organization_assessment_assignment_operation_results') AS relation"
    ).fetchone()
    return bool(row and row.get("relation"))


def fingerprint(request: dict, *, legacy=False) -> str:
    value = {key: val for key, val in request.items()
             if not legacy or key != 'assessment_configuration_id'}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def ensure_schema(connection) -> None:
    retired_assessment_operations.ensure_schema(connection)
    connection.execute('''CREATE TABLE IF NOT EXISTS organization_assessment_assignment_operation_results (
        organization_id BIGINT NOT NULL,
        actor_user_id BIGINT NOT NULL,
        operation_id TEXT NOT NULL,
        request_json JSONB NOT NULL,
        request_fingerprint TEXT NOT NULL,
        result_json JSONB NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        PRIMARY KEY(organization_id,actor_user_id,operation_id),
        FOREIGN KEY(organization_id,actor_user_id,operation_id)
          REFERENCES organization_assessment_assignment_operations(organization_id,actor_user_id,operation_id)
          ON DELETE RESTRICT
    )''')
    connection.execute('DROP TRIGGER IF EXISTS assignment_operation_result_immutable ON organization_assessment_assignment_operation_results')
    connection.execute('''CREATE TRIGGER assignment_operation_result_immutable
        BEFORE UPDATE OR DELETE ON organization_assessment_assignment_operation_results
        FOR EACH ROW EXECUTE FUNCTION prevent_assignment_source_binding_change()''')


def claim(connection, *, organization_id, actor_user_id, operation_id, request) -> bool:
    """Unique INSERT waits for a concurrent transaction; its effects commit together."""
    scope = (organization_id, actor_user_id, operation_id)
    _check_retired(connection, scope, request)
    # Keep the existing header hash readable by the previous application. The
    # immutable result stores the full request/hash, including the config selector.
    created = connection.execute('''INSERT INTO organization_assessment_assignment_operations
        (organization_id,actor_user_id,operation_id,request_fingerprint) VALUES(%s,%s,%s,%s)
        ON CONFLICT(organization_id,actor_user_id,operation_id) DO NOTHING RETURNING operation_id''',
        (*scope, fingerprint(request, legacy=True))).fetchone()
    # The insert can wait behind a concurrent schema transition. Recheck
    # before the caller can produce any business effects in this transaction.
    _check_retired(connection, scope, request)
    check_scope(connection, scope=scope, request=request)
    return created is not None


def check_scope(connection, *, scope, request) -> dict | None:
    receipt = connection.execute('''SELECT request_fingerprint FROM organization_assessment_assignment_operations
        WHERE organization_id=%s AND actor_user_id=%s AND operation_id=%s''', scope).fetchone()
    if receipt is not None and str(receipt['request_fingerprint']) not in {
            fingerprint(request), fingerprint(request, legacy=True)}:
        raise ValueError('ASSIGNMENT_OPERATION_SCOPE_MISMATCH')
    return dict(receipt) if receipt else None


def _check_retired(connection, scope, request):
    retired = retired_assessment_operations.read(connection, kind='assignment',
        organization_id=scope[0], actor_scope=scope[1], operation_id=scope[2])
    if retired is None:
        return
    legacy = retired['legacy_hash']
    if ((legacy and request.get('assessment_configuration_id') is not None)
            or fingerprint(request, legacy=legacy) != retired['request_fingerprint']):
        raise ValueError('ASSIGNMENT_OPERATION_SCOPE_MISMATCH')
    raise ValueError('ASSIGNMENT_OPERATION_RETIRED')


def read(connection, *, organization_id, actor_user_id, operation_id, request) -> dict | None:
    scope = (organization_id, actor_user_id, operation_id)
    _check_retired(connection, scope, request)
    receipt = check_scope(connection, scope=scope, request=request)
    if receipt is None:
        return None
    if _results_available(connection):
        saved = connection.execute('''SELECT request_json,result_json,request_fingerprint
            FROM organization_assessment_assignment_operation_results
            WHERE organization_id=%s AND actor_user_id=%s AND operation_id=%s''', scope).fetchone()
        if saved:
            if saved['request_json'] != request or saved['request_fingerprint'] != fingerprint(request):
                raise ValueError('ASSIGNMENT_OPERATION_SCOPE_MISMATCH')
            return dict(saved['result_json'])
    # Old receipts proved only the intent. Only assignments CREATED by this exact
    # operation prove a per-recipient success. Never infer failures or existing
    # assignments from today's memberships/active generation.
    rows = connection.execute('''SELECT recipient_user_id,id FROM organization_assessment_assignments
        WHERE organization_id=%s AND created_by_user_id=%s AND operation_id=%s
          AND request_fingerprint=ANY(%s) AND assignment_ref=%s AND recipient_user_id=ANY(%s)''',
        (*scope, [fingerprint(request), fingerprint(request, legacy=True)],
         request['assignment_ref'], request['user_ids'])).fetchall()
    proven = {int(row['recipient_user_id']): int(row['id']) for row in rows}
    # Legacy fingerprints never included an explicit configuration selector.
    if request.get('assessment_configuration_id') is not None:
        proven = {}
    return {'items': [dict(user_id=user_id, status='assigned', assignment_id=proven[user_id], error=None)
        if user_id in proven else dict(user_id=user_id, status='uncertain', assignment_id=None,
            reason_code='ASSIGNMENT_OPERATION_RESULT_UNKNOWN', error='Сохранённый исход операции не установлен.')
        for user_id in request['user_ids']]}


def save(connection, *, organization_id, actor_user_id, operation_id, request, result) -> None:
    connection.execute('''INSERT INTO organization_assessment_assignment_operation_results
        (organization_id,actor_user_id,operation_id,request_json,result_json,request_fingerprint)
        VALUES(%s,%s,%s,%s::jsonb,%s::jsonb,%s)''',
        (organization_id, actor_user_id, operation_id, json.dumps(request),
         json.dumps(result, ensure_ascii=False), fingerprint(request)))
