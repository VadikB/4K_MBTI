"""Explicit tracked-v1 to Assessment schema transition. Never called by startup."""

import hashlib
import json
from graphlib import CycleError, TopologicalSorter

import psycopg

from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from Api import schema_bootstrap
from Api.assessment import legacy_cleanup_ac8, legacy_cleanup_catalog, legacy_cleanup_m8
from Api.assessment.legacy_cleanup_target import require_protected_copy, require_synthetic_connection


RETIRED_TABLES = frozenset('''
    user_sessions session_cases session_skills session_case_skills session_skill_assessments
    user_case_assignments user_skill_coverage session_case_indicators session_case_skill_analysis
    session_case_indicator_evidence session_indicator_assessments assessment_analysis_jobs
    assessment_answer_drafts assessment_shadow_evaluation_runs case_set_reuse_audits
    product_cycle_preparation_operations
    m5_cycles m5_cycle_sessions m5_cycle_time_intervals m5_assessment_situations
    m5_admission_decisions m5_ai_attempts m5_c45_handoffs m5_c54_receipts m5_dialogue_turns
    m5_effect_applications m5_equivalent_generation_operations m5_qa_overrides m5_rule_decisions m5_runtime_lab_runs
    m5_scenario_events m5_scenario_states m5_semantic_operations m5_turn_operations
    m6_analysis_revisions m6_assessment_attempts m6_assessment_request_keys
    m6_assessment_requests m6_assessment_revisions m6_bundle_revisions m6_c54_revisions
    m6_cycle_calculations m6_evidence_bundles m6_indicator_assessment_revisions
    m6_indicator_assessments m6_no_assessment_revisions m6_processing_attempts
    m6_processing_requests m6_request_keys
    m7_additional_session_keys m7_as_replacement_operations m7_c46_revisions
    m7_clarification_decisions m7_clarification_deliveries m7_clarification_keys
    m7_clarification_responses m7_completion_commands m7_continuation_intents m7_cycle_plans
    m7_finalization_outbox m7_next_as_requests m7_plan_request_keys m7_plan_revisions
    m7_return_absence_events m7_return_commands m7_return_infrastructure_incidents
    m7_return_presence_clients m7_route_assignments m7_route_decisions
    m7_route_position_as_history m7_route_positions m7_transition_events
    m10_pipeline_revisions m10_pipeline_runs m10_processing_recoveries m10_report_claims
'''.split())
M8_RETIRED_TABLES = frozenset('''
    m8_result_keys m8_published_reports m8_report_corrections m8_report_correction_candidates
    m8_cycle_report_access m8_cycle_report_recipients m8_report_access_revisions m8_report_access_recipients
    m8_cycle_report_access_legacy_audit m8_cycle_report_recipients_legacy_audit
    m8_report_access_revisions_legacy_audit m8_report_access_recipients_legacy_audit
'''.split())
UNCLASSIFIED_TABLES = {'session_prompts', 'session_case_messages', 'session_case_results',
                       'session_mbti_refinements', 'assessment_answers'}
RETIRED_FUNCTIONS = (
    'prevent_m5_snapshot_change', 'prevent_m6_assessment_revision_change',
    'protect_m6_assessment_request_input', 'prevent_m6_revision_change',
    'prevent_m6_request_input_change', 'prevent_m10_processing_history_change',
    'prevent_finished_m10_recovery_change',
)
MIXED_TABLES = frozenset({
    'internal_cycle_review_pending', 'internal_cycle_review_files', 'internal_cycle_review_events',
    'internal_cycle_review_content', 'internal_cycle_review_runs', 'preparation_observations',
    'assessment_stage_runs', 'm5_qa_evidence', 'system_logs', 'questionnaire_response_revisions',
    'organization_assessment_assignments', 'organization_assessment_program_connections',
    'organization_assessment_source_bindings', 'organization_assessment_assignment_audit',
    'organization_assessment_assignment_operations', 'organization_assessment_assignment_operation_results',
    'organization_assessment_cancellation_operations', 'participant_acquaintance_confirmations',
    'participant_acquaintance_states', 'participant_acquaintance_scope_states',
})
M8_MIXED_TABLES = frozenset({'m8_results', 'm8_result_revisions', 'm8_reports', 'm8_report_access_events'})
REQUIRED_SOURCE_TABLES = frozenset({
    'assessments', 'm5_cycles', 'm5_cycle_sessions', 'm5_cycle_time_intervals', 'm5_assessment_situations',
    'user_sessions', 'm5_qa_evidence', 'assessment_stage_runs', 'preparation_observations',
    'internal_cycle_review_runs',
})
REMOVED_COLUMNS = {
    'assessment_stage_runs': ['session_id'],
    'm5_qa_evidence': ['assessment_situation_id'],
    'questionnaire_response_revisions': ['recipient_mapping_json'],
    'system_logs': ['session_id'],
}
REVIEW_TABLES = ('internal_cycle_review_pending', 'internal_cycle_review_files', 'internal_cycle_review_events',
                 'internal_cycle_review_content', 'internal_cycle_review_runs')


