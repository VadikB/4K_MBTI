-- LEGACY-04. Инвентарь PostgreSQL 16 для отдельного согласования TEST.
-- Запускать psql с -X по отдельному допуску, под ролью инвентаризации.
-- Данные прикладных таблиц не читаются. Из app_bootstrap читаются версия и хеши.
\set ON_ERROR_STOP on
\pset pager off
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '60s';

\echo 'Сервер и транзакция'
SELECT current_database() AS database_name,
       current_setting('server_version') AS server_version,
       current_setting('server_version_num') AS server_version_num,
       current_setting('transaction_isolation') AS isolation,
       current_setting('transaction_read_only') AS read_only,
       current_setting('session_replication_role') AS replication_role;

\echo 'Маркер схемы'
WITH marker AS (
    SELECT c.oid, c.relkind, c.relrowsecurity,
           has_schema_privilege(n.oid, 'USAGE') AND (SELECT count(*) FROM pg_attribute a
            WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
              AND (a.attname, a.atttypid) IN (('version', 'int4'::regtype),
                   ('source_hash', 'text'::regtype), ('schema_hash', 'text'::regtype))
              AND has_column_privilege(c.oid, a.attnum, 'SELECT'))=3 AS marker_columns_readable
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relname='app_bootstrap'
)
SELECT count(*)=1 AS marker_present,
       coalesce(bool_and(relkind='r' AND NOT relrowsecurity AND marker_columns_readable), false) AS marker_readable
FROM marker
\gset
\echo 'app_bootstrap присутствует' :marker_present '; доступен для проверки' :marker_readable
\if :marker_readable
    SELECT version,
           CASE WHEN source_hash ~ '^[0-9a-f]{64}$' THEN source_hash END AS source_sha256,
           CASE WHEN schema_hash ~ '^[0-9a-f]{64}$' THEN schema_hash END AS schema_sha256,
           source_hash IS NOT NULL AND source_hash ~ '^[0-9a-f]{64}$' AS source_hash_valid,
           schema_hash IS NOT NULL AND schema_hash ~ '^[0-9a-f]{64}$' AS schema_hash_valid,
           count(*) OVER () AS marker_rows
    FROM ONLY public.app_bootstrap ORDER BY version;
\endif

\echo 'Отношения и колонки'
SELECT n.nspname AS schema_name, c.relname AS relation, c.relkind AS relation_kind,
       c.relpersistence AS persistence, c.relispartition AS partition,
       c.relrowsecurity AS row_security, c.relforcerowsecurity AS force_row_security,
       a.attnum AS ordinal, a.attname AS column_name, format_type(a.atttypid, a.atttypmod) AS type,
       a.attnotnull AS required, a.attidentity AS identity, a.attgenerated AS generated,
       encode(sha256(convert_to(pg_get_expr(d.adbin, d.adrelid), 'UTF8')), 'hex') AS default_sha256
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
LEFT JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
WHERE c.relkind IN ('r', 'p', 'f', 'v', 'm', 'S')
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY schema_name, relation, ordinal;

\echo 'Первичные ключи'
SELECT n.nspname AS schema_name, c.relname AS relation, k.conname AS constraint_name,
       ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS col(num, pos)
             JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=col.num ORDER BY col.pos) AS columns,
       k.convalidated AS validated, k.condeferrable AS deferrable, k.condeferred AS initially_deferred
FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE k.contype='p' AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY schema_name, relation, constraint_name;

\echo 'Внешние ключи, в том числе между схемами'
SELECT cn.nspname AS child_schema, c.relname AS child_relation, k.conname AS constraint_name,
       ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY AS col(num, pos)
             JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=col.num ORDER BY col.pos) AS child_columns,
       pn.nspname AS parent_schema, p.relname AS parent_relation,
       ARRAY(SELECT a.attname FROM unnest(k.confkey) WITH ORDINALITY AS col(num, pos)
             JOIN pg_attribute a ON a.attrelid=k.confrelid AND a.attnum=col.num ORDER BY col.pos) AS parent_columns,
       CASE k.confdeltype WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE'
            WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' ELSE k.confdeltype::text END AS on_delete,
       ARRAY(SELECT a.attname FROM unnest(k.confdelsetcols) WITH ORDINALITY AS col(num, pos)
             JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=col.num ORDER BY col.pos) AS delete_set_columns,
       CASE k.confupdtype WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE'
            WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' ELSE k.confupdtype::text END AS on_update,
       CASE k.confmatchtype WHEN 's' THEN 'SIMPLE' WHEN 'f' THEN 'FULL' WHEN 'p' THEN 'PARTIAL'
            ELSE k.confmatchtype::text END AS match_type,
       k.convalidated AS validated, k.condeferrable AS deferrable, k.condeferred AS initially_deferred
FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
JOIN pg_namespace cn ON cn.oid=c.relnamespace
JOIN pg_class p ON p.oid=k.confrelid
JOIN pg_namespace pn ON pn.oid=p.relnamespace
WHERE k.contype='f' AND ((cn.nspname !~ '^pg_' AND cn.nspname <> 'information_schema')
                        OR (pn.nspname !~ '^pg_' AND pn.nspname <> 'information_schema'))
