"""Переход LEGACY-04 от смешанного M8 к M8, принадлежащему Assessment."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from psycopg import sql

from Api.assessment.legacy_cleanup_catalog import foreign_keys
from Api.m5_case_runtime import checksum
from Api.m8_results import _integrity


_INVENTORY = Path(__file__).resolve().parents[2] / 'docs/evc/tasks/p4k-legacy-03/inventory.sql'
_SHARED = (
    ('m8_report_access_events', ()),
    ('m8_reports', ()),
    ('m8_result_revisions', ('calculation_id', 'c46_revision_id')),
    ('m8_results', ('cycle_db_id',)),
)

# Source DDL at 2734d5f4. NO ACTION and RESTRICT are intentional.
_SHARED_FOREIGN_KEYS = (
    ('m8_results', 'assessment_id', 'assessments', 'assessment_id', 'a'),
    ('m8_result_revisions', 'results_id', 'm8_results', 'id', 'a'),
    ('m8_result_revisions', 'created_by', 'users', 'id', 'a'),
    ('m8_reports', 'result_revision_id', 'm8_result_revisions', 'id', 'a'),
    ('m8_reports', 'created_by', 'users', 'id', 'a'),
    ('m8_report_access_events', 'report_id', 'm8_reports', 'id', 'r'),
    ('m8_report_access_events', 'user_id', 'users', 'id', 'r'),
)
_HISTORICAL_FOREIGN_KEYS = (
    ('m8_results', 'cycle_db_id', 'm5_cycles', 'id', 'a'),
    ('m8_result_revisions', 'calculation_id', 'm6_cycle_calculations', 'id', 'a'),
    ('m8_result_revisions', 'c46_revision_id', 'm7_c46_revisions', 'id', 'a'),
    ('m8_report_corrections', 'candidate_id', 'm8_report_correction_candidates', 'id', 'a'),
    ('m8_report_corrections', 'previous_report_id', 'm8_reports', 'id', 'a'),
    ('m8_report_corrections', 'report_id', 'm8_reports', 'id', 'a'),
    ('m8_report_correction_candidates', 'expected_report_id', 'm8_reports', 'id', 'a'),
    ('m8_report_correction_candidates', 'result_revision_id', 'm8_result_revisions', 'id', 'a'),
    ('m8_published_reports', 'report_id', 'm8_reports', 'id', 'a'),
    ('m8_result_keys', 'result_revision_id', 'm8_result_revisions', 'id', 'a'),
)
_HISTORY_GUARDS = {
    'prevent_m8_history_change': 'M8 history is immutable',
    'prevent_m8_report_access_history_change': 'M8 report access history is immutable',
    'prevent_m8_correction_history_change': 'M8 correction history is immutable',
}
_LEGACY_KEYS = {
    'm8_result_keys': ('cycle_db_id', 'request_key'),
    'm8_published_reports': ('cycle_db_id',),
    'm8_report_correction_candidates': ('id',),
    'm8_report_corrections': ('id',),
}
_ACCESS_KEYS = (('cycle_db_id', 'user_id'), ('cycle_db_id',), ('access_revision_id', 'user_id'), ('id',))
_LEGACY_TABLES = ('m8_report_corrections', 'm8_report_correction_candidates', 'm8_published_reports', 'm8_result_keys')
_ACCESS_TABLES = (
    'm8_cycle_report_recipients', 'm8_cycle_report_access', 'm8_report_access_recipients', 'm8_report_access_revisions',
)
_BOUND_TABLES = (
    'm5_cycles', 'm6_cycle_calculations', 'm7_c46_revisions', 'assessments',
    'assessment_personalized_profiles', 'assessment_program_definitions', 'organization_assessment_assignments',
    'organization_assessment_source_bindings', 'questionnaire_response_revisions',
)


def _exists(connection, relation):
    return connection.execute(
        'SELECT to_regclass(format(\'%%I.%%I\', current_schema(), %s::text)) IS NOT NULL AS present', (relation,),
    ).fetchone()['present']


def _has_column(connection, relation, column):
    return connection.execute('''SELECT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema=current_schema() AND table_name=%s AND column_name=%s
    ) AS present''', (relation, column)).fetchone()['present']


def _qualified(schema, relation):
    return sql.Identifier(schema, relation)


def _fingerprints(connection, schema, relation, removed_columns):
    rows = connection.execute(sql.SQL('''SELECT id::text AS identity,
        encode(sha256(convert_to((to_jsonb(row) - %s::text[])::text, 'UTF8')), 'hex') AS digest
        FROM {} AS row''').format(_qualified(schema, relation)), (list(removed_columns),)).fetchall()
    return {row['identity']: row['digest'] for row in rows}


def _verify_payloads(connection):
    for row in connection.execute('''SELECT r.assessment_id, v.payload_json, v.payload_checksum
        FROM m8_result_revisions v JOIN m8_results r ON r.id=v.results_id'''):
        if row['assessment_id'] is None:
            _integrity(row['payload_json'], row['payload_checksum'])
        elif checksum(row['payload_json']) != row['payload_checksum']:
            raise ValueError('LEGACY04_M8_ASSESSMENT_RESULTS_CHECKSUM')
    for row in connection.execute('''SELECT c67_json, c67_checksum, target_profile_json, target_profile_checksum
        FROM m8_reports'''):
        _integrity(row['c67_json'], row['c67_checksum'])
        if row['target_profile_json'] is not None:
            _integrity(row['target_profile_json'], row['target_profile_checksum'])


def _access_tables(connection):
    plain = tuple(name for name in _ACCESS_TABLES if _exists(connection, name))
    archived = tuple(name + '_legacy_audit' for name in _ACCESS_TABLES if _exists(connection, name + '_legacy_audit'))
    if (plain and len(plain) != len(_ACCESS_TABLES) or archived and len(archived) != len(_ACCESS_TABLES)
            or plain and archived):
        raise ValueError('LEGACY04_REPORT02_UNKNOWN_LAYOUT')
    return plain or archived


def _verify_report02(connection, tables, mapping_column):
    if mapping_column and not tables and connection.execute('''SELECT 1 FROM questionnaire_response_revisions
        WHERE recipient_mapping_json IS NOT NULL LIMIT 1''').fetchone():
        raise ValueError('LEGACY04_REPORT02_UNOWNED_MAPPING')
    if not tables:
        return
    cycle_member, cycle_access, access_member, access = map(sql.Identifier, tables)
    wrong_scope = connection.execute(sql.SQL('''
        WITH invalid AS (
            SELECT 1 FROM {} f
            LEFT JOIN m5_cycles c ON c.id=f.cycle_db_id
            LEFT JOIN {} a ON a.id=f.access_revision_id
            WHERE c.id IS NULL OR c.owner_user_id IS DISTINCT FROM f.participant_user_id
               OR c.organization_id IS DISTINCT FROM f.organization_id
               OR (f.access_revision_id IS NOT NULL AND (
                   a.id IS NULL OR a.organization_id IS DISTINCT FROM f.organization_id
                   OR a.assignment_ref IS DISTINCT FROM f.assignment_ref))
            UNION ALL
            SELECT 1 FROM {} a
            LEFT JOIN questionnaire_response_revisions q ON q.id=a.questionnaire_revision_id
            WHERE q.id IS NULL OR q.organization_id IS DISTINCT FROM a.organization_id
               OR q.assignment_ref IS DISTINCT FROM a.assignment_ref
               OR NOT EXISTS (SELECT 1 FROM {} f WHERE f.access_revision_id=a.id)
            UNION ALL
            SELECT 1 FROM {} member LEFT JOIN {} f ON f.cycle_db_id=member.cycle_db_id
            WHERE f.cycle_db_id IS NULL
            UNION ALL
            SELECT 1 FROM {} member LEFT JOIN {} a ON a.id=member.access_revision_id
            WHERE a.id IS NULL
        ) SELECT 1 FROM invalid LIMIT 1''').format(
        cycle_access, access, access, cycle_access, cycle_member, cycle_access, access_member, access,
    )).fetchone()
    if wrong_scope:
        raise ValueError('LEGACY04_REPORT02_UNKNOWN_OWNERSHIP')
    if mapping_column and connection.execute(sql.SQL('''SELECT 1 FROM questionnaire_response_revisions q
        WHERE q.recipient_mapping_json IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM {} a WHERE a.questionnaire_revision_id=q.id)
        LIMIT 1''').format(access)).fetchone():
        raise ValueError('LEGACY04_REPORT02_UNOWNED_MAPPING')


def _report02_assignment_conflicts(connection, tables):
    if not tables:
        return []
    _, cycle_access, _, access = tables
    rows = connection.execute(sql.SQL('''
        WITH shared_sources AS (
            SELECT id AS assignment_id, questionnaire_revision_id, NULL::bigint AS binding_id
            FROM organization_assessment_assignments WHERE questionnaire_revision_id IS NOT NULL
            UNION ALL
            SELECT assignment_id, questionnaire_revision_id, id FROM organization_assessment_source_bindings
        )
        SELECT a.id::text AS row_key, a.questionnaire_revision_id::text AS questionnaire_revision_id,
               assignment.id::text AS assignment_id, binding.id::text AS binding_id
        FROM {} a
        JOIN shared_sources source USING (questionnaire_revision_id)
        JOIN organization_assessment_assignments assignment ON assignment.id=source.assignment_id
        LEFT JOIN organization_assessment_source_bindings binding ON binding.id=source.binding_id
        WHERE assignment.organization_id IS DISTINCT FROM a.organization_id
           OR assignment.assignment_ref IS DISTINCT FROM a.assignment_ref
           OR binding.specialist_preparation_binding_json IS NOT NULL
           OR EXISTS (SELECT 1 FROM assessments assessment WHERE assessment.assignment_id=assignment.id)
           OR NOT EXISTS (
               SELECT 1 FROM {} frozen
               JOIN m5_cycles cycle ON cycle.id=frozen.cycle_db_id
               JOIN assessment_personalized_profiles profile ON profile.id=cycle.personalized_profile_id
               WHERE frozen.access_revision_id=a.id AND frozen.assignment_ref=assignment.assignment_ref
                 AND cycle.assignment_id=assignment.id AND cycle.usage_scope='assessment'
                 AND (cycle.organization_id, cycle.owner_user_id)=(assignment.organization_id, assignment.recipient_user_id)
                 AND (profile.organization_id, profile.user_id)=(assignment.organization_id, assignment.recipient_user_id)
                 AND cycle.profile_ref_json->>'id'='assessment_personalized_profiles:' || profile.id::text
                 AND cycle.profile_ref_json->>'checksum'=profile.checksum
                 AND cycle.profile_ref_json->>'version'='1'
                 AND (binding.id IS NULL OR (binding.assessment_configuration_id, binding.role_profile_version_id) =
                      (profile.assessment_configuration_id, profile.role_profile_version_id)))
        ORDER BY a.id, assignment.id, binding.id
    ''').format(sql.Identifier(access), sql.Identifier(cycle_access))).fetchall()
    return [{'relation': access, 'ownership': 'UNKNOWN', 'diagnostic': 'report02_shared_assignment_unproven', **row}
            for row in rows]


def _remove_legacy_rows(connection, schema, ownership, preserved):
    counts = {}
    for relation, columns in _SHARED:
        keys = [identity for identity, source in ownership[relation].items() if source == 'LEGACY']
        target = _qualified(schema, relation)
        trigger = sql.Identifier(f'immutable_{relation}')
        if not keys:
            counts[relation] = 0
            continue
        ids = [int(value) for value in keys] if relation == 'm8_report_access_events' else [UUID(value) for value in keys]
        connection.execute(sql.SQL('ALTER TABLE {} DISABLE TRIGGER {}').format(target, trigger))
        deleted = connection.execute(sql.SQL('DELETE FROM {} WHERE id=ANY(%s)').format(target), (ids,)).rowcount
        connection.execute(sql.SQL('ALTER TABLE {} ENABLE TRIGGER {}').format(target, trigger))
        if deleted != len(keys) or _fingerprints(connection, schema, relation, columns) != preserved[relation]:
            raise ValueError(f'LEGACY04_M8_UNEXPECTED_DELETE: {relation}')
        counts[relation] = deleted
    return counts


def _report02_foreign_keys(tables):
    if not tables:
        return ()
    member_of_cycle, frozen_access, member_of_revision, access_revision = tables
    return tuple((*link, 'r') for link in (
        (member_of_cycle, 'cycle_db_id', 'm5_cycles', 'id'),
        (member_of_cycle, 'user_id', 'users', 'id'),
        (frozen_access, 'cycle_db_id', 'm5_cycles', 'id'),
        (frozen_access, 'access_revision_id', access_revision, 'id'),
        (frozen_access, 'participant_user_id', 'users', 'id'),
        (frozen_access, 'organization_id', 'organizations', 'id'),
        (member_of_revision, 'access_revision_id', access_revision, 'id'),
        (member_of_revision, 'user_id', 'users', 'id'),
        (access_revision, 'questionnaire_revision_id', 'questionnaire_response_revisions', 'id'),
        (access_revision, 'organization_id', 'organizations', 'id'),
        (access_revision, 'confirmed_by_user_id', 'users', 'id'),
    ))


def _foreign_keys(connection, schema, tables, outbound_tables):
    return [edge for edge in foreign_keys(connection, parent_schema=None)
            if (edge['parent_schema'] == schema and edge['parent'] in tables
                or edge['child_schema'] == schema and edge['child'] in outbound_tables)]


def _foreign_key_issues(observed, schema, expected):
    remaining = Counter((child, (column,), parent, (target_column,), action)
                        for child, column, parent, target_column, action in expected)
    issues = []
    for row in observed:
        key = (row['child'], tuple(row['columns']), row['parent'], tuple(row['target_columns']), row['on_delete'])
        if (row['child_schema'] != schema or row['parent_schema'] != schema or not remaining[key]
                or row['on_update'] != 'a' or row['match'] != 's' or not row['validated']
                or row['deferrable'] or row['deferred'] or row['delete_set_columns']):
            child = f"{row['child_schema']}.{row['child']}.{row['name']}"
            issues.append(f'LEGACY04_M8_UNEXPECTED_FOREIGN_KEY: {child} ({row["on_delete"]})')
        else:
            remaining[key] -= 1
    for (child, columns, parent, targets, action), count in remaining.items():
        if count:
            issues.append(f'LEGACY04_M8_MISSING_FOREIGN_KEY: {child}.{columns[0]} → {parent}.{targets[0]} ({action})')
    return issues


def _trigger_guards(connection, schema, tables, access_tables):
    expected = {name: ('prevent_m8_report_access_history_change' if name == 'm8_report_access_events'
                      else 'prevent_m8_history_change') for name, _ in _SHARED}
    expected |= dict.fromkeys(access_tables, 'prevent_m8_report_access_history_change')
    expected |= dict.fromkeys((name for name in ('m8_report_correction_candidates', 'm8_report_corrections')
                              if name in tables), 'prevent_m8_correction_history_change')
    observed = connection.execute("""
        SELECT table_ns.nspname AS table_schema, relation.relname AS table_name, t.tgname AS name,
               t.tgtype, t.tgenabled, t.tgnargs, p.proname, p.pronargs, p.prosrc, p.proconfig,
               p.prosecdef, p.proretset, p.prokind, p.provolatile, p.proisstrict, p.proparallel,
               t.tgqual IS NOT NULL AS conditional, t.tgattr::text AS update_columns,
               t.tgconstraint<>0 OR t.tgoldtable IS NOT NULL OR t.tgnewtable IS NOT NULL AS special,
               lang.lanname, function_ns.nspname AS function_schema, p.prorettype='trigger'::regtype AS returns_trigger
        FROM pg_trigger t JOIN pg_class relation ON relation.oid=t.tgrelid
        JOIN pg_namespace table_ns ON table_ns.oid=relation.relnamespace
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_language lang ON lang.oid=p.prolang
        JOIN pg_namespace function_ns ON function_ns.oid=p.pronamespace
        WHERE NOT t.tgisinternal AND ((table_ns.nspname=%s AND relation.relname=ANY(%s))
            OR (function_ns.nspname=%s AND p.proname='prevent_m8_correction_history_change'))
        ORDER BY table_schema, table_name, name
    """, (schema, list(tables), schema)).fetchall()
    guards = []
    issues = []
    valid = set()
    for row in observed:
        name = row['table_name']
        function = expected.get(name)
        trigger_table = name.removesuffix('_legacy_audit') if name in access_tables else name
        body = ' '.join(row['prosrc'].split())
        if (function is None or name in valid or row['table_schema'] != schema or row['function_schema'] != schema
                or row['name'] != f'immutable_{trigger_table}' or row['proname'] != function
                or body != f"BEGIN RAISE EXCEPTION '{_HISTORY_GUARDS[function]}'; END;"
                or not row['returns_trigger'] or row['tgtype'] != 27 or row['tgenabled'] != 'O'
                or row['conditional'] or row['update_columns'] or row['special']
                or row['tgnargs'] or row['pronargs'] or row['proconfig'] is not None
                or row['prosecdef'] or row['proretset'] or row['proisstrict'] or row['prokind'] != 'f'
                or row['provolatile'] != 'v' or row['proparallel'] != 'u' or row['lanname'] != 'plpgsql'):
            issues.append(f'LEGACY04_M8_UNEXPECTED_TRIGGER: {name}.{row["name"]}')
        else:
            valid.add(name)
        guards.append({**{key: value for key, value in row.items() if key != 'prosrc'},
                       'body_sha256': sha256(row['prosrc'].encode()).hexdigest()})
    issues.extend(f'LEGACY04_M8_MISSING_TRIGGER: {name}' for name in sorted(set(expected) - valid))
    return guards, issues


def _ddl_dependents(connection, schema, retired_tables, retired_columns):
    targets = [(name, None) for name in retired_tables]
    targets.extend((name, column) for name, columns in retired_columns.items() for column in columns)
    names, columns = zip(*targets)
    return connection.execute("""
        SELECT DISTINCT relation.relname AS table_name, target.column_name, object.type, object.identity
        FROM unnest(%s::text[], %s::text[]) AS target(table_name, column_name)
        JOIN pg_class relation ON relation.relname=target.table_name AND relation.relnamespace=to_regnamespace(%s)
        LEFT JOIN pg_attribute a ON a.attrelid=relation.oid AND a.attname=target.column_name AND NOT a.attisdropped
        JOIN pg_depend d ON d.refclassid='pg_class'::regclass AND d.refobjid=relation.oid
                        AND (target.column_name IS NULL OR d.refobjsubid=a.attnum)
        CROSS JOIN LATERAL pg_identify_object(d.classid, d.objid, d.objsubid) AS object
        WHERE d.deptype='n' AND d.classid<>'pg_constraint'::regclass
        ORDER BY table_name, column_name, type, identity
    """, (list(names), list(columns), schema)).fetchall()


def _mutation_rule_issues(connection, schema):
    rules = connection.execute('''SELECT c.relname AS relation, r.rulename AS name
        FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class
        WHERE c.relnamespace=to_regnamespace(%s) AND c.relname=ANY(%s)
        ORDER BY relation,name''', (schema, [name for name, _ in _SHARED])).fetchall()
    events = connection.execute("SELECT evtname AS name FROM pg_event_trigger WHERE evtenabled <> 'D' ORDER BY evtname")
    return ([f'LEGACY04_M8_UNEXPECTED_REWRITE_RULE: {rule["relation"]}.{rule["name"]}' for rule in rules]
            + [f'LEGACY04_M8_UNEXPECTED_EVENT_TRIGGER: {event["name"]}' for event in events])


def _validate_primary_key(connection, schema, name, keys):
    # The key layout belongs to the reviewed historical DDL.
    actual = connection.execute("""
        SELECT ARRAY(SELECT a.attname FROM unnest(pk.conkey) WITH ORDINALITY AS k(num, pos)
                     JOIN pg_attribute a ON a.attrelid=pk.conrelid AND a.attnum=k.num ORDER BY k.pos) AS columns
        FROM pg_constraint pk WHERE pk.contype='p' AND pk.conrelid=to_regclass(format('%%I.%%I',%s::text,%s::text))
    """, (schema, name)).fetchone()
    if actual is None or tuple(actual['columns']) != keys:
        raise ValueError(f'LEGACY04_M8_UNEXPECTED_PRIMARY_KEY: {name}')


def _keyed_fingerprints(connection, schema, name, keys):
    _validate_primary_key(connection, schema, name, keys)
    key = sql.Identifier(keys[0]) if len(keys) == 1 else sql.SQL('jsonb_build_array({})').format(
        sql.SQL(', ').join(map(sql.Identifier, keys)),
    )
    return {row['identity']: row['digest'] for row in connection.execute(sql.SQL('''
        SELECT {}::text AS identity, encode(sha256(convert_to(to_jsonb(row)::text, 'UTF8')), 'hex') AS digest
        FROM {} AS row
    ''').format(key, _qualified(schema, name)))}


def _table_plan(ownership, source, target):
    return {
        'delete_keys': sorted(key for key, value in ownership.items() if value == 'LEGACY'),
        'keep_keys': sorted(key for key, value in ownership.items() if value == 'KEEP'),
        'unknown_keys': sorted(key for key, value in ownership.items() if value == 'UNKNOWN'),
        'rows': len(ownership), 'source_fingerprints': source,
        'target_fingerprints': {key: target[key] for key, value in ownership.items() if value == 'KEEP'},
    }


def _m8_graph_plan(connection, schema, access_tables, mapping_column, report02_valid):
    rows = connection.execute(_INVENTORY.read_text(encoding='utf-8')).fetchall()
    issues = sorted({f"LEGACY04_M8_UNKNOWN_OWNERSHIP: {row['diagnostic'] or row['relation']}"
                     for row in rows if row['ownership'] == 'UNKNOWN'})
    tables = {}
    for name, columns in _SHARED:
        _validate_primary_key(connection, schema, name, ('id',))
        shared = [row for row in rows if row['relation'] == name]
        tables[name] = _table_plan({row['row_key']: row['ownership'] for row in shared},
                                  _fingerprints(connection, schema, name, ()),
                                  _fingerprints(connection, schema, name, columns))
    historical_keys = _LEGACY_KEYS | dict(zip(access_tables, _ACCESS_KEYS))
    for name, keys in historical_keys.items():
        source = _keyed_fingerprints(connection, schema, name, keys)
        unknown = {row['row_key'] for row in rows if row['relation'] == name}
        if name in access_tables and not report02_valid:
            unknown = source.keys()
        tables[name] = _table_plan({key: 'UNKNOWN' if key in unknown else 'LEGACY' for key in source}, source, {})
    if mapping_column:
        name = 'questionnaire_response_revisions'
        _validate_primary_key(connection, schema, name, ('id',))
        source = _fingerprints(connection, schema, name, ())
        tables[name] = _table_plan(dict.fromkeys(source, 'KEEP'), source,
                                   _fingerprints(connection, schema, name, ('recipient_mapping_json',)))
        tables[name]['retired_projection_keys'] = [row['identity'] for row in connection.execute('''
            SELECT id::text AS identity FROM questionnaire_response_revisions
            WHERE recipient_mapping_json IS NOT NULL ORDER BY id
        ''')]
    return tables, issues, [row for row in rows if row['diagnostic'] is not None]


def plan(connection):
    """Return the proposed M8 change and blockers without taking write locks or writing rows."""
    schema = connection.execute('SELECT current_schema() AS name').fetchone()['name']
    evidence = {'schema': schema, 'state': 'transition', 'tables': {}, 'issues': [], 'cross_references': [],
                'foreign_keys': [], 'trigger_guards': [], 'ddl_dependents': [], 'retired_tables': [], 'retired_columns': {}}
    missing_shared = [name for name, _ in _SHARED if not _exists(connection, name)]
    if missing_shared:
        evidence['issues'].append(f'LEGACY04_M8_PARTIAL_SCHEMA: {", ".join(missing_shared)}')
        return evidence
    try:
        access_tables = _access_tables(connection)
    except ValueError as error:
        evidence['issues'].append(str(error))
        return evidence
    mapping_column = _has_column(connection, 'questionnaire_response_revisions', 'recipient_mapping_json')
    if not _has_column(connection, 'm8_results', 'cycle_db_id'):
        if access_tables or any(_exists(connection, name) for name in _LEGACY_TABLES) or mapping_column or any(
            _has_column(connection, 'm8_result_revisions', column) for column in ('calculation_id', 'c46_revision_id')
        ):
            evidence['issues'].append('LEGACY04_M8_PARTIAL_SCHEMA')
        else:
            evidence['state'] = 'already_current'
        return evidence
    required = {name for name, _ in _SHARED} | set(_LEGACY_TABLES) | set(_BOUND_TABLES)
    missing = [name for name in sorted(required) if not _exists(connection, name)]
    if missing:
        evidence['issues'].append(f'LEGACY04_M8_PARTIAL_SCHEMA: {", ".join(missing)}')
        return evidence
    evidence['retired_tables'] = list(_LEGACY_TABLES + access_tables)
    evidence['retired_columns'] = {name: list(columns) for name, columns in _SHARED if columns}
    if mapping_column:
        evidence['retired_columns']['questionnaire_response_revisions'] = ['recipient_mapping_json']
        mapping_type = connection.execute('''SELECT data_type FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='questionnaire_response_revisions'
              AND column_name='recipient_mapping_json' ''').fetchone()['data_type']
        if mapping_type != 'jsonb':
            evidence['issues'].append('LEGACY04_REPORT02_UNKNOWN_MAPPING_TYPE')
    relations = sorted({name for name, _ in _SHARED} | set(evidence['retired_tables']))
    evidence['foreign_keys'] = _foreign_keys(connection, schema, relations,
                                           [name for name, _ in _SHARED] + list(access_tables))
    evidence['issues'].extend(_foreign_key_issues(
        evidence['foreign_keys'], schema, _SHARED_FOREIGN_KEYS + _HISTORICAL_FOREIGN_KEYS + _report02_foreign_keys(access_tables),
    ))
    evidence['trigger_guards'], trigger_issues = _trigger_guards(connection, schema, relations, access_tables)
    evidence['issues'].extend(trigger_issues)
    evidence['issues'].extend(_mutation_rule_issues(connection, schema))
    evidence['ddl_dependents'] = _ddl_dependents(connection, schema, evidence['retired_tables'], evidence['retired_columns'])
    evidence['issues'].extend(f'LEGACY04_M8_UNEXPECTED_SCHEMA_DEPENDENCY: {row["identity"]}'
                              for row in evidence['ddl_dependents'])
    report02_valid = True
    try:
        _verify_report02(connection, access_tables, mapping_column)
    except ValueError as error:
        evidence['issues'].append(str(error))
        report02_valid = False
    assignment_conflicts = _report02_assignment_conflicts(connection, access_tables)
    if assignment_conflicts:
        evidence['issues'].append('LEGACY04_REPORT02_UNPROVEN_SHARED_ASSIGNMENT')
        report02_valid = False
    evidence['cross_references'].extend(assignment_conflicts)
    try:
        _verify_payloads(connection)
    except ValueError as error:
        evidence['issues'].append(str(error))
    try:
        tables, issues, cross = _m8_graph_plan(connection, schema, access_tables, mapping_column, report02_valid)
    except ValueError as error:
        evidence['issues'].append(str(error))
    else:
        evidence['tables'] = tables
        evidence['issues'].extend(issues)
        evidence['cross_references'].extend(cross)
    return evidence


def _raise_blockers(evidence):
    if evidence['issues']:
        raise ValueError('; '.join(evidence['issues']))


def _validate_target_graph(connection, schema):
    shared = [name for name, _ in _SHARED]
    for relation in shared:
        _validate_primary_key(connection, schema, relation, ('id',))
    issues = _foreign_key_issues(_foreign_keys(connection, schema, shared, shared), schema, _SHARED_FOREIGN_KEYS)
    _, trigger_issues = _trigger_guards(connection, schema, shared, ())
    _raise_blockers({'issues': issues + trigger_issues})


def migrate(connection, approved_plan=None):
    """Reconfirm the approved plan while locked before the first row or schema deletion."""
    approved = plan(connection) if approved_plan is None else approved_plan
    _raise_blockers(approved)
    schema = approved['schema']
    if approved['state'] == 'already_current':
        _validate_target_graph(connection, schema)
        return {}
    relations = sorted(set(approved['tables']) | set(_BOUND_TABLES) | set(approved['retired_tables']))
    connection.execute(sql.SQL('LOCK TABLE {} IN ACCESS EXCLUSIVE MODE').format(
        sql.SQL(', ').join(_qualified(schema, name) for name in relations),
    ))
    current = plan(connection)
    _raise_blockers(current)
    if current != approved:
        raise ValueError('LEGACY04_M8_PLAN_CHANGED')
    shared = {name: current['tables'][name] for name, _ in _SHARED}
    ownership = {name: {key: 'LEGACY' for key in table['delete_keys']} for name, table in shared.items()}
    preserved = {name: table['target_fingerprints'] for name, table in shared.items()}
    for name in current['retired_tables']:
        connection.execute(sql.SQL('DROP TABLE {} RESTRICT').format(_qualified(schema, name)))
    connection.execute(sql.SQL('DROP FUNCTION {}() RESTRICT').format(
        _qualified(schema, 'prevent_m8_correction_history_change'),
    ))
    counts = _remove_legacy_rows(connection, schema, ownership, preserved)
    connection.execute('''ALTER TABLE m8_results ALTER COLUMN assessment_id SET NOT NULL,
        DROP CONSTRAINT m8_results_one_source, DROP COLUMN cycle_db_id RESTRICT''')
    connection.execute('''ALTER TABLE m8_result_revisions DROP COLUMN calculation_id RESTRICT,
        DROP COLUMN c46_revision_id RESTRICT''')
    if 'questionnaire_response_revisions' in current['retired_columns']:
        name = 'questionnaire_response_revisions'
        connection.execute('ALTER TABLE questionnaire_response_revisions DROP COLUMN recipient_mapping_json RESTRICT')
        if _fingerprints(connection, schema, name, ()) != current['tables'][name]['target_fingerprints']:
            raise ValueError('LEGACY04_REPORT02_QUESTIONNAIRE_CHANGED')
    for relation, _ in _SHARED:
        if _fingerprints(connection, schema, relation, ()) != preserved[relation]:
            raise ValueError(f'LEGACY04_M8_KEEP_CHANGED: {relation}')
    _validate_target_graph(connection, schema)
    return counts