def _tables(connection):
    return {row['name'] for row in connection.execute("""
        SELECT c.relname AS name FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p')
    """)}


def _reject(connection, query, reason, parameters=None):
    row = connection.execute(query, parameters).fetchone()
    if row is not None:
        detail = f': {row["record_id"]}' if 'record_id' in row else ''
        raise ValueError(f'LEGACY04_{reason}{detail}')


def _primary_keys(connection):
    return {row['relation']: row['columns'] for row in connection.execute("""
        SELECT c.relname AS relation, ARRAY(
            SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS col(num, pos)
            JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=col.num ORDER BY col.pos
        ) AS columns
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        WHERE c.relnamespace='public'::regnamespace AND k.contype='p'
    """)}


def _key_expr(columns):
    return sql.SQL('jsonb_build_array({})').format(sql.SQL(', ').join(sql.Identifier('r', col) for col in columns))


def _keys(connection, name, columns, predicate=sql.SQL('true'), parameters=()):
    if not columns:
        count = connection.execute(sql.SQL('SELECT count(*) AS rows FROM {}').format(sql.Identifier('public', name))).fetchone()['rows']
        if count:
            raise ValueError(f'LEGACY04_MISSING_PRIMARY_KEY: {name}')
        return []
    return [row['key'] for row in connection.execute(sql.SQL('''SELECT {} AS key FROM {} r
        WHERE {} ORDER BY key''').format(_key_expr(columns), sql.Identifier('public', name), predicate), parameters)]


def _matching_keys(columns):
    return sql.SQL('EXISTS (SELECT 1 FROM jsonb_array_elements(%s::jsonb) d(key) WHERE d.key={})').format(
        _key_expr(columns))


def _stable_json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def _fingerprints(connection, tables, exclusions, primary_keys, *, normalize=False):
    result = {}
    for name in sorted(tables):
        ignored = REMOVED_COLUMNS.get(name, []) if normalize else []
        selected = exclusions.get(name, [])
        predicate = sql.SQL('WHERE NOT ({})').format(_matching_keys(primary_keys[name])) if selected else sql.SQL('')
        result[name] = connection.execute(sql.SQL("""
            SELECT count(*) AS rows, encode(sha256(convert_to(coalesce(string_agg(h, '' ORDER BY h), ''), 'UTF8')), 'hex') AS digest
            FROM (SELECT encode(sha256(convert_to((to_jsonb(r)-%s::text[])::text, 'UTF8')), 'hex') AS h FROM {} r {}) checked
        """).format(sql.Identifier('public', name), predicate),
            (ignored, Jsonb(selected)) if selected else (ignored,)).fetchone()
    return result


def _review_runs(connection, failed_runs=()):
    _reject(connection, """
        SELECT r.run_no AS record_id FROM internal_cycle_review_runs r
        JOIN organization_assessment_assignments a ON a.id=r.assignment_id
        LEFT JOIN assessments current ON current.assignment_id=r.assignment_id
        LEFT JOIN m5_cycles old ON old.cycle_id=r.cycle_id
        WHERE NOT (r.run_no=ANY(%s::text[])) AND ((current.assessment_id IS NOT NULL AND old.id IS NOT NULL)
           OR (r.owner_user_id IS NOT NULL AND r.owner_user_id<>a.recipient_user_id)
           OR (current.assessment_id IS NOT NULL AND r.cycle_id IS NOT NULL AND r.cycle_id<>current.assessment_id)
           OR (current.assessment_id IS NULL AND (old.id IS NULL
               OR old.assignment_id IS DISTINCT FROM a.id
               OR old.owner_user_id IS DISTINCT FROM a.recipient_user_id
               OR old.organization_id IS DISTINCT FROM a.organization_id)))
        LIMIT 1
    """, 'REVIEW_SOURCE_UNKNOWN', (list(failed_runs),))
    return sorted(set(failed_runs) | {row['run_no'] for row in connection.execute("""
        SELECT r.run_no FROM internal_cycle_review_runs r
        JOIN m5_cycles old ON old.cycle_id=r.cycle_id AND old.assignment_id=r.assignment_id
        ORDER BY r.run_no
    """)})


