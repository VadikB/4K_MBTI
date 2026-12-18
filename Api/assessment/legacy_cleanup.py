"""Explicit tracked-v1 to Assessment schema transition. Never called by startup."""

from graphlib import CycleError, TopologicalSorter

from psycopg import sql
from psycopg.pq import TransactionStatus

from Api import schema_bootstrap
from Api.assessment import legacy_cleanup_ac8, legacy_cleanup_m8


RETIRED_TABLES = frozenset('''
    user_sessions session_cases session_skills session_case_skills session_skill_assessments
    user_case_assignments user_skill_coverage session_case_indicators session_case_skill_analysis
    session_case_indicator_evidence session_indicator_assessments assessment_analysis_jobs
    assessment_answer_drafts assessment_shadow_evaluation_runs case_set_reuse_audits
    product_cycle_preparation_operations
    m5_cycles m5_cycle_sessions m5_cycle_time_intervals m5_assessment_situations
    m5_admission_decisions m5_ai_attempts m5_c45_handoffs m5_c54_receipts m5_dialogue_turns
    m5_effect_applications m5_qa_overrides m5_rule_decisions m5_runtime_lab_runs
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
    m7_return_absence_events m7_return_commands m7_route_assignments m7_route_decisions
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
PROTECTED_TABLES = frozenset('''
    users organizations organization_memberships organization_admin_grants organization_invitations
    organization_assessment_assignment_audit organization_assessment_assignment_operations
    organization_assessment_cancellation_operations organization_assessment_assignment_operation_results
    assessment_program_definitions assessment_program_allowed_roles assessment_personalized_profiles
    assessments assessment_situations assessment_actions assessment_history assessment_work
    assessment_clock_intervals assessment_llm_attempts assessment_material_deliveries
    assessment_m6_pairs assessment_m6_results assessment_problem_outbox assessment_recovery_receipts
    assessment_result_failures m5_catalogs m5_catalog_case_versions m5_case_versions m5_packages
    m5_case_characters m5_case_materials m5_case_targets m5_case_scenario_steps
    auth_action_tokens auth_password_credentials auth_magic_links user_identities web_user_sessions
    educational_channel_operations external_educational_contexts telegram_assessment_subjects
'''.split())


def _tables(connection):
    return {row['name'] for row in connection.execute("""
        SELECT c.relname AS name FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p')
    """)}


def _reject(connection, query, reason):
    if connection.execute(query).fetchone() is not None:
        raise ValueError(f'LEGACY04_{reason}')


def _fingerprints(connection, tables, cleanup, mixed):
    shapes = [(name, (), sql.SQL(''), ()) for name in sorted(PROTECTED_TABLES & tables)]
    for name, ids in (
        ('organization_assessment_assignments', [item.id for item in cleanup.assignments]),
        ('organization_assessment_program_connections', [item.id for item in cleanup.connections]),
        ('organization_assessment_source_bindings',
         [pk for item in cleanup.assignments for pk in item.binding_ids]),
    ):
        shapes.append((name, (), sql.SQL('WHERE NOT (r.id=ANY(%s::bigint[]))'), (ids,)))
    for name, old_column in (('assessment_stage_runs', 'session_id'),
                             ('m5_qa_evidence', 'assessment_situation_id')):
        shapes.append((name, (old_column,), sql.SQL('WHERE to_jsonb(r)->>{} IS NULL').format(
            sql.Literal(old_column)), ()))
    shapes.append(('questionnaire_response_revisions', ('recipient_mapping_json',), sql.SQL(''), ()))
    if 'system_logs' in tables:
        shapes.append(('system_logs', ('session_id',), sql.SQL(''), ()))
    reviews, observations = mixed
    for name in ('internal_cycle_review_pending', 'internal_cycle_review_files', 'internal_cycle_review_events',
                 'internal_cycle_review_content', 'internal_cycle_review_runs'):
        shapes.append((name, (), sql.SQL('WHERE NOT (r.run_no=ANY(%s::text[]))'), (reviews,)))
    shapes.append(('preparation_observations', (), sql.SQL('WHERE NOT (r.id=ANY(%s::bigint[]))'), (observations,)))
    return {name: connection.execute(sql.SQL("""
        SELECT count(*) AS rows, md5(coalesce(string_agg(h, '' ORDER BY h), '')) AS digest
        FROM (SELECT md5((to_jsonb(r)-%s::text[])::text) AS h FROM {} r {}) checked
    """).format(sql.Identifier('public', name), predicate), (list(ignored), *parameters)).fetchone()
        for name, ignored, predicate, parameters in shapes}


def _review_runs(connection):
    _reject(connection, """
        SELECT 1 FROM internal_cycle_review_runs r
        JOIN organization_assessment_assignments a ON a.id=r.assignment_id
        LEFT JOIN assessments current ON current.assignment_id=r.assignment_id
        LEFT JOIN m5_cycles old ON old.cycle_id=r.cycle_id
        WHERE (current.assessment_id IS NOT NULL AND old.id IS NOT NULL)
           OR (r.owner_user_id IS NOT NULL AND r.owner_user_id<>a.recipient_user_id)
           OR (current.assessment_id IS NOT NULL AND r.cycle_id IS NOT NULL AND r.cycle_id<>current.assessment_id)
           OR (current.assessment_id IS NULL AND (old.id IS NULL
               OR old.assignment_id IS DISTINCT FROM a.id
               OR old.owner_user_id IS DISTINCT FROM a.recipient_user_id
               OR old.organization_id IS DISTINCT FROM a.organization_id))
        LIMIT 1
    """, 'REVIEW_SOURCE_UNKNOWN')
    return [row['run_no'] for row in connection.execute("""
        SELECT r.run_no FROM internal_cycle_review_runs r
        JOIN m5_cycles old ON old.cycle_id=r.cycle_id AND old.assignment_id=r.assignment_id
        ORDER BY r.run_no
    """)]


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
            raise ValueError('LEGACY04_OBSERVATION_SOURCE_UNKNOWN')
    return list(observations)


def _mixed_plan(connection, tables):
    _reject(connection, """
        SELECT 1 FROM m5_assessment_situations s
        LEFT JOIN m5_cycle_sessions session ON session.id=s.session_db_id
        LEFT JOIN m5_cycles cycle ON cycle.id=s.cycle_db_id
        WHERE cycle.id IS NULL OR session.id IS NULL OR session.cycle_db_id<>cycle.id
          OR EXISTS (SELECT 1 FROM assessment_situations a WHERE a.situation_id=s.assessment_situation_id)
        LIMIT 1
    """, 'LEGACY_AS_SOURCE_UNKNOWN')
    _reject(connection, """
        SELECT 1 FROM m5_cycle_time_intervals i JOIN m5_cycle_sessions s ON s.id=i.session_db_id
        WHERE s.cycle_db_id<>i.cycle_db_id LIMIT 1
    """, 'LEGACY_INTERVAL_SCOPE_MISMATCH')
    _reject(connection, """
        SELECT 1 FROM assessment_stage_runs r
        LEFT JOIN user_sessions s ON s.id=r.session_id
        LEFT JOIN assessment_preparation_jobs j ON j.id=r.preparation_job_id
        WHERE (s.id IS NULL)=(j.id IS NULL)
           OR (r.session_id IS NOT NULL AND s.id IS NULL)
           OR (r.preparation_job_id IS NOT NULL AND j.id IS NULL) LIMIT 1
    """, 'STAGE_SOURCE_UNKNOWN')
    _reject(connection, """
        SELECT 1 FROM m5_qa_evidence e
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
        _reject(connection, """SELECT 1 FROM system_logs l LEFT JOIN user_sessions s ON s.id=l.session_id
            WHERE l.session_id IS NOT NULL AND (s.id IS NULL OR s.user_id IS DISTINCT FROM l.user_id)
            LIMIT 1""", 'SESSION_LOG_ATTRIBUTION_REQUIRED')
    return _review_runs(connection), _observation_ids(connection, tables)


def _rewrite_mixed_tables(connection, mixed, tables):
    from Api.database import ensure_case_version_protection, ensure_execution_snapshot_guards

    reviews, observations = mixed
    for name in ('internal_cycle_review_pending', 'internal_cycle_review_files', 'internal_cycle_review_events',
                 'internal_cycle_review_content', 'internal_cycle_review_runs'):
        connection.execute(sql.SQL('DELETE FROM {} WHERE run_no=ANY(%s::text[])').format(sql.Identifier(name)),
                           (reviews,))
    connection.execute('DELETE FROM preparation_observations WHERE id=ANY(%s::bigint[])', (observations,))
    connection.execute('DELETE FROM assessment_stage_runs WHERE session_id IS NOT NULL')
    connection.execute('ALTER TABLE assessment_stage_runs DROP CONSTRAINT assessment_stage_runs_subject_check, '
                       'DROP COLUMN session_id RESTRICT, ALTER COLUMN preparation_job_id SET NOT NULL')
    connection.execute('DELETE FROM m5_qa_evidence WHERE assessment_situation_id IS NOT NULL')
    connection.execute('ALTER TABLE m5_qa_evidence DROP COLUMN assessment_situation_id RESTRICT, '
                       'ALTER COLUMN case_version_id SET NOT NULL')
    if 'system_logs' in tables:
        connection.execute('ALTER TABLE system_logs DROP COLUMN session_id RESTRICT')
    ensure_execution_snapshot_guards(connection)
    ensure_case_version_protection(connection)


def _check_mixed_foreign_keys(connection):
    children = {'internal_cycle_review_runs': {'internal_cycle_review_pending', 'internal_cycle_review_content'},
                'internal_cycle_review_content': {'internal_cycle_review_pending', 'internal_cycle_review_files',
                                                  'internal_cycle_review_events'},
                'internal_cycle_review_pending': set(), 'internal_cycle_review_files': set(),
                'internal_cycle_review_events': set(), 'm5_qa_evidence': set(), 'assessment_stage_runs': set(),
                'preparation_observations': set()}
    for row in connection.execute("""
        SELECT child.relname AS child, parent.relname AS parent, child_schema.nspname AS child_schema
        FROM pg_constraint k JOIN pg_class child ON child.oid=k.conrelid
        JOIN pg_namespace child_schema ON child_schema.oid=child.relnamespace
        JOIN pg_class parent ON parent.oid=k.confrelid
        WHERE k.contype='f' AND parent.relnamespace='public'::regnamespace AND parent.relname=ANY(%s)
    """, (sorted(children),)):
        if row['child_schema'] != 'public' or row['child'] not in children[row['parent']]:
            raise ValueError('LEGACY04_UNEXPECTED_MIXED_FOREIGN_KEY')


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
    telegram = {'educational_channel_operations', 'external_educational_contexts', 'telegram_assessment_subjects'}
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


def _require_synthetic_connection(connection):
    # This release has no entry point for destructive changes to a shared database.
    # Guard creates its own Unix-socket cluster, role and test databases.
    if (connection.info.user != 'p4k_guard'
            or not connection.info.dbname.startswith(('p4k_guard_pytest_', 'legacy04_upgrade_test_'))
            or not connection.info.host.startswith('/')
            or '/tmp/mac-09/guard/pg-' not in connection.info.host
            or connection.info.port != 54904 or connection.info.server_version // 10000 != 16):
        raise ValueError('LEGACY04_SYNTHETIC_GUARD_DATABASE_REQUIRED')


def inspect(connection):
    """Capture source-version and catalog evidence in a separate read-only transaction."""
    _require_synthetic_connection(connection)
    with connection.transaction():
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        connection.execute("SET LOCAL lock_timeout='2s'")
        connection.execute("SET LOCAL statement_timeout='30s'")
        connection.execute('SET LOCAL search_path=public')
        marker = schema_bootstrap.schema_marker(connection)
        tables = _tables(connection)
        version = marker['version'] if marker else schema_bootstrap.VERSION
        return {'marker': marker, 'fingerprint': schema_bootstrap.fingerprint(connection, version=version),
                'tables': sorted(tables), 'retired_tables': sorted(tables & (RETIRED_TABLES | M8_RETIRED_TABLES))}


def migrate(connection):
    """Run on a prepared, isolated source database with the application stopped."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError('LEGACY04_REQUIRES_OWN_TRANSACTION')
    baseline = inspect(connection)
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='2s'")
        connection.execute("SET LOCAL statement_timeout='30s'")
        connection.execute('SET LOCAL search_path=public')
        connection.execute('SELECT pg_advisory_xact_lock(8044001)')
        _reject(connection, """SELECT 1 FROM pg_stat_activity WHERE datname=current_database()
            AND pid<>pg_backend_pid() AND backend_type='client backend' LIMIT 1""", 'DATABASE_CLIENTS_PRESENT')
        tables = _tables(connection)
        marker = schema_bootstrap.schema_marker(connection)
        if marker is not None and marker['version'] == schema_bootstrap.VERSION:
            schema_bootstrap.check_schema(connection)
            if tables & (RETIRED_TABLES | M8_RETIRED_TABLES | UNCLASSIFIED_TABLES):
                raise ValueError('LEGACY04_LEGACY_TABLE_IN_TARGET')
            return {'state': 'already_current'}
        if (marker is None or marker['version'] != 1
                or marker['source_hash'] != schema_bootstrap.source_hash(schema_bootstrap.LEGACY_BASE)
                or not marker['schema_hash']):
            raise ValueError('LEGACY04_UNTRACKED_SOURCE_SCHEMA')
        connection.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(sql.SQL(', ').join(
            sql.Identifier('public', name) for name in sorted(tables))))
        if (tables != _tables(connection) or sorted(tables) != baseline['tables'] or marker != baseline['marker']
                or marker['schema_hash'] != baseline['fingerprint']
                or marker['schema_hash'] != schema_bootstrap.fingerprint(connection, version=1)):
            raise ValueError('LEGACY04_SOURCE_SCHEMA_CHANGED')
        _reject(connection, """SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal AND t.tgenabled<>'O'
            LIMIT 1""", 'SOURCE_TRIGGER_NOT_ENABLED')
        if tables & UNCLASSIFIED_TABLES:
            raise ValueError('LEGACY04_UNCLASSIFIED_HISTORICAL_TABLE')
        required = {'assessments', 'm5_cycles', 'm5_cycle_sessions', 'm5_cycle_time_intervals',
                    'm5_assessment_situations', 'user_sessions', 'm5_qa_evidence', 'assessment_stage_runs',
                    'preparation_observations', 'internal_cycle_review_runs'}
        if not required <= tables:
            raise ValueError('LEGACY04_INCOMPLETE_SOURCE_SCHEMA')
        _upgrade_telegram_generation_index(connection, tables)
        _check_preserved_telegram(connection, tables)
        mixed = _mixed_plan(connection, tables)
        cleanup = legacy_cleanup_ac8.plan(connection, retired_review_runs=mixed[0],
                                          retired_observation_ids=mixed[1])
        _check_mixed_foreign_keys(connection)
        before = _fingerprints(connection, tables, cleanup, mixed)
        retired_counts = {name: connection.execute(sql.SQL('SELECT count(*) AS rows FROM {}').format(
            sql.Identifier('public', name))).fetchone()['rows'] for name in sorted(RETIRED_TABLES & tables)}
        m8 = legacy_cleanup_m8.migrate(connection)
        _rewrite_mixed_tables(connection, mixed, tables)
        removed = _drop_retired_tables(connection, tables & RETIRED_TABLES)
        ac8 = legacy_cleanup_ac8.apply(connection, cleanup)
        remaining = _tables(connection)
        _check_preserved_telegram(connection, remaining)
        if (remaining & (RETIRED_TABLES | M8_RETIRED_TABLES | UNCLASSIFIED_TABLES)
                or _fingerprints(connection, tables, cleanup, mixed) != before):
            raise ValueError('LEGACY04_PROTECTED_DATA_OR_SCHEMA_CHANGED')
        digest = schema_bootstrap.fingerprint(connection)
        connection.execute('UPDATE app_bootstrap SET version=%s, source_hash=%s, schema_hash=%s',
                           (schema_bootstrap.VERSION, schema_bootstrap.source_hash(), digest))
        return {'state': 'migrated', 'removed_tables': removed, 'removed_table_rows': retired_counts,
                'schema_hash': digest, 'ac8': ac8, 'm8': m8}
