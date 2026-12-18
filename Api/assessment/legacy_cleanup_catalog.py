"""Catalog evidence used by the LEGACY-04 plan and its versioned schema contract."""

import hashlib
import json
from pathlib import Path


_CONTRACT = Path(__file__).resolve().parents[2] / 'database/bootstrap/v2/legacy04-contract.json'


def foreign_keys(connection, parent_schema='public', tables=None):
    return connection.execute("""
        SELECT child_ns.nspname AS child_schema, child.relname AS child,
               parent_ns.nspname AS parent_schema, parent.relname AS parent, k.conname AS name,
               ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS col(num, pos)
                     JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=col.num ORDER BY col.pos) AS columns,
               ARRAY(SELECT a.attname FROM unnest(k.confkey) WITH ORDINALITY AS col(num, pos)
                     JOIN pg_attribute a ON a.attrelid=k.confrelid AND a.attnum=col.num ORDER BY col.pos) AS target_columns,
               ARRAY(SELECT a.attname FROM unnest(k.confdelsetcols) AS col(num)
                     JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=col.num ORDER BY a.attname) AS delete_set_columns,
               k.confdeltype AS on_delete, k.confupdtype AS on_update, k.confmatchtype AS match,
               k.convalidated AS validated, k.condeferrable AS deferrable, k.condeferred AS deferred
        FROM pg_constraint k JOIN pg_class child ON child.oid=k.conrelid
        JOIN pg_namespace child_ns ON child_ns.oid=child.relnamespace
        JOIN pg_class parent ON parent.oid=k.confrelid
        JOIN pg_namespace parent_ns ON parent_ns.oid=parent.relnamespace
        WHERE k.contype='f' AND (%s::text IS NULL OR parent_ns.nspname=%s::text)
          AND (%s::text[] IS NULL OR parent.relname=ANY(%s::text[]))
        ORDER BY parent_ns.nspname, parent.relname, child_ns.nspname, child.relname, k.conname
    """, (parent_schema, parent_schema, tables, tables)).fetchall()


def triggers(connection, schema='public'):
    rows = connection.execute("""
        SELECT c.relname AS relation, t.tgname AS name, t.tgenabled AS enabled,
               pg_get_triggerdef(t.oid) AS command, n.nspname AS function_schema, f.proname AS function,
               f.prosrc AS body, f.prosecdef AS security_definer, f.proconfig AS configuration,
               l.lanname AS language
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace s ON s.oid=c.relnamespace
        JOIN pg_proc f ON f.oid=t.tgfoid JOIN pg_namespace n ON n.oid=f.pronamespace
        JOIN pg_language l ON l.oid=f.prolang
        WHERE s.nspname=%s AND NOT t.tgisinternal ORDER BY c.relname,t.tgname
    """, (schema,)).fetchall()
    return [{**{key: value for key, value in row.items() if key != 'body'},
             'body_sha256': hashlib.sha256(row['body'].encode()).hexdigest()} for row in rows]


def target_catalog(connection):
    """Names and invariants of the installed schema, independent of stored marker and data."""
    columns = connection.execute("""
        SELECT c.relname AS relation, a.attname AS name, format_type(a.atttypid,a.atttypmod) AS type,
               a.attnotnull AS required, a.attidentity AS identity, a.attgenerated AS generated,
               pg_get_expr(d.adbin,d.adrelid) AS default
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
          AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attname
    """).fetchall()
    constraints = connection.execute("""
        SELECT c.relname AS relation, k.contype AS type, pg_get_constraintdef(k.oid) AS definition,
               k.convalidated AS validated, k.condeferrable AS deferrable, k.condeferred AS deferred
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        WHERE c.relnamespace='public'::regnamespace ORDER BY c.relname,k.contype,pg_get_constraintdef(k.oid)
    """).fetchall()
    indexes = connection.execute("""
        SELECT c.relname AS relation, i.indisunique AS unique, i.indisvalid AS valid, i.indisready AS ready,
               i.indnullsnotdistinct AS nulls_not_distinct, a.amname AS method,
               pg_get_expr(i.indpred,i.indrelid) AS predicate, i.indnkeyatts AS key_columns,
               ARRAY(SELECT pg_get_indexdef(i.indexrelid,key,true) FROM generate_series(1,i.indnatts) key) AS columns
        FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_class idx ON idx.oid=i.indexrelid
        JOIN pg_am a ON a.oid=idx.relam WHERE c.relnamespace='public'::regnamespace
        ORDER BY c.relname,i.indisunique,columns,predicate
    """).fetchall()
    return {'columns': columns, 'constraints': constraints, 'indexes': indexes, 'triggers': triggers(connection)}


def load_contract():
    return json.loads(_CONTRACT.read_text(encoding='utf-8'))


def _encoded(row):
    return json.dumps(row, sort_keys=True, separators=(',', ':'))


def _differences(expected, actual):
    expected_by_value = {_encoded(row): row for row in expected}
    actual_by_value = {_encoded(row): row for row in actual}
    return {
        'unexpected': [actual_by_value[key] for key in sorted(actual_by_value.keys() - expected_by_value.keys())],
        'missing': [expected_by_value[key] for key in sorted(expected_by_value.keys() - actual_by_value.keys())],
    }