def _observation_ids(connection, tables):
    # Resolve each recorded pointer. The report/recovery operation is a Cycle
    # UUID, while the preparation operation is a row in the old queue.
    queue = ('product_cycle_preparation_operations' if 'product_cycle_preparation_operations' in tables else
             '(SELECT NULL::text AS operation_id,NULL::integer AS user_id, '
             'NULL::jsonb AS request_json,NULL::jsonb AS result_json WHERE false)')
    recovery = ('m10_processing_recoveries' if 'm10_processing_recoveries' in tables else
                '(SELECT NULL::uuid AS id,NULL::bigint AS cycle_db_id WHERE false)')
    records = connection.execute(f"""
        WITH candidates AS (
            SELECT o.*, ARRAY_REMOVE(ARRAY[
                CASE WHEN source='cycle' THEN operation_id END, scope_json->>'operation_id',
                scope_json->>'origin_operation_id', scope_json#>>'{{context_case_scope,operation_id}}'
            ],NULL) AS operations,
            ARRAY_REMOVE(ARRAY[scope_json->>'situation_id',scope_json#>>'{{context_case_scope,situation_id}}'],NULL)
                AS situations
            FROM preparation_observations o
            WHERE source IN ('cycle','report','recovery','context_case_selection')
               OR (source='alarm' AND kind<>'assessment_case'
                   AND scope_json ?| ARRAY['cycle_id','situation_id','operation_id','origin_operation_id'])
        ),
        evidence AS (
            SELECT o.id, o.operation_id, o.scope_json, o.operations, o.situations,
                   job.operation_id AS job_id, job.user_id AS job_owner,
                   job.request_json->>'organization_id' AS job_org,
                   job.request_json->>'assignment_id' AS job_assignment,
                   job.request_json->>'personalized_profile_id' AS job_profile,
                   old_as.assessment_situation_id::text AS as_id,
                   old_as.id IS NOT NULL AND as_cycle.id IS NULL AS missing_as_cycle,
                   scope_json->>'recovery_id' IS NOT NULL AND recovery_cycle.id IS NULL AS missing_recovery_cycle,
                   ARRAY_REMOVE(ARRAY[CASE WHEN source IN ('report','recovery') THEN o.operation_id END,
                       scope_json->>'cycle_id', scope_json#>>'{{context_case_scope,cycle_id}}',
                       job.request_json->>'cycle_id', job.result_json#>>'{{plan,cycle_id}}',
                       job.result_json#>>'{{runtime,cycle_id}}', as_cycle.cycle_id::text,
                       recovery_cycle.cycle_id::text
                   ],NULL) AS cycle_ids
            FROM candidates o
            LEFT JOIN {queue} job ON job.operation_id=ANY(o.operations)
            LEFT JOIN m5_assessment_situations old_as ON old_as.assessment_situation_id::text=ANY(o.situations)
            LEFT JOIN m5_cycles as_cycle ON as_cycle.id=old_as.cycle_db_id
            LEFT JOIN {recovery} old_recovery ON old_recovery.id::text=scope_json->>'recovery_id'
            LEFT JOIN m5_cycles recovery_cycle ON recovery_cycle.id=old_recovery.cycle_db_id
        )
        SELECT e.id, e.operations, e.situations, e.job_id, e.as_id, e.cycle_ids,
               cycle.cycle_id::text AS cycle_id, cycle.owner_user_id::text AS cycle_owner,
               cycle.organization_id::text AS cycle_org, cycle.assignment_id::text AS cycle_assignment,
               e.job_owner::text AS job_owner, e.job_org, e.job_assignment,
               assignment.recipient_user_id::text AS assignment_owner,
               assignment.organization_id::text AS assignment_org, assignment.id::text AS assignment_id,
               cycle.assignment_id IS NOT NULL AND (
                   cycle_assignment.recipient_user_id IS DISTINCT FROM cycle.owner_user_id
                   OR cycle_assignment.organization_id IS DISTINCT FROM cycle.organization_id
               ) AS cycle_assignment_mismatch,
               profile.user_id::text AS profile_owner, profile.organization_id::text AS profile_org,
               e.job_profile IS NOT NULL AND profile.id IS NULL AS missing_profile,
               e.scope_json->>'organization_id' AS scope_org, e.scope_json->>'user_id' AS scope_user,
               e.scope_json->>'owner_user_id' AS scope_owner,
               e.scope_json->>'recipient_user_id' AS scope_recipient,
               e.scope_json->>'participant_user_id' AS scope_participant,
               e.scope_json->>'assignment_id' AS scope_assignment,
               e.missing_as_cycle, e.missing_recovery_cycle,
               e.scope_json ? 'assessment_id'
               OR EXISTS(SELECT 1 FROM assessments a
                    WHERE a.assessment_id::text=ANY(e.cycle_ids)
                       OR a.assignment_id::text IN (e.scope_json->>'assignment_id',e.job_assignment))
               OR EXISTS(SELECT 1 FROM assessment_situations a WHERE a.situation_id::text=ANY(e.situations))
               OR EXISTS(SELECT 1 FROM assessment_work w
                         WHERE w.id::text IN (e.operation_id,e.scope_json->>'work_id') OR w.id::text=ANY(e.operations))
               OR EXISTS(SELECT 1 FROM assessment_problem_outbox p
                         WHERE p.problem_id::text IN (e.operation_id,e.scope_json->>'problem_id')
                            OR p.problem_id::text=ANY(e.operations)) AS current_match
        FROM evidence e
        LEFT JOIN m5_cycles cycle ON cycle.cycle_id::text=ANY(e.cycle_ids)
        LEFT JOIN organization_assessment_assignments assignment ON assignment.id::text=e.job_assignment
        LEFT JOIN organization_assessment_assignments cycle_assignment ON cycle_assignment.id=cycle.assignment_id
        LEFT JOIN assessment_personalized_profiles profile ON profile.id::text=e.job_profile
        ORDER BY e.id, e.job_id, e.as_id, cycle.id
    """).fetchall()
    observations = {}
    for row in records:
        observations.setdefault(row['id'], []).append(row)

    for rows in observations.values():
        first = rows[0]
        operations = {row['job_id'] for row in rows if row['job_id'] is not None}
        situations = {row['as_id'] for row in rows if row['as_id'] is not None}
        cycles = {identity for row in rows for identity in row['cycle_ids']}
        owners = {row[key] for row in rows for key in ('cycle_owner', 'job_owner', 'assignment_owner', 'profile_owner')
                  if row[key] is not None}
        organizations = {row[key] for row in rows for key in ('cycle_org', 'assignment_org', 'profile_org')
                         if row[key] is not None}
        assignments = {row[key] for row in rows for key in ('cycle_assignment', 'assignment_id')
                       if row[key] is not None}
        if (any(row[key] for row in rows for key in ('current_match', 'missing_as_cycle', 'missing_recovery_cycle',
                                                    'cycle_assignment_mismatch', 'missing_profile'))
                or set(first['operations']) != operations or len(situations) > 1 or set(first['situations']) != situations
                or len(cycles) > 1 or cycles != {row['cycle_id'] for row in rows if row['cycle_id'] is not None}
                or (not cycles and not operations) or len(owners) != 1
                or len(organizations) > 1 or len(assignments) > 1
                or any(row['job_assignment'] is not None and row['assignment_id'] is None for row in rows)
                or any(row['job_org'] is not None and row['job_org'] not in organizations for row in rows)
                or any(first[key] is not None and first[key] not in owners
                       for key in ('scope_user', 'scope_owner', 'scope_recipient', 'scope_participant'))
                or (first['scope_org'] is not None and first['scope_org'] not in organizations)
                or (first['scope_assignment'] is not None and first['scope_assignment'] not in assignments)):
            raise ValueError(f'LEGACY04_OBSERVATION_SOURCE_UNKNOWN: {first["id"]}')
    return list(observations)


