"""Addressed removal of historical assignment and connection rows during LEGACY-04."""

import gzip
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256

from psycopg import sql
from psycopg.types.json import Jsonb

from Api import assessment_assignment_operations, assessment_programs, retired_assessment_operations
from Api.assessment_assignment_cancellation import _fingerprint as cancellation_fingerprint
from Api.pilot_plan_admission import CONTRACT, validate_program


_ASSIGNMENTS = "organization_assessment_assignments"
_CONNECTIONS = "organization_assessment_program_connections"
_BINDINGS = "organization_assessment_source_bindings"
_CYCLES = "m5_cycles"
_DETAIL_TABLES = frozenset({
    'organization_assessment_assignment_audit', 'organization_assessment_cancellation_operations',
    'participant_acquaintance_confirmations', 'participant_acquaintance_states',
    'participant_acquaintance_scope_states',
})

# Lock all the sources used to prove membership, including the JSON references
# without foreign keys. The coordinator also fences old workers and processes.
_EVIDENCE_TABLES = frozenset({
    _ASSIGNMENTS, _CONNECTIONS, _BINDINGS, _CYCLES,
    "assessments", "assessment_configurations", "assessment_personalized_profiles",
    "assessment_program_definitions", "assessment_program_allowed_roles", "assessment_problem_outbox",
    "internal_cycle_review_runs", "internal_cycle_review_content", "internal_cycle_review_events",
    "internal_cycle_review_files", "internal_cycle_review_pending", "organization_assessment_assignment_audit",
    "organization_assessment_assignment_operations", "organization_assessment_assignment_operation_results",
    "organization_assessment_cancellation_operations", "organization_invitations", "users",
    "participant_acquaintance_confirmations", "participant_acquaintance_scope_states",
    "participant_acquaintance_states", "participant_data_issue_reports", "preparation_observations",
    "questionnaire_response_revisions",
})
_LEGACY_SPECIALIST_EVIDENCE = frozenset({
    "product_cycle_preparation_operations", "m7_cycle_plans", "m7_plan_request_keys",
})
_TELEGRAM = frozenset({"external_educational_contexts", "educational_channel_operations",
                       "telegram_assessment_subjects"})
_TARGET_FOREIGN_KEYS = {
    (_ASSIGNMENTS, _CYCLES, ("assignment_id",), ("id",), "r"),
    (_ASSIGNMENTS, "assessments", ("assignment_id",), ("id",), "r"),
    (_ASSIGNMENTS, _BINDINGS, ("assignment_id",), ("id",), "r"),
    (_ASSIGNMENTS, "organization_assessment_assignment_audit", ("assignment_id",), ("id",), "r"),
    (_ASSIGNMENTS, "organization_assessment_cancellation_operations", ("assignment_id",), ("id",), "r"),
    (_ASSIGNMENTS, "internal_cycle_review_runs", ("assignment_id",), ("id",), "c"),
    (_ASSIGNMENTS, "external_educational_contexts", ("assessment_assignment_id",), ("id",), "a"),
}
_SOURCE_FIELDS = {"methodology_version_id", "scenario_version_id", "prompt_bundle_checksum"}
_BINDING_TRIGGER = "assignment_source_binding_immutable"
_ISSUING_TABLES = {
    'organization_assessment_assignment_operation_results': 'assignment_operation_result_immutable',
    'organization_assessment_assignment_operations': 'assignment_operation_immutable',
}
_HASH = re.compile('[0-9a-f]{64}')


class CleanupBlocked(ValueError):
    pass


@dataclass(frozen=True)
class HistoricalAssignment:
    id: int
    organization_id: int
    recipient_user_id: int
    assignment_ref: str
    operation_id: str
    request_fingerprint: str
    binding_ids: tuple[int, ...]
    profile_ids: tuple[int, ...]
    status: str
    revoked_at: datetime | None
    audit_ids: tuple[int, ...]
    cancellations: tuple[retired_assessment_operations.Operation, ...]
    confirmation_ids: tuple[int, ...]
    acquaintance_user_ids: tuple[int, ...]
    acquaintance_scopes: tuple[tuple, ...]
    operations: tuple[retired_assessment_operations.Operation, ...]
    issuing_receipt: tuple[int, int, str] | None = None


@dataclass(frozen=True)
class HistoricalConnection:
    id: int
    organization_id: int
    program_definition_id: int
    definition_checksum: str
    operation_id: str
    request_fingerprint: str


@dataclass(frozen=True)
class RowOwnership:
    current: tuple[int, ...] = ()
    retained: tuple[int, ...] = ()
    unknown: tuple[tuple[int, str], ...] = ()

    def report(self, deleting):
        return {
            "rows": len(deleting) + len(self.current) + len(self.retained) + len(self.unknown),
            "delete_keys": [[pk] for (pk,) in deleting],
            "keep_keys": [[pk] for pk in self.current],
            "retained_keys": [[pk] for pk in self.retained],
            "unknown_keys": [[pk] for pk, _ in self.unknown],
            "unknown_reasons": [{"key": [pk], "reason": reason} for pk, reason in self.unknown],
        }


@dataclass(frozen=True)
class CleanupPlan:
    transaction_id: str | None
    assignments: tuple[HistoricalAssignment, ...]
    connections: tuple[HistoricalConnection, ...]
    assignment_ownership: RowOwnership = RowOwnership()
    connection_ownership: RowOwnership = RowOwnership()

    @property
    def issues(self):
        return tuple(reason for _, reason in self.assignment_ownership.unknown + self.connection_ownership.unknown)

    def ownership(self):
        deleting = self.deletions()
        return {
            _ASSIGNMENTS: self.assignment_ownership.report(deleting[_ASSIGNMENTS]),
            _CONNECTIONS: self.connection_ownership.report(deleting[_CONNECTIONS]),
        }

    @property
    def operations(self):
        return tuple(sorted({
            operation for item in self.assignments for operation in (*item.operations, *item.cancellations)
        } | {
            retired_assessment_operations.Operation('connection', item.organization_id, 0,
                                                    item.operation_id, item.request_fingerprint)
            for item in self.connections
        }, key=lambda item: (item.kind, item.organization_id, item.actor_scope, item.operation_id,
                             item.request_fingerprint, item.legacy_hash)))

    def deletions(self):
        return {
            _ASSIGNMENTS: tuple((item.id,) for item in self.assignments),
            _CONNECTIONS: tuple((item.id,) for item in self.connections),
            _BINDINGS: tuple((pk,) for item in self.assignments for pk in item.binding_ids),
            **{name: tuple(item.issuing_receipt for item in self.assignments if item.issuing_receipt)
               for name in _ISSUING_TABLES},
            'organization_assessment_assignment_audit': tuple(
                (pk,) for item in self.assignments for pk in item.audit_ids),
            'organization_assessment_cancellation_operations': tuple(
                (op.organization_id, op.actor_scope, op.operation_id)
                for item in self.assignments for op in item.cancellations),
            'participant_acquaintance_confirmations': tuple(
                (pk,) for item in self.assignments for pk in item.confirmation_ids),
            'participant_acquaintance_states': tuple(
                (pk,) for item in self.assignments for pk in item.acquaintance_user_ids),
            'participant_acquaintance_scope_states': tuple(
                pk for item in self.assignments for pk in item.acquaintance_scopes),
        }


def _reference_exists(connection, query, params):
    return connection.execute(query, params).fetchone() is not None