ORDER BY parent_schema, parent_relation, child_schema, child_relation, constraint_name;

\echo 'Индексы и частичные предикаты'
SELECT n.nspname AS schema_name, c.relname AS relation, idx.relname AS index_name,
       i.indisunique AS unique_index, i.indisvalid AS valid, i.indisready AS ready,
       i.indpred IS NOT NULL AS partial,
       encode(sha256(convert_to(pg_get_indexdef(i.indexrelid), 'UTF8')), 'hex') AS definition_sha256
FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace
JOIN pg_class idx ON idx.oid=i.indexrelid
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY schema_name, relation, index_name;

\echo 'Защитные триггеры и их функции'
SELECT n.nspname AS schema_name, c.relname AS relation, t.tgname AS trigger_name,
       CASE t.tgenabled WHEN 'O' THEN 'ORIGIN' WHEN 'D' THEN 'DISABLED' WHEN 'R' THEN 'REPLICA'
            WHEN 'A' THEN 'ALWAYS' ELSE t.tgenabled::text END AS state,
       fn.nspname AS function_schema, f.proname AS function_name, l.lanname AS language,
       f.prosecdef AS security_definer, t.tgtype AS trigger_mask,
       encode(sha256(convert_to(pg_get_triggerdef(t.oid), 'UTF8')), 'hex') AS trigger_sha256,
       encode(sha256(convert_to(f.prosrc, 'UTF8')), 'hex') AS body_sha256,
       encode(sha256(convert_to(pg_get_functiondef(f.oid), 'UTF8')), 'hex') AS function_sha256
FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
JOIN pg_proc f ON f.oid=t.tgfoid JOIN pg_namespace fn ON fn.oid=f.pronamespace
JOIN pg_language l ON l.oid=f.prolang
WHERE NOT t.tgisinternal AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY schema_name, relation, trigger_name;

\echo 'Внутренние триггеры ссылочной целостности'
SELECT n.nspname AS schema_name, c.relname AS relation, t.tgname AS trigger_name,
       cn.nspname AS constraint_schema, child.relname AS child_relation, k.conname AS constraint_name,
       t.tgenabled AS state, f.proname AS function_name
FROM pg_trigger t JOIN pg_constraint k ON k.oid=t.tgconstraint
JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
JOIN pg_class child ON child.oid=k.conrelid JOIN pg_namespace cn ON cn.oid=child.relnamespace
JOIN pg_proc f ON f.oid=t.tgfoid
WHERE t.tgisinternal AND k.contype='f' AND ((n.nspname !~ '^pg_' AND n.nspname <> 'information_schema')
                                           OR (cn.nspname !~ '^pg_' AND cn.nspname <> 'information_schema'))
ORDER BY schema_name, relation, constraint_schema, child_relation, constraint_name, function_name, trigger_name;

\echo 'Триггеры DDL'
SELECT t.evtname AS trigger_name, t.evtevent AS event, t.evtenabled AS state, t.evttags AS event_tags,
       n.nspname AS function_schema, f.proname AS function_name,
       encode(sha256(convert_to(f.prosrc, 'UTF8')), 'hex') AS body_sha256,
       encode(sha256(convert_to(pg_get_functiondef(f.oid), 'UTF8')), 'hex') AS function_sha256
FROM pg_event_trigger t JOIN pg_proc f ON f.oid=t.evtfoid JOIN pg_namespace n ON n.oid=f.pronamespace
ORDER BY trigger_name;

\echo 'Правила записи'
SELECT n.nspname AS schema_name, c.relname AS relation, r.rulename AS rule_name,
       r.ev_type AS event, r.ev_enabled AS state,
       encode(sha256(convert_to(pg_get_ruledef(r.oid), 'UTF8')), 'hex') AS definition_sha256
FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE r.ev_type IN ('2', '3', '4') AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY schema_name, relation, rule_name;

\echo 'Зависимости представлений, правил и функций от отношений и колонок'
-- Только зарегистрированные зависимости. Динамические SQL-ссылки pg_depend не раскрывает.
SELECT DISTINCT n.nspname AS referenced_schema, c.relname AS referenced_relation,
       a.attname AS referenced_column, dependent.type AS dependent_type,
       dependent.identity AS dependent_identity
FROM pg_depend d JOIN pg_class c ON c.oid=d.refobjid
JOIN pg_namespace n ON n.oid=c.relnamespace
LEFT JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=d.refobjsubid
LEFT JOIN pg_rewrite r ON d.classid='pg_rewrite'::regclass AND r.oid=d.objid
CROSS JOIN LATERAL pg_identify_object(d.classid, d.objid, d.objsubid) AS dependent
WHERE d.refclassid='pg_class'::regclass AND d.deptype='n'
  AND d.classid IN ('pg_rewrite'::regclass, 'pg_proc'::regclass)
  AND c.relkind IN ('r', 'p', 'f', 'v', 'm') AND r.ev_class IS DISTINCT FROM c.oid
  AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY referenced_schema, referenced_relation, referenced_column, dependent_type, dependent_identity;

ROLLBACK;