def _mixed_plan(connection, tables, failed_runs=()):
    _reject(connection, """
        SELECT s.id AS record_id FROM m5_assessment_situations s
        LEFT JOIN m5_cycle_sessions session ON session.id=s.session_db_id
        LEFT JOIN m5_cycles cycle ON cycle.id=s.cycle_db_id
        WHERE cycle.id IS NULL OR session.id IS NULL OR session.cycle_db_id<>cycle.id
          OR EXISTS (SELECT 1 FROM assessment_situations a WHERE a.situation_id=s.assessment_situation_id)
        LIMIT 1
    """, 'LEGACY_AS_SOURCE_UNKNOWN')
    _reject(connection, """
        SELECT i.id AS record_id FROM m5_cycle_time_intervals i JOIN m5_cycle_sessions s ON s.id=i.session_db_id
        WHERE s.cycle_db_id<>i.cycle_db_id LIMIT 1
    """, 'LEGACY_INTERVAL_SCOPE_MISMATCH')
    _reject(connection, """
        SELECT r.id AS record_id FROM assessment_stage_runs r
        LEFT JOIN user_sessions s ON s.id=r.session_id
        LEFT JOIN assessment_preparation_jobs j ON j.id=r.preparation_job_id
        WHERE (s.id IS NULL)=(j.id IS NULL)
           OR (r.session_id IS NOT NULL AND s.id IS NULL)
           OR (r.preparation_job_id IS NOT NULL AND j.id IS NULL) LIMIT 1
    """, 'STAGE_SOURCE_UNKNOWN')
    _reject(connection, """
        SELECT e.id AS record_id FROM m5_qa_evidence e
        LEFT JOIN m5_assessment_situations s ON s.id=e.assessment_situation_id
        WHERE (e.assessment_situation_id IS NULL AND e.case_version_id IS NULL)
           OR (e.assessment_situation_id IS NOT NULL AND (s.id IS NULL
               OR (e.case_version_id IS NOT NULL AND e.case_version_id<>s.case_version_id)
               OR EXISTS (SELECT 1 FROM (
                     SELECT manifest_json AS document FROM m5_catalogs WHERE status='published'
                     UNION ALL SELECT source_refs_json FROM assessment_program_definitions
                         WHERE status IN ('published','retired')
                     UNION ALL SELECT plan_json FROM assessments
                     UNION ALL SELECT admission_json FROM assessment_situations
                   ) protected WHERE jsonb_path_exists(protected.document,
                       '$.** ? (@ == $artifact || @ == $digest)',
                       jsonb_build_object('artifact', 'db:m5_qa_evidence:' || e.id, 'digest', e.evidence_checksum)))))
        LIMIT 1
    """, 'QA_EVIDENCE_SOURCE_UNKNOWN')
    if 'system_logs' in tables:
        _reject(connection, """SELECT l.id AS record_id FROM system_logs l LEFT JOIN user_sessions s ON s.id=l.session_id
            WHERE l.session_id IS NOT NULL AND (s.id IS NULL OR s.user_id IS DISTINCT FROM l.user_id)
            LIMIT 1""", 'SESSION_LOG_ATTRIBUTION_REQUIRED')
    return _review_runs(connection, failed_runs), _observation_ids(connection, tables)