def _check_foreign_keys(connection, *, expect_cycles):
    references = connection.execute("""
        SELECT parent.relname AS parent, child.relname AS child, ns.nspname AS child_schema,
               ARRAY(SELECT a.attname FROM unnest(fk.conkey) WITH ORDINALITY AS k(num, pos)
                     JOIN pg_attribute a ON a.attrelid=fk.conrelid AND a.attnum=k.num ORDER BY k.pos) AS columns,
               ARRAY(SELECT a.attname FROM unnest(fk.confkey) WITH ORDINALITY AS k(num, pos)
                     JOIN pg_attribute a ON a.attrelid=fk.confrelid AND a.attnum=k.num ORDER BY k.pos) AS targets,
               fk.convalidated, fk.confdeltype
        FROM pg_constraint fk
        JOIN pg_class parent ON parent.oid=fk.confrelid
        JOIN pg_class child ON child.oid=fk.conrelid
        JOIN pg_namespace ns ON ns.oid=child.relnamespace
        WHERE fk.contype='f' AND fk.confrelid=ANY(%s::regclass[])
        """, ([f"public.{name}" for name in sorted({_ASSIGNMENTS, _CONNECTIONS, _BINDINGS} | _DETAIL_TABLES)],)).fetchall()
    known = _TARGET_FOREIGN_KEYS - (set() if expect_cycles else {(_ASSIGNMENTS, _CYCLES, ("assignment_id",), ("id",), "r")})
    for row in references:
        signature = (row["parent"], row["child"], tuple(row["columns"]), tuple(row["targets"]), row["confdeltype"])
        if row["child_schema"] != "public" or not row["convalidated"] or signature not in known:
            raise CleanupBlocked("LEGACY04_AC8_UNEXPECTED_FOREIGN_KEY")
    if expect_cycles and not any(row["child"] == _CYCLES for row in references):
        raise CleanupBlocked("LEGACY04_AC8_MISSING_CYCLE_PROVENANCE_FK")


def _lock_evidence(connection, lock):
    if lock:
        connection.execute("SET LOCAL lock_timeout = '2s'")
        connection.execute("SET LOCAL statement_timeout = '20s'")
        connection.execute("SELECT pg_advisory_xact_lock(8044001)")
    available = {row["name"] for row in connection.execute("""
        SELECT name FROM unnest(%s::text[]) names(name)
        WHERE to_regclass('public.' || name) IS NOT NULL
        """, (sorted(_EVIDENCE_TABLES | _TELEGRAM | _LEGACY_SPECIALIST_EVIDENCE),)).fetchall()}
    telegram = _TELEGRAM & available
    if not _EVIDENCE_TABLES <= available or telegram not in (frozenset(), _TELEGRAM):
        raise CleanupBlocked("LEGACY04_AC8_INCOMPLETE_SOURCE_SCHEMA")
    if lock:
        connection.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(sql.SQL(", ").join(
            sql.Identifier("public", name) for name in sorted(available)
        )))
    return bool(telegram)


def _assert_legacy_cycles(connection, assignment):
    cycles = connection.execute("""
        SELECT c.id AS cycle_db_id, c.cycle_id, c.owner_user_id, c.organization_id, c.usage_scope, c.profile_ref_json,
               c.created_at AT TIME ZONE 'UTC' AS created_at,
               p.id AS profile_id, p.user_id AS profile_owner, p.organization_id AS profile_organization,
               p.checksum AS profile_checksum, p.assessment_configuration_id, p.role_profile_version_id
        FROM public.m5_cycles c
        LEFT JOIN public.assessment_personalized_profiles p ON p.id=c.personalized_profile_id
        WHERE c.assignment_id=%s ORDER BY c.id
        """, (assignment["id"],)).fetchall()
    owner_scope = (assignment["recipient_user_id"], assignment["organization_id"])
    for cycle in cycles:
        ref = cycle["profile_ref_json"]
        # Match the saved reference emitted by the old M5 Cycle writer.
        expected_profile = f'assessment_personalized_profiles:{cycle["profile_id"]}'
        if (cycle["usage_scope"] != "assessment"
                or (cycle["owner_user_id"], cycle["organization_id"]) != owner_scope
                or (cycle["profile_owner"], cycle["profile_organization"]) != owner_scope
                or not isinstance(ref, dict) or ref.get("id") != expected_profile or ref.get("version") != "1"
                or not cycle["profile_checksum"] or ref.get("checksum") != cycle["profile_checksum"]):
            raise CleanupBlocked("LEGACY04_AC8_LEGACY_CYCLE_SCOPE_MISMATCH")
    if not cycles:
        raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_ASSIGNMENT")
    return cycles


def _protected_assignment(connection, assignment, telegram, retired_review_runs, retired_observation_ids):
    pk = assignment["id"]
    if telegram and _reference_exists(connection, """
        SELECT 1 FROM public.external_educational_contexts
        WHERE assessment_assignment_id=%s OR
              (organization_id, recipient_user_id, runtime_assignment_ref)=(%s,%s,%s)
        LIMIT 1
        """, (pk, assignment["organization_id"], assignment["recipient_user_id"], assignment["assignment_ref"])):
        return True
    return _reference_exists(connection, """
        SELECT 1 FROM public.internal_cycle_review_runs WHERE assignment_id=%(id)s
            AND run_no<>ALL(%(retired_review_runs)s::text[])
        UNION ALL SELECT 1 FROM public.participant_data_issue_reports WHERE assignment_id=%(id)s
        UNION ALL SELECT 1 FROM public.assessment_problem_outbox WHERE payload->>'assignment_id'=%(id)s::text
        UNION ALL SELECT 1 FROM public.preparation_observations WHERE scope_json->>'assignment_id'=%(id)s::text
            AND id<>ALL(%(retired_observation_ids)s::bigint[])
        UNION ALL SELECT 1 FROM public.organization_invitations i JOIN public.users u ON u.id=%(recipient_user_id)s
            WHERE i.organization_id=%(organization_id)s AND i.assignment_ref=%(assignment_ref)s
              AND lower(i.recipient_email)=lower(u.email) AND i.revoked_at IS NULL AND i.used_at IS NULL
        LIMIT 1
        """, {**assignment, "retired_review_runs": retired_review_runs,
              "retired_observation_ids": retired_observation_ids})


