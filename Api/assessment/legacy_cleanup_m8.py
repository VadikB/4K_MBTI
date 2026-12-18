"""Переход LEGACY-04 от смешанного M8 к M8, принадлежащему Assessment."""

from pathlib import Path
from uuid import UUID

from psycopg import sql

from Api.m5_case_runtime import checksum
from Api.m8_results import _integrity


_INVENTORY = Path(__file__).resolve().parents[2] / 'docs/evc/tasks/p4k-legacy-03/inventory.sql'
_SHARED = (
    ('m8_report_access_events', ()),
    ('m8_reports', ()),
    ('m8_result_revisions', ('calculation_id', 'c46_revision_id')),
    ('m8_results', ('cycle_db_id',)),
)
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
    rows = connection.execute(sql.SQL('''SELECT id::text AS identity, md5((to_jsonb(row) - %s::text[])::text) AS digest
        FROM {} AS row''').format(_qualified(schema, relation)), (list(removed_columns),)).fetchall()
    return {row['identity']: row['digest'] for row in rows}


def _m8_plan(connection):
    rows = connection.execute(_INVENTORY.read_text(encoding='utf-8')).fetchall()
    unknown = {row['diagnostic'] or row['relation'] for row in rows if row['ownership'] == 'UNKNOWN'}
    if unknown:
        raise ValueError(f'LEGACY04_M8_UNKNOWN_OWNERSHIP: {", ".join(sorted(unknown))}')
    return {
        relation: {row['row_key']: row['ownership'] for row in rows if row['relation'] == relation}
        for relation, _ in _SHARED
    }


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
    member_of_cycle, frozen_access, member_of_revision, access_revision = tables
    expected = {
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
    }
    observed = connection.execute('''SELECT source.relname AS source, a.attname AS source_key,
           target.relname AS target, b.attname AS target_key, fk.convalidated
        FROM pg_constraint fk JOIN pg_class source ON source.oid=fk.conrelid
        JOIN pg_class target ON target.oid=fk.confrelid AND target.relnamespace=source.relnamespace
        JOIN pg_attribute a ON a.attrelid=source.oid AND a.attnum=fk.conkey[1]
        JOIN pg_attribute b ON b.attrelid=target.oid AND b.attnum=fk.confkey[1]
        WHERE fk.contype='f' AND source.relnamespace=to_regnamespace(current_schema())
          AND array_length(fk.conkey,1)=1 AND array_length(fk.confkey,1)=1
          AND source.relname=ANY(%s)''', (list(tables),)).fetchall()
    validated = {
        (row['source'], row['source_key'], row['target'], row['target_key']) for row in observed if row['convalidated']
    }
    if not expected <= validated:
        raise ValueError('LEGACY04_REPORT02_UNVERIFIED_FOREIGN_KEYS')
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
               OR EXISTS (
                   SELECT 1 FROM assessments a_current
                   JOIN organization_assessment_assignments assignment ON assignment.id=a_current.assignment_id
                   LEFT JOIN organization_assessment_source_bindings binding ON binding.assignment_id=assignment.id
                   WHERE assignment.questionnaire_revision_id=a.questionnaire_revision_id
                      OR binding.questionnaire_revision_id=a.questionnaire_revision_id)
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


def _remove_legacy_rows(connection, schema, ownership, preserved):
    counts = {}
    for relation, columns in _SHARED:
        keys = [identity for identity, source in ownership[relation].items() if source == 'LEGACY']
        target = _qualified(schema, relation)
        trigger = sql.Identifier(f'immutable_{relation}')
        triggers = connection.execute('''SELECT t.tgname, t.tgtype, t.tgenabled, p.proname
            FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid=to_regclass(format('%%I.%%I',%s::text,%s::text)) AND NOT t.tgisinternal''',
            (schema, relation),).fetchall()
        function_name = ('prevent_m8_report_access_history_change' if relation == 'm8_report_access_events'
                         else 'prevent_m8_history_change')
        expected = {'tgname': f'immutable_{relation}', 'tgtype': 27, 'tgenabled': 'O', 'proname': function_name}
        if triggers != [expected]:
            raise ValueError(f'LEGACY04_M8_UNEXPECTED_TRIGGER: {relation}')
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


def migrate(connection):
    """Проверить и снять связи M8 до удаления Cycle/C46/calculation. Commit у вызывающего."""
    schema = connection.execute('SELECT current_schema() AS name').fetchone()['name']
    access_tables = _access_tables(connection)
    # На целевой схеме собственная версия и fingerprint проверяются внешней миграцией.
    if not _has_column(connection, 'm8_results', 'cycle_db_id'):
        if access_tables or any(_exists(connection, name) for name in _LEGACY_TABLES) or any(
            _has_column(connection, 'm8_result_revisions', column) for column in ('calculation_id', 'c46_revision_id')
        ) or _has_column(connection, 'questionnaire_response_revisions', 'recipient_mapping_json'):
            raise ValueError('LEGACY04_M8_PARTIAL_SCHEMA')
        return {}
    relations = sorted({name for name, _ in _SHARED} | set(_LEGACY_TABLES) | set(_BOUND_TABLES) | set(access_tables))
    connection.execute(sql.SQL('LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE').format(
        sql.SQL(', ').join(_qualified(schema, name) for name in relations),
    ))
    ownership = _m8_plan(connection)
    _verify_payloads(connection)
    mapping_column = _has_column(connection, 'questionnaire_response_revisions', 'recipient_mapping_json')
    questionnaire_fingerprints = None
    if mapping_column:
        mapping_type = connection.execute('''SELECT data_type FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='questionnaire_response_revisions'
              AND column_name='recipient_mapping_json' ''').fetchone()['data_type']
        if mapping_type != 'jsonb':
            raise ValueError('LEGACY04_REPORT02_UNKNOWN_MAPPING_TYPE')
        questionnaire_fingerprints = _fingerprints(
            connection, schema, 'questionnaire_response_revisions', ('recipient_mapping_json',),
        )
    _verify_report02(connection, access_tables, mapping_column)
    preserved = {
        relation: {
            key: value for key, value in _fingerprints(connection, schema, relation, columns).items()
            if ownership[relation][key] == 'KEEP'
        }
        for relation, columns in _SHARED
    }
    for relation in _LEGACY_TABLES + access_tables:
        connection.execute(sql.SQL('DROP TABLE {} RESTRICT').format(_qualified(schema, relation)))
    connection.execute(sql.SQL('DROP FUNCTION {}() RESTRICT').format(
        _qualified(schema, 'prevent_m8_correction_history_change'),
    ))
    counts = _remove_legacy_rows(connection, schema, ownership, preserved)
    connection.execute('''ALTER TABLE m8_results ALTER COLUMN assessment_id SET NOT NULL,
        DROP CONSTRAINT m8_results_one_source, DROP COLUMN cycle_db_id RESTRICT''')
    connection.execute('''ALTER TABLE m8_result_revisions DROP COLUMN calculation_id RESTRICT,
        DROP COLUMN c46_revision_id RESTRICT''')
    if mapping_column:
        connection.execute('ALTER TABLE questionnaire_response_revisions DROP COLUMN recipient_mapping_json RESTRICT')
        if _fingerprints(connection, schema, 'questionnaire_response_revisions', ()) != questionnaire_fingerprints:
            raise ValueError('LEGACY04_REPORT02_QUESTIONNAIRE_CHANGED')
    for relation, _ in _SHARED:
        if _fingerprints(connection, schema, relation, ()) != preserved[relation]:
            raise ValueError(f'LEGACY04_M8_KEEP_CHANGED: {relation}')
    return counts