def _mixed_deletions(connection, mixed, primary_keys):
    reviews, observations = mixed
    selected = {name: _keys(connection, name, primary_keys[name], sql.SQL('run_no=ANY(%s::text[])'), (reviews,))
                for name in REVIEW_TABLES}
    selected['preparation_observations'] = [[value] for value in observations]
    for name, column in (('assessment_stage_runs', 'session_id'), ('m5_qa_evidence', 'assessment_situation_id')):
        selected[name] = _keys(connection, name, primary_keys[name], sql.SQL('{} IS NOT NULL').format(sql.Identifier(column)))
    return selected


def _rewrite_mixed_tables(connection, deletions, primary_keys, tables):
    from Api.database import ensure_case_version_protection, ensure_execution_snapshot_guards

    for name in (*REVIEW_TABLES, 'preparation_observations', 'assessment_stage_runs', 'm5_qa_evidence'):
        keys = deletions[name]
        if not keys:
            continue
        deleted = connection.execute(sql.SQL('DELETE FROM {} r WHERE {}').format(
            sql.Identifier('public', name), _matching_keys(primary_keys[name])), (Jsonb(keys),)).rowcount
        if deleted != len(keys):
            raise ValueError(f'LEGACY04_DELETE_PLAN_MISMATCH: {name}')
    connection.execute('ALTER TABLE assessment_stage_runs DROP CONSTRAINT assessment_stage_runs_subject_check, '
                       'DROP COLUMN session_id RESTRICT, ALTER COLUMN preparation_job_id SET NOT NULL')
    connection.execute('ALTER TABLE m5_qa_evidence DROP COLUMN assessment_situation_id RESTRICT, '
                       'ALTER COLUMN case_version_id SET NOT NULL')
    if 'system_logs' in tables:
        connection.execute('ALTER TABLE system_logs DROP COLUMN session_id RESTRICT')
    ensure_execution_snapshot_guards(connection)
    ensure_case_version_protection(connection)


def _drop_retired_tables(connection, retired):
    graph = {name: set() for name in sorted(retired)}
    references = connection.execute("""
        SELECT child.relname AS child, parent.relname AS parent, child_schema.nspname AS child_schema
        FROM pg_constraint k JOIN pg_class child ON child.oid=k.conrelid
        JOIN pg_namespace child_schema ON child_schema.oid=child.relnamespace
        JOIN pg_class parent ON parent.oid=k.confrelid
        JOIN pg_namespace parent_schema ON parent_schema.oid=parent.relnamespace
        WHERE k.contype='f' AND parent_schema.nspname='public' AND parent.relname=ANY(%s)
    """, (sorted(retired),)).fetchall()
    for edge in references:
        if edge['child_schema'] != 'public' or edge['child'] not in graph:
            raise ValueError('LEGACY04_UNEXPECTED_FOREIGN_KEY')
        if edge['child'] != edge['parent']:
            graph[edge['parent']].add(edge['child'])
    try:
        order = tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise ValueError('LEGACY04_UNRESOLVED_FOREIGN_KEY_CYCLE') from error
    for name in order:
        connection.execute(sql.SQL('DROP TABLE {} RESTRICT').format(sql.Identifier('public', name)))
    for name in RETIRED_FUNCTIONS:
        connection.execute(sql.SQL('DROP FUNCTION IF EXISTS {}() RESTRICT').format(sql.Identifier('public', name)))
    return order