def _assignment_operations(connection, assignment, *, exclusive=False):
    org, actor, operation_id = (assignment["organization_id"], assignment["created_by_user_id"],
                                assignment["operation_id"])
    original_hash = assignment["request_fingerprint"]
    if not actor or not operation_id or not _HASH.fullmatch(original_hash):
        raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_ISSUING_OPERATION")
    receipt_rows = connection.execute("""
        SELECT h.organization_id, h.actor_user_id, h.operation_id, h.request_fingerprint AS header_hash,
               r.request_json, r.request_fingerprint, r.result_json
        FROM public.organization_assessment_assignment_operations h
        LEFT JOIN public.organization_assessment_assignment_operation_results r
            USING (organization_id,actor_user_id,operation_id)
        WHERE (h.organization_id,h.actor_user_id,h.operation_id)=(%s,%s,%s) OR
              r.result_json->'items' @> jsonb_build_array(jsonb_build_object('assignment_id', %s::bigint))
        ORDER BY h.organization_id,h.actor_user_id,h.operation_id
        """, (org, actor, operation_id, assignment["id"])).fetchall()
    if exclusive and (len(receipt_rows) != 1 or _reference_exists(connection, """
        SELECT 1 FROM public.organization_assessment_assignments
        WHERE (organization_id,created_by_user_id,operation_id)=(%s,%s,%s) AND id<>%s
        """, (org, actor, operation_id, assignment['id']))):
        raise CleanupBlocked("LEGACY04_AC8_ISSUING_RECEIPT_SHARED_OR_MISSING")
    operations = []
    original_known = False
    for row in receipt_rows:
        original = (row["organization_id"], row["actor_user_id"], row["operation_id"]) == (org, actor, operation_id)
        if original:
            original_known = True
        request = row["request_json"]
        if exclusive and (not original or not isinstance(request, dict)
                or request.get('user_ids') != [assignment['recipient_user_id']]
                or not isinstance(result := row['result_json'], dict)
                or not isinstance(result.get('items'), list) or len(result['items']) != 1):
            raise CleanupBlocked("LEGACY04_AC8_ISSUING_RECEIPT_SHARED_OR_MISSING")
        if request is None:
            if not original or row["header_hash"] != original_hash:
                raise CleanupBlocked("LEGACY04_AC8_ISSUING_RECEIPT_MISMATCH")
            operations.append(retired_assessment_operations.Operation('assignment', org, actor, operation_id,
                                                                     original_hash, True))
            continue
        result = row["result_json"]
        items = result.get("items") if isinstance(result, dict) else None
        if not isinstance(request, dict) or not isinstance(items, list):
            raise CleanupBlocked("LEGACY04_AC8_ISSUING_RECEIPT_MISMATCH")
        try:
            expected_request = assessment_assignment_operations.command_request(**request)
        except (KeyError, TypeError, ValueError) as error:
            raise CleanupBlocked("LEGACY04_AC8_ISSUING_RECEIPT_MISMATCH") from error
        legacy = 'assessment_configuration_id' not in request
        if legacy:
            expected_request.pop('assessment_configuration_id')
        expected_hash = assessment_assignment_operations.fingerprint(request)
        legacy_fingerprint = assessment_assignment_operations.fingerprint(request, legacy=True)
        references = [item for item in items if isinstance(item, dict) and item.get("assignment_id") == assignment["id"]]
        if (row["organization_id"] != org or request != expected_request
                or request["assignment_ref"] != assignment["assignment_ref"]
                or assignment["recipient_user_id"] not in request["user_ids"]
                or row["request_fingerprint"] != expected_hash
                or row["header_hash"] not in {expected_hash, legacy_fingerprint}
                or (original and original_hash not in {expected_hash, legacy_fingerprint})
                or len(references) != 1
                or references[0].get("user_id") != assignment["recipient_user_id"]
                or (original and references[0].get("status") != 'assigned')
                or (not original and references[0].get("status") not in {'already_assigned', 'not_assigned', 'blocked'})):
            raise CleanupBlocked("LEGACY04_AC8_ISSUING_RECEIPT_MISMATCH")
        operations.append(retired_assessment_operations.Operation('assignment', org, row["actor_user_id"],
                                                                 row["operation_id"], expected_hash, legacy))
    if not original_known:
        operations.append(retired_assessment_operations.Operation('assignment', org, actor, operation_id,
                                                                 original_hash, True))
    return tuple(operations)


def _historical_revocation(connection, assignment):
    audit = connection.execute("""
        SELECT id,organization_id,recipient_user_id,actor_user_id,operation_id,previous_status,new_status,created_at
        FROM public.organization_assessment_assignment_audit WHERE assignment_id=%s ORDER BY id
        """, (assignment["id"],)).fetchall()
    receipts = connection.execute("""
        SELECT organization_id,actor_user_id,operation_id,request_fingerprint,result_status,cancelled_at
        FROM public.organization_assessment_cancellation_operations WHERE assignment_id=%s
        ORDER BY actor_user_id,operation_id
        """, (assignment["id"],)).fetchall()
    if assignment['status'] == 'active' and not audit and not receipts:
        return (), ()
    org = assignment['organization_id']
    if (assignment['status'] != 'revoked' or assignment['revoked_at'] is None or len(audit) != 1
            or any((row['organization_id'], row['recipient_user_id'], row['previous_status'], row['new_status'],
                    row['created_at']) != (org, assignment['recipient_user_id'], 'active', 'revoked',
                                            assignment['revoked_at']) for row in audit)):
        raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_AUDIT_UNKNOWN")
    expected_hash = cancellation_fingerprint(org, assignment['id'])
    if (not any((row['actor_user_id'], row['operation_id']) == (audit[0]['actor_user_id'], audit[0]['operation_id'])
                for row in receipts)
            or any((row['organization_id'], row['request_fingerprint'], row['result_status'], row['cancelled_at'])
                   != (org, expected_hash, 'revoked', assignment['revoked_at']) for row in receipts)):
        raise CleanupBlocked("LEGACY04_AC8_CANCELLATION_RECEIPT_UNKNOWN")
    return (audit[0]['id'],), tuple(
        retired_assessment_operations.Operation('cancellation', org, row['actor_user_id'],
                                                row['operation_id'], expected_hash) for row in receipts)


def _utc_datetime(value):
    if hasattr(value, 'tzinfo'):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str):
        try:
            return _utc_datetime(datetime.fromisoformat(value))
        except ValueError:
            pass
    raise CleanupBlocked("LEGACY04_AC8_ACQUAINTANCE_TIME_UNKNOWN")


def _historical_acquaintance(connection, assignment, bindings, profiles, boundary):
    from Api.acquaintance import _checksum

    user, org, ref, qid = (assignment['recipient_user_id'], assignment['organization_id'],
                          assignment['assignment_ref'], assignment['questionnaire_revision_id'])
    scope = (user, org, ref, qid)
    confirmations = connection.execute("""
        SELECT id,user_id,organization_id,assignment_ref,questionnaire_revision_id,answers_json,answers_checksum,
               personalized_profile_id, confirmed_at
        FROM public.participant_acquaintance_confirmations
        WHERE answers_json->>'assignment_id'=%s::text OR
              (user_id,organization_id,assignment_ref)=(%s,%s,%s) AND questionnaire_revision_id IS NOT DISTINCT FROM %s
        ORDER BY id
        """, (assignment['id'], *scope)).fetchall()
    active = connection.execute("""
        SELECT to_jsonb(s) AS state FROM public.participant_acquaintance_states s
        WHERE (user_id,organization_id,assignment_ref)=(%s,%s,%s) AND questionnaire_revision_id IS NOT DISTINCT FROM %s
        """, scope).fetchall()
    saved = connection.execute("""
        SELECT questionnaire_revision_key, state_json AS state FROM public.participant_acquaintance_scope_states
        WHERE (user_id,organization_id,assignment_ref,questionnaire_revision_key)=(%s,%s,%s,%s)
        """, (user, org, ref, qid or 0)).fetchall()
    if not (confirmations or active or saved):
        return (), (), ()
    start = _utc_datetime(assignment['created_at'])
    if bindings:
        start = max(start, min(_utc_datetime(row['created_at']) for row in bindings))
    other_generations = connection.execute("""
        SELECT id,created_at FROM public.organization_assessment_assignments
        WHERE (recipient_user_id,organization_id,assignment_ref)=(%s,%s,%s)
            AND questionnaire_revision_id IS NOT DISTINCT FROM %s AND id<>%s
        """, (*scope, assignment['id'])).fetchall()
    if _reference_exists(connection, """
        SELECT 1 FROM public.assessments WHERE profile_id=ANY(%s::bigint[])
            OR plan_json#>>'{profile,id}'=ANY(%s::text[]) LIMIT 1
        """, (sorted(profiles), [name for pk in sorted(profiles)
                                 for name in (str(pk), f'assessment_personalized_profiles:{pk}')] )):
        raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_HAS_PROTECTED_DEPENDENCY")
    for row in confirmations:
        answers = row['answers_json']
        confirmed = _utc_datetime(row['confirmed_at'])
        if ((row['user_id'], row['organization_id'], row['assignment_ref'], row['questionnaire_revision_id']) != scope
                or not isinstance(answers, dict) or answers.get('assignment_id') not in (None, assignment['id'])
                or row['answers_checksum'] != _checksum(answers) or row['personalized_profile_id'] not in profiles
                or not start <= confirmed <= boundary
                or (answers.get('assignment_id') is None and any(start <= _utc_datetime(other['created_at']) <= confirmed
                                                               for other in other_generations))):
            raise CleanupBlocked("LEGACY04_AC8_ACQUAINTANCE_OWNERSHIP_UNKNOWN")
    for row in active + saved:
        state = row['state']
        if (not isinstance(state, dict) or other_generations or not confirmations
                or tuple(state.get(key) for key in ('user_id','organization_id','assignment_ref','questionnaire_revision_id')) != scope
                or state.get('status') not in ('answers_confirmed','completed')
                or not start <= _utc_datetime(state.get('answers_confirmed_at')) <= boundary
                or _utc_datetime(state.get('updated_at')) > boundary):
            raise CleanupBlocked("LEGACY04_AC8_ACQUAINTANCE_OWNERSHIP_UNKNOWN")
    return (tuple(row['id'] for row in confirmations), (user,) if active else (),
            tuple((user, org, ref, row['questionnaire_revision_key']) for row in saved))