def source_evidence(connection, tables, touched, report02):
    contract = load_contract()

    def relevant(edge):
        source = edge['child_schema'] == 'public' and edge['child'] in touched
        target = edge['parent_schema'] == 'public' and edge['parent'] in touched
        optional_report = (edge['child_schema'] == 'public' and edge['child'] in report02
                           or edge['parent_schema'] == 'public' and edge['parent'] in report02)
        return (source or target) and not optional_report

    # Read across schemas. A child in another schema can still delete or update
    # its rows through an FK referencing a public parent in the approved plan.
    incoming = [edge for edge in foreign_keys(connection, parent_schema=None) if relevant(edge)]
    expected = [edge for edge in contract['source_foreign_keys'] if relevant(edge)
                and edge['parent'] in tables and edge['child'] in tables]
    observed_guards = [row for row in triggers(connection) if row['relation'] not in report02]
    expected_guards = [row for row in contract['source_triggers'] if row['relation'] in tables]
    differences = {'foreign_keys': _differences(expected, incoming),
                   'triggers': _differences(expected_guards, observed_guards)}
    for row in differences['triggers']['unexpected'][:]:
        legacy = contract.get('pre_362_telegram_trigger')
        if (row == legacy and any(item['relation'] == row['relation'] and item['name'] == row['name']
                                  for item in differences['triggers']['missing'])
                and not connection.execute("""SELECT 1 FROM pg_attribute
                    WHERE attrelid=to_regclass('public.external_educational_contexts')
                      AND attname='archived_at' AND NOT attisdropped""").fetchone()):
            differences['triggers']['unexpected'].remove(row)
            differences['triggers']['missing'] = [item for item in differences['triggers']['missing']
                                                  if (item['relation'], item['name']) != (row['relation'], row['name'])]
    retired_relations = _source_retired_relation_differences(connection, contract['source_retired_relations'])
    return {'foreign_keys': incoming, 'triggers': observed_guards, 'differences': differences,
            'retired_relation_differences': retired_relations}


def _catalog_hashes(connection):
    observed = {}
    for category, rows in target_catalog(connection).items():
        groups = {}
        for row in rows:
            groups.setdefault(row['relation'], []).append(_encoded(row))
        for relation, values in groups.items():
            observed.setdefault(relation, {})[category] = hashlib.sha256('\n'.join(sorted(values)).encode()).hexdigest()
    return observed


def _source_retired_relation_differences(connection, expected):
    # These optional legacy tables were installed by former runtime writers.
    # Their exact definitions must match independently of the v1 marker.
    relations = connection.execute("""
        SELECT c.relname AS relation, c.relkind='r' AND c.relpersistence='p' AND c.reloftype=0
            AND NOT EXISTS (SELECT 1 FROM pg_inherits i WHERE c.oid IN (i.inhparent,i.inhrelid))
            AND NOT EXISTS (
                SELECT 1 FROM pg_depend d JOIN pg_class s ON s.oid=d.objid AND s.relkind='S'
                WHERE d.classid='pg_class'::regclass AND d.refclassid='pg_class'::regclass
                  AND d.refobjid=c.oid AND d.deptype IN ('a','i')
            ) AND NOT EXISTS (
                SELECT 1 FROM pg_publication_tables p WHERE p.schemaname='public' AND p.tablename=c.relname
            ) AS ordinary_table
        FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(%s::text[])
        ORDER BY c.relname
    """, (sorted(expected),)).fetchall()
    if not relations:
        return []
    observed = _catalog_hashes(connection)
    differences = []
    for row in relations:
        name = row['relation']
        actual = observed.get(name)
        if not row['ordinary_table'] or actual != expected[name]:
            differences.append({**row, 'observed': actual})
    return differences


def verify_target(connection):
    """Compare against the independently installed v2 contract before stamping its marker."""
    observed = _catalog_hashes(connection)
    expected = load_contract()['target_tables']
    relations = set(observed) | set(expected)
    differences = [name for name in sorted(relations) if observed.get(name) != expected.get(name)]
    if differences:
        raise ValueError(f'LEGACY04_TARGET_SCHEMA_CONTRACT: {", ".join(differences)}')
    if disabled_foreign_key_triggers(connection):
        raise ValueError('LEGACY04_TARGET_FOREIGN_KEY_TRIGGER_CONTRACT')


def disabled_foreign_key_triggers(connection):
    return connection.execute("""
        SELECT child_ns.nspname AS child_schema, child.relname AS child, k.conname AS constraint_name,
               parent_ns.nspname AS parent_schema, parent.relname AS parent,
               n.nspname AS trigger_schema, c.relname AS trigger_table,
               p.proname AS action, t.tgenabled AS enabled
        FROM pg_trigger t JOIN pg_constraint k ON k.oid=t.tgconstraint AND k.contype='f'
        JOIN pg_class child ON child.oid=k.conrelid JOIN pg_namespace child_ns ON child_ns.oid=child.relnamespace
        JOIN pg_class parent ON parent.oid=k.confrelid JOIN pg_namespace parent_ns ON parent_ns.oid=parent.relnamespace
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE t.tgisinternal AND t.tgenabled NOT IN ('O','A')
          AND (child_ns.nspname='public' OR parent_ns.nspname='public')
        ORDER BY child_schema,child,constraint_name,trigger_schema,trigger_table,action
    """).fetchall()


def ddl_dependents(connection, retired_tables, retired_columns):
    # PostgreSQL records view/rule and compiled-function dependencies outside the FK catalog.
    return connection.execute("""
        SELECT c.relname AS relation, a.attname AS column_name,
               pg_describe_object(d.classid,d.objid,d.objsubid) AS dependent
        FROM pg_depend d JOIN pg_class c ON c.oid=d.refobjid
        LEFT JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=d.refobjsubid
        WHERE d.refclassid='pg_class'::regclass AND c.relnamespace='public'::regnamespace
          AND d.classid IN ('pg_rewrite'::regclass,'pg_proc'::regclass)
          AND (c.relname=ANY(%s::text[]) OR (c.relname||'.'||a.attname)=ANY(%s::text[]))
        ORDER BY relation,column_name,dependent
    """, (sorted(retired_tables), sorted(f'{relation}.{column}' for relation, columns in retired_columns.items()
                                        for column in columns))).fetchall()