def _upgrade_telegram_generation_index(connection, tables):
    if 'external_educational_contexts' not in tables:
        return
    old_column = connection.execute("""
        SELECT 1 FROM pg_attribute WHERE attrelid='public.external_educational_contexts'::regclass
            AND attname='archived_at' AND NOT attisdropped
    """).fetchone()
    if old_column is not None:
        return
    # This is the pre-#362 scope key. Reject another layout before running the
    # existing versioned-generation schema setup inside this transaction.
    prior = connection.execute("""
        SELECT 1 FROM pg_constraint WHERE conrelid='public.external_educational_contexts'::regclass
        AND conname='external_educational_contexts_organization_id_recipient_use_key'
        AND contype='u' AND convalidated
        AND pg_get_constraintdef(oid)='UNIQUE (organization_id, recipient_user_id, runtime_assignment_ref)'
    """).fetchone()
    if prior is None or not {'educational_channel_operations', 'telegram_assessment_subjects'} <= tables:
        raise ValueError('LEGACY04_TELEGRAM_GENERATION_SCHEMA_UNKNOWN')
    from Api.telegram_channel import ensure_schema

    ensure_schema(connection)


def _check_preserved_telegram(connection, tables):
    telegram = schema_bootstrap.TELEGRAM_TABLES
    if not tables & telegram:
        return
    if not telegram <= tables:
        raise ValueError('LEGACY04_TELEGRAM_GENERATION_SCHEMA_UNKNOWN')
    if connection.execute("""
        SELECT 1 FROM pg_index i
        WHERE i.indexrelid=to_regclass('public.telegram_current_context_scope')
          AND i.indrelid='public.external_educational_contexts'::regclass
          AND i.indisvalid AND i.indisready AND i.indisunique
          AND pg_get_expr(i.indpred, i.indrelid)='(archived_at IS NULL)'
    """).fetchone() is None:
        raise ValueError('LEGACY04_TELEGRAM_GENERATION_SCHEMA_UNKNOWN')
    _reject(connection, """
        SELECT 1 FROM educational_channel_operations operation
        LEFT JOIN external_educational_contexts context USING(assignment_ref)
        WHERE context.id IS NULL LIMIT 1
    """, 'ORPHAN_TELEGRAM_OPERATION')


def _plan_step(connection, issues, function):
    try:
        with connection.transaction():
            return function()
    except ValueError as error:
        issues.append(str(error))
    except psycopg.Error as error:
        issues.append(f'LEGACY04_PREFLIGHT_QUERY: {error.sqlstate or type(error).__name__}')
    return None