def _has_execution_reference(value):
    if isinstance(value, dict):
        keys = {'cycle_id', 'cycle_db_id', 'session_id', 'session_db_id', 'assessment_id',
                'assessment_situation_id', 'assessment_situation_db_id'}
        return any((key in keys and item is not None) or _has_execution_reference(item)
                   for key, item in value.items())
    return isinstance(value, list) and any(map(_has_execution_reference, value))


def _checked_review_bytes(compressed, digest):
    value = gzip.decompress(bytes(compressed))
    if sha256(value).hexdigest() != digest:
        raise CleanupBlocked('LEGACY04_AC8_REVIEW_CHECKSUM_MISMATCH')
    return value


def _proven_review(connection, assignment, binding, *, cycle_id=None):
    run = connection.execute("""
        SELECT run_no,owner_user_id,cycle_id FROM public.internal_cycle_review_runs WHERE assignment_id=%s
        """, (assignment['id'],)).fetchone()
    if not run:
        return None
    if run['cycle_id'] != cycle_id or run['owner_user_id'] != assignment['created_by_user_id']:
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_REVIEW')
    key = (run['run_no'],)
    content = {r['sha256']: _checked_review_bytes(r['body'], r['sha256']) for r in connection.execute("""
        SELECT sha256,body FROM public.internal_cycle_review_content WHERE run_no=%s
        """, key).fetchall()}
    events = connection.execute("""
        SELECT kind,body_sha256 FROM public.internal_cycle_review_events WHERE run_no=%s ORDER BY id
        """, key).fetchall()
    if not events or events[0]['kind'] != 'registration' or sum(e['kind']=='registration' for e in events) != 1:
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_REVIEW')
    registration = json.loads(content[events[0]['body_sha256']])
    issued = registration['assignment']
    recorded = registration['binding']
    if (any(issued[k] != assignment[k] for k in ('id', 'organization_id', 'recipient_user_id', 'assignment_ref'))
            or any(recorded[k] != binding[k] for k in ('id', 'questionnaire_revision_id', 'operation_id',
                                                       'assessment_configuration_id', 'role_profile_version_id'))):
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_REVIEW')
    for file in connection.execute("""
        SELECT html,html_sha256,snapshot_sha256 FROM public.internal_cycle_review_files WHERE run_no=%s
        """, key).fetchall():
        if file['snapshot_sha256'] not in content:
            raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_REVIEW')
        _checked_review_bytes(file['html'], file['html_sha256'])
    if _reference_exists(connection, "SELECT 1 FROM public.internal_cycle_review_pending WHERE run_no=%s", key):
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_REVIEW')
    return run['run_no']


def _failed_preparation(connection, row):
    jobs = connection.execute("""
        SELECT user_id,status,request_json,request_checksum,result_json,locked_at,attempt_token,created_at,completed_at
        FROM public.product_cycle_preparation_operations WHERE request_json->>'assignment_id'=%s
        """, (str(row['id']),)).fetchall()
    bindings = connection.execute("""
        SELECT b.*,q.organization_id AS questionnaire_org,q.assignment_ref AS questionnaire_ref
        FROM public.organization_assessment_source_bindings b
        JOIN public.questionnaire_response_revisions q ON q.id=b.questionnaire_revision_id
        WHERE b.assignment_id=%s
        """, (row['id'],)).fetchall()
    if len(jobs) != 1 or len(bindings) != 1:
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_PREPARATION')
    job, = jobs
    binding, = bindings
    request = job['request_json']
    source = binding['specialist_preparation_binding_json']
    policy_key = 'specialist_preparation_policy_ref'
    expected_scope = (row['organization_id'], row['recipient_user_id'], row['questionnaire_revision_id'])
    if (job['status'] != 'failed' or job['completed_at'] is None or job['locked_at'] is not None
            or job['attempt_token'] is not None or job['user_id'] != row['recipient_user_id']
            or not isinstance(request, dict) or request.get('kind') == 'next'
            or str(request.get('organization_id')) != str(expected_scope[0])
            or str(request.get('questionnaire_revision_id')) != str(expected_scope[2])
            or ('user_id' in request and str(request['user_id']) != str(expected_scope[1]))
            or request.get('assignment_ref') != row['assignment_ref']
            or _has_execution_reference(request) or _has_execution_reference(job['result_json'])
            or sha256(json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
               != job['request_checksum']
            or (binding['questionnaire_org'], binding['questionnaire_ref'], binding['questionnaire_revision_id'],
                binding['assigned_by_user_id'], binding['operation_id']) !=
               (row['organization_id'], row['assignment_ref'], row['questionnaire_revision_id'],
                row['created_by_user_id'], row['operation_id'])
            or not isinstance(source, dict) or not source.get(policy_key) or source[policy_key] != request.get(policy_key)
            or not _utc_datetime(row['created_at']) <= _utc_datetime(binding['created_at'])
               <= _utc_datetime(job['created_at']) <= _utc_datetime(job['completed_at'])):
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_PREPARATION')
    profile = connection.execute("""
        SELECT id FROM public.assessment_personalized_profiles
        WHERE id::text=%s AND user_id=%s AND organization_id=%s AND assessment_configuration_id=%s
          AND role_profile_version_id=%s AND checksum=%s
        """, (str(request.get('personalized_profile_id')), row['recipient_user_id'], row['organization_id'],
              binding['assessment_configuration_id'], binding['role_profile_version_id'], request.get('profile_checksum'))).fetchone()
    if profile is None:
        raise CleanupBlocked('LEGACY04_AC8_UNPROVEN_FAILED_PREPARATION_PROFILE')
    _assignment_operations(connection, row, exclusive=True)
    review = _proven_review(connection, row, binding)
    return profile['id'], binding, _utc_datetime(job['completed_at']), review


def prove_failed_preparations(connection):
    """Exceptional AC8 proof before the coordinator classifies review dependencies."""
    if not connection.execute("SELECT to_regclass('public.product_cycle_preparation_operations') AS name").fetchone()['name']:
        return {}
    result = {}
    for row in connection.execute("""
        SELECT a.* FROM public.organization_assessment_assignments a
        WHERE a.status='active' AND a.revoked_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM public.assessments x WHERE x.assignment_id=a.id)
          AND NOT EXISTS (SELECT 1 FROM public.m5_cycles c WHERE c.assignment_id=a.id)
        ORDER BY a.id
        """).fetchall():
        try:
            result[row['id']] = _failed_preparation(connection, row)
        except (ValueError, KeyError, TypeError, OSError, EOFError):
            # Keep the existing unknown-assignment and review gates for incomplete proof.
            continue
    return result


def prove_legacy_reviewer_runs(connection):
    """The historical registration actor can differ from the Cycle participant."""
    result = []
    rows = connection.execute("""
        SELECT a.*, c.cycle_id FROM public.internal_cycle_review_runs r
        JOIN public.organization_assessment_assignments a ON a.id=r.assignment_id
        JOIN public.m5_cycles c ON c.cycle_id=r.cycle_id AND
            (c.assignment_id,c.owner_user_id,c.organization_id)=(a.id,a.recipient_user_id,a.organization_id)
        WHERE r.owner_user_id=a.created_by_user_id AND r.owner_user_id<>a.recipient_user_id
          AND NOT EXISTS (SELECT 1 FROM public.assessments x WHERE x.assignment_id=a.id)
        ORDER BY a.id
        """).fetchall()
    for row in rows:
        try:
            _assert_legacy_cycles(connection, row)
            _assignment_operations(connection, row, exclusive=True)
            bindings = connection.execute("""
                SELECT b.* FROM public.organization_assessment_source_bindings b
                JOIN public.questionnaire_response_revisions q ON q.id=b.questionnaire_revision_id
                WHERE (b.assignment_id,b.operation_id,b.assigned_by_user_id,b.questionnaire_revision_id)=(%s,%s,%s,%s)
                  AND (q.organization_id,q.assignment_ref)=(%s,%s)
                """, (row['id'], row['operation_id'], row['created_by_user_id'], row['questionnaire_revision_id'],
                      row['organization_id'], row['assignment_ref'])).fetchall()
            if len(bindings) == 1:
                if run := _proven_review(connection, row, bindings[0], cycle_id=row['cycle_id']):
                    result.append(run)
        except (ValueError, KeyError, TypeError, OSError, EOFError):
            # Missing or contradictory registrar evidence still blocks the original review gate.
            continue
    return result


def _archived_telegram_assignment(connection, row):
    """Preserve an audited Telegram generation and its exact archived context."""
    if row["status"] != "archived" or row["revoked_at"] is not None:
        return False
    _assert_legacy_cycles(connection, row)
    return _reference_exists(connection, """
        SELECT 1 FROM public.external_educational_contexts context
        JOIN public.organization_assessment_assignment_audit audit ON audit.assignment_id=context.assessment_assignment_id
        WHERE context.assessment_assignment_id=%(id)s AND context.archived_at IS NOT NULL
          AND context.source_system='4k_tg_bot'
          AND (context.organization_id, context.recipient_user_id, context.runtime_assignment_ref)
              =(%(organization_id)s,%(recipient_user_id)s,%(assignment_ref)s)
          AND (audit.organization_id,audit.recipient_user_id,audit.previous_status,audit.new_status)
              =(%(organization_id)s,%(recipient_user_id)s,'active','archived')
          AND starts_with(audit.operation_id,'tg-repeat:')
        LIMIT 1
        """, row)


def _specialist_cycle_binding(connection, row, binding, cycle):
    """Confirm the frozen preparation of a real old Cycle before AC8 can delete."""
    proof = binding["specialist_preparation_binding_json"]
    source = proof.get("program_ref") if isinstance(proof, dict) else None
    policy = proof.get("specialist_preparation_policy_ref") if isinstance(proof, dict) else None
    if not isinstance(source, dict) or not isinstance(policy, dict):
        return False
    if (binding["questionnaire_revision_id"], binding["assigned_by_user_id"], binding["operation_id"]) != (
            row["questionnaire_revision_id"], row["created_by_user_id"], row["operation_id"]):
        return False
    job = connection.execute("""
        SELECT j.user_id,j.request_json,j.result_json,j.request_checksum
        FROM public.product_cycle_preparation_operations j
        JOIN public.m7_cycle_plans p ON p.cycle_db_id=%(cycle_db_id)s
        JOIN public.m7_plan_request_keys k ON k.plan_id=p.id
             AND k.created_by=j.user_id AND k.key='product-prepare:' || (j.request_json->>'preparation_key')
        WHERE j.request_json->>'assignment_id'=%(assignment_id)s
          AND j.status='failed' AND j.completed_at IS NOT NULL AND j.locked_at IS NULL AND j.attempt_token IS NULL
          AND j.request_json->>'kind' IS DISTINCT FROM 'next'
          AND NOT EXISTS (
              SELECT 1 FROM public.product_cycle_preparation_operations other
              WHERE other.id<>j.id AND other.request_json->>'assignment_id'=%(assignment_id)s)
        """, {"cycle_db_id":cycle["cycle_db_id"], "assignment_id":str(row["id"])}).fetchall()
    if len(job) != 1:
        return False
    job, = job
    request = job["request_json"]
    result = job["result_json"]
    if not isinstance(request, dict) or not isinstance(result, dict):
        return False
    cycle_ids = {item["cycle_id"] for item in (result, result.get("plan"), result.get("runtime"))
                 if isinstance(item, dict) and isinstance(item.get("cycle_id"), str)}
    if (cycle_ids != {str(cycle["cycle_id"])}
            or job["user_id"] != row["recipient_user_id"]
            or str(request.get("organization_id")) != str(row["organization_id"])
            or request.get("assignment_ref") != row["assignment_ref"]
            or str(request.get("questionnaire_revision_id")) != str(binding["questionnaire_revision_id"])
            or str(request.get("personalized_profile_id")) != str(cycle["profile_id"])
            or request.get("profile_checksum") != cycle["profile_checksum"]
            or request.get("specialist_preparation_policy_ref") != policy
            or sha256(json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
               != job["request_checksum"]):
        return False
    _assignment_operations(connection, row, exclusive=True)
    return _reference_exists(connection, """
        SELECT 1 FROM public.assessment_program_definitions p
        JOIN public.organization_assessment_program_connections c ON c.program_definition_id=p.id
        WHERE p.id::text=%s AND c.id::text=%s AND c.organization_id=%s AND p.assignment_ref=%s
          AND (p.code,p.version,p.definition_checksum,p.assessment_configuration_id)=(%s,%s,%s,%s)
        LIMIT 1
        """, (str(source.get("id")), str(source.get("connection_id")), row["organization_id"], row["assignment_ref"],
              source.get("code"), source.get("version"), source.get("checksum"), binding["assessment_configuration_id"]))


def _assignment_plan(connection, telegram, retired_review_runs, retired_observation_ids, diagnostic, failed):
    rows = connection.execute("""
        SELECT a.id, a.organization_id, a.recipient_user_id, a.assignment_ref, a.operation_id,
               a.request_fingerprint, a.created_by_user_id, a.questionnaire_revision_id,
               a.status, a.created_at, a.revoked_at,
               q.organization_id AS questionnaire_org, q.assignment_ref AS questionnaire_ref,
               EXISTS (SELECT 1 FROM public.assessments x WHERE x.assignment_id=a.id) AS has_assessment,
               EXISTS (SELECT 1 FROM public.m5_cycles c WHERE c.assignment_id=a.id) AS has_cycle
        FROM public.organization_assessment_assignments a
        LEFT JOIN public.questionnaire_response_revisions q ON q.id=a.questionnaire_revision_id
        ORDER BY a.id
        """).fetchall()
    legacy, current, retained, unknown = [], [], [], []
    for row in rows:
        if row["has_assessment"]:
            current.append(row["id"])
        elif row["status"] != "active" and not row["has_cycle"]:
            retained.append(row["id"])
        else:
            try:
                if telegram and _archived_telegram_assignment(connection, row):
                    retained.append(row["id"])
                    continue
                legacy.append(_prove_assignment(connection, row, telegram, retired_review_runs,
                                                retired_observation_ids, failed.get(row["id"])))
            except CleanupBlocked as error:
                if not diagnostic:
                    raise
                unknown.append((row["id"], str(error)))
    return tuple(legacy), RowOwnership(tuple(current), tuple(retained), tuple(unknown))


def _prove_assignment(connection, row, telegram, retired_review_runs, retired_observation_ids, failed=None):
    if (row['status'], row['revoked_at'] is not None) not in {('active', False), ('revoked', True)}:
        raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_STATUS_UNKNOWN")
    if _protected_assignment(connection, row, telegram, retired_review_runs, retired_observation_ids):
        raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_HAS_PROTECTED_DEPENDENCY")
    source_scope = (row["organization_id"], row["assignment_ref"])
    if (row["questionnaire_revision_id"] is not None
            and (row["questionnaire_org"], row["questionnaire_ref"]) != source_scope):
        raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_SOURCE_SCOPE_MISMATCH")
    if failed is not None:
        profile, binding, boundary, _ = failed
        audit_ids, cancellations = _historical_revocation(connection, row)
        confirmations, acquaintance, acquaintance_scopes = _historical_acquaintance(
            connection, row, [binding], {profile}, boundary)
        return HistoricalAssignment(
            row['id'], row['organization_id'], row['recipient_user_id'], row['assignment_ref'],
            row['operation_id'], row['request_fingerprint'], (binding['id'],), (profile,), row['status'],
            row['revoked_at'], audit_ids, cancellations, confirmations, acquaintance, acquaintance_scopes,
            _assignment_operations(connection, row, exclusive=True),
            (row['organization_id'], row['created_by_user_id'], row['operation_id']),
        )
    if not row["has_cycle"]:
        raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_ASSIGNMENT")
    cycles = _assert_legacy_cycles(connection, row)
    old_profile_sources = {(cycle["assessment_configuration_id"], cycle["role_profile_version_id"])
                           for cycle in cycles}
    bindings = connection.execute("""
        SELECT b.id, b.assessment_configuration_id, b.role_profile_version_id, b.created_at,
               b.questionnaire_revision_id,b.assigned_by_user_id,b.operation_id,
               q.organization_id, q.assignment_ref, b.specialist_preparation_binding_json
        FROM public.organization_assessment_source_bindings b
        JOIN public.questionnaire_response_revisions q ON q.id=b.questionnaire_revision_id
        WHERE b.assignment_id=%s ORDER BY b.id
        """, (row["id"],)).fetchall()
    for binding in bindings:
        if ((binding["organization_id"], binding["assignment_ref"]) != source_scope
                or (binding["assessment_configuration_id"], binding["role_profile_version_id"])
                not in old_profile_sources):
            raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_BINDING_LINEAGE")
        if binding["specialist_preparation_binding_json"] is not None and (
                len(bindings) != 1 or len(cycles) != 1
                or not _specialist_cycle_binding(connection, row, binding, cycles[0])):
            raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_BINDING_LINEAGE")
    audit_ids, cancellations = _historical_revocation(connection, row)
    confirmations, acquaintance, acquaintance_scopes = _historical_acquaintance(
        connection, row, bindings, {cycle['profile_id'] for cycle in cycles},
        min(_utc_datetime(cycle['created_at']) for cycle in cycles))
    return HistoricalAssignment(
        row["id"], row["organization_id"], row["recipient_user_id"], row["assignment_ref"],
        row["operation_id"], row["request_fingerprint"], tuple(binding["id"] for binding in bindings),
        tuple(sorted({cycle["profile_id"] for cycle in cycles})),
        row['status'], row['revoked_at'], audit_ids, cancellations, confirmations, acquaintance,
        acquaintance_scopes, _assignment_operations(connection, row),
    )


def _assert_legacy_program(connection, row):
    refs = row["source_refs_json"]
    if (not isinstance(refs, dict) or set(refs) - {"pilot_plan_admission"} != _SOURCE_FIELDS
            or any(refs[field] != row[f"configuration_{field}"] or refs[field] is None for field in _SOURCE_FIELDS)
            or row["catalog_version_id"] != row["configuration_catalog_version_id"]
            or row["status"] not in {"published", "retired"} or row["published_at"] is None
            or row["connected_at"] < row["published_at"] or row["superseded_at"] is not None):
        raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE")
    roles = [role["role_profile_version_id"] for role in connection.execute("""
        SELECT role_profile_version_id FROM public.assessment_program_allowed_roles WHERE program_definition_id=%s
        """, (row["program_definition_id"],)).fetchall()]
    actual = assessment_programs.definition_checksum(
        code=row["code"], version=row["version"], name=row["name"], assignment_ref=row["assignment_ref"], mode=row["mode"],
        configuration_id=row["assessment_configuration_id"], role_version_ids=roles,
        catalog_version_id=row["catalog_version_id"], source_refs=refs,
    )
    expected_receipt = sha256(f'{row["organization_id"]}:{row["program_definition_id"]}'.encode()).hexdigest()
    if not roles or actual != row["definition_checksum"] or expected_receipt != row["request_fingerprint"]:
        raise CleanupBlocked("LEGACY04_AC8_PROGRAM_OR_CONNECTION_CHECKSUM_MISMATCH")
    if "pilot_plan_admission" in refs:
        snapshot = refs["pilot_plan_admission"]
        if not isinstance(snapshot, dict) or snapshot.get("contract") != CONTRACT:
            raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE")
        try:
            validate_program(row, roles, snapshot)
        except (KeyError, TypeError, ValueError) as error:
            raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE") from error


def _protected_connection(connection, program, telegram, cleanup_keys):
    scope = {**program, **cleanup_keys}
    if telegram and _reference_exists(connection, """
        SELECT 1 FROM public.external_educational_contexts
        WHERE organization_id=%(organization_id)s AND runtime_assignment_ref=%(assignment_ref)s LIMIT 1
        """, scope):
        return True
    return _reference_exists(connection, """
        WITH profiles AS (
            SELECT id FROM public.assessment_personalized_profiles
            WHERE organization_id=%(organization_id)s AND assessment_configuration_id=%(assessment_configuration_id)s
        )
        SELECT 1 FROM public.assessments x JOIN public.organization_assessment_assignments a ON a.id=x.assignment_id
            WHERE a.organization_id=%(organization_id)s AND x.program_definition_id=%(program_definition_id)s
        UNION ALL SELECT 1 FROM public.assessments x JOIN profiles p ON x.profile_id=p.id
            OR x.plan_json#>>'{profile,id}'=p.id::text
        UNION ALL SELECT 1 FROM public.organization_assessment_source_bindings b
            JOIN public.organization_assessment_assignments a ON a.id=b.assignment_id
            WHERE b.id<>ALL(%(removing_bindings)s::bigint[]) AND (
                b.specialist_preparation_binding_json #>> '{program_ref,connection_id}'=%(connection_id)s::text
                OR (a.organization_id=%(organization_id)s AND (b.assessment_configuration_id=%(assessment_configuration_id)s
                    OR b.specialist_preparation_binding_json #>> '{program_ref,id}'=%(program_definition_id)s::text)))
        UNION ALL SELECT 1 FROM public.organization_assessment_assignments
            WHERE id<>ALL(%(removing_assignments)s::bigint[]) AND organization_id=%(organization_id)s
              AND assignment_ref=%(assignment_ref)s AND status='active' AND revoked_at IS NULL
        UNION ALL SELECT 1 FROM public.organization_assessment_assignment_operation_results r
            WHERE organization_id=%(organization_id)s AND request_json->>'program_definition_id'=%(program_definition_id)s::text
              AND NOT (
                  EXISTS (SELECT 1 FROM jsonb_to_recordset(%(retired_issuance)s::jsonb) as retired(actor bigint, operation text)
                          WHERE retired.actor=r.actor_user_id AND retired.operation=r.operation_id)
                  AND jsonb_typeof(r.result_json->'items')='array'
                  AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(
                    CASE WHEN jsonb_typeof(r.result_json->'items')='array'
                         THEN r.result_json->'items' ELSE '[]'::jsonb END) result
                                  WHERE result->>'assignment_id' IS NOT NULL
                                    AND result->>'assignment_id'<>ALL(%(removing_assignment_refs)s::text[])))
        UNION ALL SELECT 1 FROM profiles p WHERE p.id<>ALL(%(legacy_profiles)s::bigint[])
        UNION ALL SELECT 1 FROM profiles p JOIN public.participant_acquaintance_confirmations confirmation
            ON confirmation.personalized_profile_id=p.id
            JOIN public.organization_assessment_assignments a ON (a.organization_id,a.recipient_user_id,a.assignment_ref)
               =(confirmation.organization_id,confirmation.user_id,confirmation.assignment_ref)
            WHERE a.id<>ALL(%(removing_assignments)s::bigint[]) AND a.status='active' AND a.revoked_at IS NULL
        UNION ALL SELECT 1 FROM profiles p JOIN public.preparation_observations o
            ON p.id::text IN (o.scope_json->>'personalized_profile_id',o.scope_json->>'profile_id',
                             o.scope_json#>>'{profile_ref,id}')
               OR 'assessment_personalized_profiles:' || p.id::text = o.scope_json#>>'{profile_ref,id}'
            WHERE o.id<>ALL(%(retired_observations)s::bigint[])
        UNION ALL SELECT 1 FROM profiles p JOIN public.assessment_problem_outbox o
            ON p.id::text IN (o.payload->>'personalized_profile_id',o.payload->>'profile_id',o.payload#>>'{profile_ref,id}')
               OR 'assessment_personalized_profiles:' || p.id::text = o.payload#>>'{profile_ref,id}'
        UNION ALL SELECT 1 FROM public.organization_invitations
            WHERE organization_id=%(organization_id)s AND assignment_ref=%(assignment_ref)s
              AND revoked_at IS NULL AND used_at IS NULL
        UNION ALL SELECT 1 FROM profiles p JOIN public.participant_acquaintance_confirmations confirmation
            ON confirmation.personalized_profile_id=p.id
            JOIN public.users u ON u.id=confirmation.user_id
            JOIN public.organization_invitations i ON i.organization_id=confirmation.organization_id
               AND i.assignment_ref=confirmation.assignment_ref AND lower(i.recipient_email)=lower(u.email)
            WHERE i.revoked_at IS NULL AND i.used_at IS NULL AND i.expires_at>(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        LIMIT 1
        """, scope)


def _connection_plan(connection, telegram, assignments, retired_observation_ids, diagnostic):
    rows = connection.execute("""
        SELECT p.*, c.id AS connection_id, c.organization_id, c.operation_id, c.request_fingerprint,
               c.program_definition_id, c.connected_at, c.superseded_at, c.is_current,
               config.id AS configuration_id,
               config.methodology_version_id AS configuration_methodology_version_id,
               config.scenario_version_id AS configuration_scenario_version_id,
               config.prompt_bundle_checksum AS configuration_prompt_bundle_checksum,
               config.catalog_version_id AS configuration_catalog_version_id
        FROM public.organization_assessment_program_connections c
        LEFT JOIN public.assessment_program_definitions p ON p.id=c.program_definition_id
        LEFT JOIN public.assessment_configurations config ON config.id=p.assessment_configuration_id
        ORDER BY c.id
        """).fetchall()
    legacy, current, retained, unknown = [], [], [], []
    for row in rows:
        try:
            if row["configuration_id"] is None:
                raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE")
            if not row["is_current"]:
                retained.append(row["connection_id"])
            elif assessment_programs.allows_new_assignment(row):
                current.append(row["connection_id"])
            else:
                legacy.append(_prove_connection(connection, row, telegram, assignments, retired_observation_ids))
        except CleanupBlocked as error:
            if not diagnostic:
                raise
            unknown.append((row["connection_id"], str(error)))
    return tuple(legacy), RowOwnership(tuple(current), tuple(retained), tuple(unknown))


def _prove_connection(connection, row, telegram, assignments, retired_observation_ids):
    _assert_legacy_program(connection, row)
    # A profile used only by a proven historical Cycle can remain without pinning a
    # connection. Unproven assignments contribute no exemptions to this check.
    cleanup_keys = {
        "removing_bindings": [pk for item in assignments for pk in item.binding_ids],
        "removing_assignments": [item.id for item in assignments],
        "removing_assignment_refs": [str(item.id) for item in assignments],
        "legacy_profiles": sorted({pk for item in assignments if item.organization_id == row["organization_id"]
                                   for pk in item.profile_ids}),
        "retired_observations": list(retired_observation_ids),
        "retired_issuance": Jsonb([{"actor": op.actor_scope, "operation": op.operation_id}
                                  for item in assignments for op in item.operations
                                  if op.organization_id == row["organization_id"]]),
    }
    if _protected_connection(connection, row, telegram, cleanup_keys):
        raise CleanupBlocked("LEGACY04_AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY")
    return HistoricalConnection(
        row["connection_id"], row["organization_id"], row["program_definition_id"],
        row["definition_checksum"], row["operation_id"], row["request_fingerprint"],
    )


def _transaction_id(connection):
    return connection.execute("SELECT pg_current_xact_id()::text AS id").fetchone()["id"]


def plan(connection, *, retired_review_runs=(), retired_observation_ids=(), lock=True, diagnostic=False):
    """Prove AC8 ownership, collecting row-level blockers when requested."""
    telegram = _lock_evidence(connection, lock)
    _check_foreign_keys(connection, expect_cycles=True)
    # The coordinator proved these historical dependencies under its locks.
    # apply() requires them gone before the assignment itself is deleted.
    retired_observations = list(retired_observation_ids)
    assignments, assignment_ownership = _assignment_plan(
        connection, telegram, list(retired_review_runs), retired_observations, diagnostic, prove_failed_preparations(connection))
    connections, connection_ownership = _connection_plan(
        connection, telegram, assignments, retired_observations, diagnostic)
    return CleanupPlan(_transaction_id(connection) if lock else None, assignments, connections,
                       assignment_ownership, connection_ownership)


def _delete_source_bindings(connection, cleanup):
    keys = [pk for item in cleanup.assignments for pk in item.binding_ids]
    if not keys:
        return 0
    trigger = connection.execute("""
        SELECT t.tgenabled, p.proname FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE t.tgrelid='public.organization_assessment_source_bindings'::regclass
          AND t.tgname=%s AND NOT t.tgisinternal
        """, (_BINDING_TRIGGER,)).fetchone()
    if trigger != {"tgenabled": "O", "proname": "prevent_assignment_source_binding_change"}:
        raise CleanupBlocked("LEGACY04_AC8_UNEXPECTED_BINDING_TRIGGER")
    binding_ids = sql.Identifier("public", _BINDINGS)
    trigger_name = sql.Identifier(_BINDING_TRIGGER)
    connection.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(binding_ids, trigger_name))
    removed = connection.execute("""
        DELETE FROM public.organization_assessment_source_bindings
        WHERE id=ANY(%s) AND assignment_id=ANY(%s)
        """, (keys, [item.id for item in cleanup.assignments])).rowcount
    connection.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(binding_ids, trigger_name))
    if removed != len(keys):
        raise CleanupBlocked("LEGACY04_AC8_STALE_BINDING_PLAN")
    return removed