def _plan(connection, *, locked=False):
    tables = _tables(connection)
    marker = schema_bootstrap.schema_marker(connection)
    version = marker['version'] if marker else schema_bootstrap.VERSION
    fingerprint = schema_bootstrap.fingerprint(connection, version=version)
    report = {'contract': 'legacy04-plan/1', 'marker': marker, 'fingerprint': fingerprint,
              'tables': sorted(tables), 'issues': [], 'deletions': {}, 'ownership': {}}
    issues = report['issues']
    if marker is not None and version == schema_bootstrap.VERSION:
        _plan_step(connection, issues, lambda: schema_bootstrap.check_schema(connection))
        _plan_step(connection, issues, lambda: legacy_cleanup_catalog.verify_target(connection))
        report['status'] = 'blocked' if issues else 'already_current'
        return report, None, None
    if (marker is None or version != 1 or marker['schema_hash'] != fingerprint
            or marker['source_hash'] != schema_bootstrap.source_hash(schema_bootstrap.LEGACY_BASE)):
        issues.append('LEGACY04_UNTRACKED_SOURCE_SCHEMA')
    missing = REQUIRED_SOURCE_TABLES - tables
    if missing:
        issues.append('LEGACY04_INCOMPLETE_SOURCE_SCHEMA: ' + ', '.join(sorted(missing)))
    unknown = tables & UNCLASSIFIED_TABLES
    if unknown:
        issues.append('LEGACY04_UNCLASSIFIED_HISTORICAL_TABLE: ' + ', '.join(sorted(unknown)))
    missing_features = _plan_step(connection, issues, lambda: schema_bootstrap.missing_active_feature_tables(tables))
    if missing_features is not None:
        report['create_active_feature_tables'] = sorted(missing_features)
    touched = RETIRED_TABLES | M8_RETIRED_TABLES | MIXED_TABLES | M8_MIXED_TABLES | schema_bootstrap.ACTIVE_FEATURE_TABLES
    report02 = {name for name in M8_RETIRED_TABLES if 'access' in name or 'recipients' in name}
    evidence = legacy_cleanup_catalog.source_evidence(connection, tables, touched, report02)
    evidence['ddl_dependents'] = legacy_cleanup_catalog.ddl_dependents(connection, RETIRED_TABLES, REMOVED_COLUMNS)
    evidence['disabled_foreign_key_triggers'] = legacy_cleanup_catalog.disabled_foreign_key_triggers(connection)
    report['catalog'] = evidence
    if any(evidence['differences']['foreign_keys'].values()):
        issues.append('LEGACY04_UNEXPECTED_FOREIGN_KEY')
    if any(evidence['differences']['triggers'].values()):
        issues.append('LEGACY04_SOURCE_TRIGGER_CONTRACT')
    if evidence['disabled_foreign_key_triggers'] or connection.execute(
            "SELECT current_setting('session_replication_role') AS role").fetchone()['role'] != 'origin':
        issues.append('LEGACY04_SOURCE_FOREIGN_KEY_TRIGGER_CONTRACT')
    if evidence['ddl_dependents']:
        issues.append('LEGACY04_UNEXPECTED_SCHEMA_DEPENDENCY')
    if evidence['retired_relation_differences']:
        issues.append('LEGACY04_SOURCE_RETIRED_RELATION_CONTRACT')
    _plan_step(connection, issues, lambda: _reject(connection, """
        SELECT 1 FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relrowsecurity
        UNION ALL SELECT 1 FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class
            WHERE c.relnamespace='public'::regnamespace AND r.ev_type IN ('2','3','4')
        UNION ALL SELECT 1 FROM pg_event_trigger WHERE evtenabled <> 'D' LIMIT 1
    """, 'SOURCE_UNEXPECTED_ROW_POLICY_OR_WRITE_RULE'))
    primary_keys = _primary_keys(connection)
    report['primary_keys'] = {name: primary_keys[name] for name in sorted(touched & primary_keys.keys())}
    report['retired_tables'] = sorted(RETIRED_TABLES & tables)
    report['retired_columns'] = {name: columns for name, columns in sorted(REMOVED_COLUMNS.items()) if name in tables}
    report['retired_functions'] = list(RETIRED_FUNCTIONS)
    for name in sorted(RETIRED_TABLES & tables):
        keys = _plan_step(connection, issues, lambda: _keys(connection, name, primary_keys.get(name)))
        if keys is not None:
            report['deletions'][name] = keys
    failed = {} if missing else legacy_cleanup_ac8.prove_failed_preparations(connection)
    failed_runs = [run for _, _, _, run in failed.values() if run is not None]
    if not missing:
        failed_runs.extend(legacy_cleanup_ac8.prove_legacy_reviewer_runs(connection))
    mixed = None if missing else _plan_step(connection, issues, lambda: _mixed_plan(connection, tables, failed_runs))
    cleanup = None if mixed is None else _plan_step(connection, issues, lambda: legacy_cleanup_ac8.plan(
        connection, retired_review_runs=mixed[0], retired_observation_ids=mixed[1], lock=locked, diagnostic=True))
    if mixed is not None:
        exact = _plan_step(connection, issues, lambda: _mixed_deletions(connection, mixed, primary_keys))
        if exact is not None:
            report['deletions'].update(exact)
    if cleanup is not None:
        issues.extend(cleanup.issues)
        report['ac8'] = cleanup.ownership()
        report['deletions'].update(json.loads(_stable_json(cleanup.deletions())))
        report['operations_retired'] = len(cleanup.operations)
    m8 = _plan_step(connection, issues, lambda: legacy_cleanup_m8.plan(connection))
    if m8 is not None:
        report['m8'] = m8
        issues.extend(m8.get('issues', []))
    # Bind the row contents as well as schema and PK sets for replay under locks.
    fingerprints = _plan_step(connection, issues, lambda: _fingerprints(connection, tables - {'app_bootstrap'}, {}, {}))
    if fingerprints is not None:
        report['data_digest'] = hashlib.sha256(_stable_json(fingerprints).encode()).hexdigest()
        for name, keys in sorted(report['deletions'].items()):
            count = fingerprints[name]['rows']
            report['ownership'][name] = {'rows': count, 'legacy': len(keys),
                                        'preserved': count - len(keys) if not issues else None}
    if m8 is not None:
        for name, ownership in m8['tables'].items():
            report['ownership'][name] = {'rows': ownership['rows'], 'legacy': len(ownership['delete_keys']),
                                         'preserved': len(ownership['keep_keys']),
                                         'unknown': len(ownership['unknown_keys'])}
    report['status'] = 'blocked' if issues else 'ready'
    return report, cleanup, primary_keys


def _configure_transaction(connection):
    connection.execute("SET LOCAL lock_timeout='2s'")
    connection.execute("SET LOCAL statement_timeout='30s'")
    connection.execute('SET LOCAL search_path=public')