def _delete_details(connection, cleanup):
    keys = {
        'organization_assessment_assignment_audit': ('id',),
        'organization_assessment_cancellation_operations': ('organization_id', 'actor_user_id', 'operation_id'),
        'participant_acquaintance_confirmations': ('id',),
        'participant_acquaintance_states': ('user_id',),
        'participant_acquaintance_scope_states': ('user_id', 'organization_id', 'assignment_ref', 'questionnaire_revision_key'),
    }
    for relation, columns in keys.items():
        rows = cleanup.deletions()[relation]
        if not rows:
            continue
        predicate = sql.SQL(' AND ').join(sql.SQL('{}=%s').format(sql.Identifier(col)) for col in columns)
        statement = sql.SQL('DELETE FROM {} WHERE {}').format(sql.Identifier('public', relation), predicate)
        with connection.cursor() as cursor:
            cursor.executemany(statement, rows)
            if cursor.rowcount != len(rows):
                raise CleanupBlocked('LEGACY04_AC8_STALE_DEPENDENCY_PLAN')


def _delete_issuing_receipts(connection, cleanup):
    for name, trigger in _ISSUING_TABLES.items():
        keys = cleanup.deletions()[name]
        if not keys:
            continue
        state = connection.execute("""
            SELECT t.tgenabled, p.proname FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid=%s::regclass AND t.tgname=%s AND NOT t.tgisinternal
            """, ('public.' + name, trigger)).fetchone()
        if state != {"tgenabled": "O", "proname": "prevent_assignment_source_binding_change"}:
            raise CleanupBlocked("LEGACY04_AC8_UNEXPECTED_ISSUING_RECEIPT_TRIGGER")
        relation, guard = sql.Identifier('public', name), sql.Identifier(trigger)
        connection.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(relation, guard))
        with connection.cursor() as cursor:
            cursor.executemany(sql.SQL("DELETE FROM {} WHERE (organization_id,actor_user_id,operation_id)="
                                       "(%s,%s,%s)").format(relation), keys)
            if cursor.rowcount != len(keys):
                raise CleanupBlocked("LEGACY04_AC8_STALE_ISSUING_RECEIPT_PLAN")
        connection.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(relation, guard))


def apply(connection, cleanup):
    """Remove only rows proven by plan() in this transaction, after their legacy links are gone."""
    if cleanup.issues:
        raise CleanupBlocked(cleanup.issues[0])
    if _transaction_id(connection) != cleanup.transaction_id:
        raise CleanupBlocked("LEGACY04_AC8_TRANSACTION_CHANGED")
    _check_foreign_keys(connection, expect_cycles=False)
    assignments = [item.id for item in cleanup.assignments]
    if (assignments
            and connection.execute("SELECT to_regclass('public.m5_cycles') AS relation").fetchone()["relation"]
            and _reference_exists(connection, "SELECT 1 FROM public.m5_cycles WHERE assignment_id=ANY(%s) LIMIT 1",
                                  (assignments,))):
        raise CleanupBlocked("LEGACY04_AC8_LEGACY_CYCLES_STILL_PRESENT")
    if assignments and _reference_exists(connection, """
        SELECT 1 FROM public.internal_cycle_review_runs WHERE assignment_id=ANY(%s::bigint[])
        UNION ALL SELECT 1 FROM public.preparation_observations
            WHERE scope_json->>'assignment_id'=ANY(%s::text[])
        LIMIT 1
        """, (assignments, [str(pk) for pk in assignments])):
        raise CleanupBlocked("LEGACY04_AC8_LEGACY_REVIEW_OR_OBSERVATION_STILL_PRESENT")
    retired_assessment_operations.ensure_schema(connection)
    for operation in cleanup.operations:
        retired_assessment_operations.record(connection, operation)
    _delete_issuing_receipts(connection, cleanup)
    _delete_details(connection, cleanup)
    bindings = _delete_source_bindings(connection, cleanup)
    for item in cleanup.assignments:
        deleted = connection.execute("""
            DELETE FROM public.organization_assessment_assignments
            WHERE (id, organization_id, recipient_user_id, assignment_ref, operation_id, request_fingerprint)
                = (%s,%s,%s,%s,%s,%s) AND status=%s AND revoked_at IS NOT DISTINCT FROM %s
              AND NOT EXISTS (SELECT 1 FROM public.assessments WHERE assignment_id=%s)
            """, (item.id, item.organization_id, item.recipient_user_id, item.assignment_ref,
                  item.operation_id, item.request_fingerprint, item.status, item.revoked_at, item.id)).rowcount
        if deleted != 1:
            raise CleanupBlocked("LEGACY04_AC8_STALE_ASSIGNMENT_PLAN")
    for item in cleanup.connections:
        deleted = connection.execute("""
            DELETE FROM public.organization_assessment_program_connections c USING public.assessment_program_definitions p
            WHERE c.program_definition_id=p.id AND p.definition_checksum=%s
              AND (c.id, c.organization_id, c.program_definition_id, c.operation_id, c.request_fingerprint)
                = (%s,%s,%s,%s,%s) AND c.is_current AND c.superseded_at IS NULL
            """, (item.definition_checksum, item.id, item.organization_id, item.program_definition_id,
                  item.operation_id, item.request_fingerprint)).rowcount
        if deleted != 1:
            raise CleanupBlocked("LEGACY04_AC8_STALE_CONNECTION_PLAN")
    return {"assignments": len(cleanup.assignments), "connections": len(cleanup.connections), "bindings": bindings}