def _require_target(connection, protected_copy):
    if protected_copy is None:
        require_synthetic_connection(connection)
    else:
        require_protected_copy(connection, protected_copy)


def reconcile_protected_v1(connection, *, protected_copy, archived_marker, observed_fingerprint):
    """Adopt a separately measured TEST fingerprint on an attested restored copy only."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError('LEGACY04_REQUIRES_OWN_TRANSACTION')
    with connection.transaction():
        _configure_transaction(connection)
        require_protected_copy(connection, protected_copy)
        _lock_source(connection)
        marker = schema_bootstrap.schema_marker(connection)
        if (marker is None or marker != archived_marker or marker['version'] != 1
                or marker['source_hash'] != schema_bootstrap.source_hash(schema_bootstrap.LEGACY_BASE)
                or schema_bootstrap.fingerprint(connection, version=1) != observed_fingerprint):
            raise ValueError('LEGACY04_PROTECTED_COPY_SOURCE_CHANGED')
        if connection.execute('UPDATE public.app_bootstrap SET schema_hash=%s WHERE version=1',
                              (observed_fingerprint,)).rowcount != 1:
            raise ValueError('LEGACY04_PROTECTED_COPY_SOURCE_CHANGED')


def inspect(connection, *, protected_copy=None):
    """Return the migration plan without acquiring write locks or changing the database."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError('LEGACY04_REQUIRES_OWN_TRANSACTION')
    with connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        _configure_transaction(connection)
        _require_target(connection, protected_copy)
        return _plan(connection)[0]


def _lock_source(connection):
    connection.execute('SELECT pg_advisory_xact_lock(8044001)')
    _reject(connection, """SELECT 1 FROM pg_stat_activity WHERE datname=current_database()
        AND pid<>pg_backend_pid() AND backend_type='client backend' LIMIT 1""", 'DATABASE_CLIENTS_PRESENT')
    tables = _tables(connection)
    if tables:
        connection.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(sql.SQL(', ').join(
            sql.Identifier('public', name) for name in sorted(tables))))
    if tables != _tables(connection):
        raise ValueError('LEGACY04_SOURCE_SCHEMA_CHANGED')
    return tables


def migrate(connection, *, approved_plan=None, protected_copy=None):
    """Apply exactly the independently inspected plan on a stopped, attested source."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError('LEGACY04_REQUIRES_OWN_TRANSACTION')
    with connection.transaction():
        _configure_transaction(connection)
        _require_target(connection, protected_copy)
        tables = _lock_source(connection)
        actual, cleanup, primary_keys = _plan(connection, locked=True)
        if actual['issues']:
            raise ValueError(actual['issues'][0])
        if actual['status'] == 'already_current':
            return {'state': 'already_current'}
        if approved_plan is None:
            raise ValueError('LEGACY04_APPROVED_PLAN_REQUIRED')
        if actual != approved_plan:
            raise ValueError('LEGACY04_PLAN_CHANGED')
        _upgrade_telegram_generation_index(connection, tables)
        _check_preserved_telegram(connection, tables)
        protected = tables - RETIRED_TABLES - M8_RETIRED_TABLES - M8_MIXED_TABLES - {'app_bootstrap'}
        exclusions = actual['deletions']
        before = _fingerprints(connection, protected, exclusions, primary_keys, normalize=True)
        m8 = legacy_cleanup_m8.migrate(connection, approved_plan=actual['m8'])
        _rewrite_mixed_tables(connection, exclusions, primary_keys, tables)
        removed = _drop_retired_tables(connection, tables & RETIRED_TABLES)
        ac8 = legacy_cleanup_ac8.apply(connection, cleanup)
        schema_bootstrap.install_active_feature_tables(connection, set(actual['create_active_feature_tables']))
        remaining = _tables(connection)
        _check_preserved_telegram(connection, remaining)
        if (remaining & (RETIRED_TABLES | M8_RETIRED_TABLES | UNCLASSIFIED_TABLES)
                or _fingerprints(connection, protected, {}, primary_keys, normalize=True) != before):
            raise ValueError('LEGACY04_PROTECTED_DATA_OR_SCHEMA_CHANGED')
        legacy_cleanup_catalog.verify_target(connection)
        digest = schema_bootstrap.fingerprint(connection)
        connection.execute('UPDATE app_bootstrap SET version=%s, source_hash=%s, schema_hash=%s',
                           (schema_bootstrap.VERSION, schema_bootstrap.source_hash(), digest))
        return {'state': 'migrated', 'removed_tables': removed,
                'removed_table_rows': {name: len(exclusions[name]) for name in removed},
                'schema_hash': digest, 'ac8': ac8, 'm8': m8}
