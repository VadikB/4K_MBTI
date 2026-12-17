from __future__ import annotations

import argparse
import hashlib
import os
from dataclasses import dataclass
from typing import Callable, Iterable

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict


@dataclass(frozen=True)
class TableRef:
    oid: int
    schema: str
    name: str

    @property
    def label(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass(frozen=True)
class ForeignKey:
    parent_oid: int
    child_oid: int
    parent_columns: tuple[str, ...]
    child_columns: tuple[str, ...]
    child_nullable: tuple[bool, ...] = ()
    name: str = ""


# These columns describe provenance or an action performed by a user. They do
# not make the referenced user the owner of the child row. Following them while
# building a purge scope can otherwise pull another organization's content or a
# shared published artifact into the deletion plan.
# Only these relationships make a row part of the account's destructive scope.
# Every other FK to users is provenance/operator attribution and must either be
# detached safely or block the purge. This deny-by-default classification keeps
# new author columns from silently becoming ownership edges.
USER_OWNERSHIP_COLUMNS = frozenset(
    {"user_id", "owner_user_id", "recipient_user_id", "subject_user_id"}
)
EMAIL_SCOPE_EXCLUDED_TABLES = frozenset({"configured_access_suppressions"})
PROJECT_REGISTRY = "educational_project_organizations"
ORGANIZATION_FINGERPRINT_PREFIX = "4f52475055524745"  # ORGPURGE as hex
# These nullable references are cleared by PostgreSQL when the referenced row
# goes away. The referencing row belongs to its own session, account or batch.
NON_OWNING_REFERENCES = {
    ("web_user_sessions", ("selected_organization_id",)),
    ("case_set_reuse_audits", ("profile_id",)),
    ("case_set_reuse_audits", ("source_profile_id",)),
    ("case_set_reuse_audits", ("source_session_id",)),
    ("assessment_preparation_batch_items", ("operation_id",)),
}


def _get(row, name: str, index: int):
    return row[name] if isinstance(row, dict) else row[index]


def database_name(database_url: str) -> str:
    return str(conninfo_to_dict(database_url).get("dbname") or "").strip().lower()


def require_test_database(database_url: str) -> str:
    name = database_name(database_url)
    if "test" not in name and "pytest" not in name:
        raise ValueError("Refusing organization purge: database name must contain test or pytest.")
    return name


def _tables(connection: psycopg.Connection) -> dict[int, TableRef]:
    rows = connection.execute(
        """
        SELECT c.oid::bigint AS oid, n.nspname AS schema_name, c.relname AS table_name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p') AND n.nspname = current_schema()
        """
    ).fetchall()
    return {
        int(_get(row, "oid", 0)): TableRef(
            int(_get(row, "oid", 0)),
            str(_get(row, "schema_name", 1)),
            str(_get(row, "table_name", 2)),
        )
        for row in rows
    }


def _foreign_keys(connection: psycopg.Connection, tables: dict[int, TableRef]) -> list[ForeignKey]:
    rows = connection.execute(
        """
        SELECT constraint_row.conrelid::bigint AS child_oid,
               constraint_row.confrelid::bigint AS parent_oid,
               constraint_row.conname AS constraint_name,
               ARRAY(
                   SELECT child_attribute.attname
                   FROM unnest(constraint_row.conkey) WITH ORDINALITY AS key(attnum, position)
                   JOIN pg_attribute child_attribute
                     ON child_attribute.attrelid = constraint_row.conrelid
                    AND child_attribute.attnum = key.attnum
                   ORDER BY key.position
               ) AS child_columns,
               ARRAY(
                   SELECT parent_attribute.attname
                   FROM unnest(constraint_row.confkey) WITH ORDINALITY AS key(attnum, position)
                   JOIN pg_attribute parent_attribute
                     ON parent_attribute.attrelid = constraint_row.confrelid
                    AND parent_attribute.attnum = key.attnum
                   ORDER BY key.position
               ) AS parent_columns
               ,ARRAY(
                   SELECT NOT child_attribute.attnotnull
                   FROM unnest(constraint_row.conkey) WITH ORDINALITY AS key(attnum, position)
                   JOIN pg_attribute child_attribute
                     ON child_attribute.attrelid = constraint_row.conrelid
                    AND child_attribute.attnum = key.attnum
                   ORDER BY key.position
               ) AS child_nullable
        FROM pg_constraint constraint_row
        JOIN pg_class child_table ON child_table.oid = constraint_row.conrelid
        JOIN pg_namespace child_namespace ON child_namespace.oid = child_table.relnamespace
        JOIN pg_class parent_table ON parent_table.oid = constraint_row.confrelid
        JOIN pg_namespace parent_namespace ON parent_namespace.oid = parent_table.relnamespace
        WHERE constraint_row.contype = 'f'
          AND child_namespace.nspname = current_schema()
          AND parent_namespace.nspname = current_schema()
        """
    ).fetchall()
    keys = [
        ForeignKey(
            parent_oid=int(_get(row, "parent_oid", 1)),
            child_oid=int(_get(row, "child_oid", 0)),
            parent_columns=tuple(_get(row, "parent_columns", 4)),
            child_columns=tuple(_get(row, "child_columns", 3)),
            child_nullable=tuple(bool(value) for value in _get(row, "child_nullable", 5)),
            name=str(_get(row, "constraint_name", 2)),
        )
        for row in rows
    ]
    by_name = {table.name: table.oid for table in tables.values()}
    # Restore/replay can start from a backup taken before the Telegram FK existed.
    # The other edges describe IDs in historical tables without SQL constraints.
    for parent, child, parent_column, child_column in (
        ("external_educational_contexts", "educational_channel_operations", "assignment_ref", "assignment_ref"),
        ("organizations", "organization_transfer_operations", "id", "expected_source_organization_id"),
        ("organizations", "organization_transfer_operations", "id", "target_organization_id"),
        ("users", "system_logs", "id", "user_id"),
        ("user_sessions", "system_logs", "id", "session_id"),
    ):
        if parent not in by_name or child not in by_name:
            continue
        edge = ForeignKey(by_name[parent], by_name[child], (parent_column,), (child_column,))
        if not any((key.parent_oid, key.child_oid, key.parent_columns, key.child_columns)
                   == (edge.parent_oid, edge.child_oid, edge.parent_columns, edge.child_columns)
                   for key in keys):
            keys.append(edge)
    return keys


def _column_tables(connection: psycopg.Connection, column_name: str) -> list[int]:
    rows = connection.execute(
        """
        SELECT DISTINCT c.oid::bigint AS oid
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE c.relkind IN ('r', 'p')
          AND n.nspname = current_schema()
          AND a.attname = %s AND NOT a.attisdropped
        """,
        (column_name,),
    ).fetchall()
    return [int(_get(row, "oid", 0)) for row in rows]


def _seed_by_organization_id(
    connection: psycopg.Connection,
    tables: dict[int, TableRef],
    organization_id: int,
) -> None:
    for oid in _column_tables(connection, "organization_id"):
        table = tables[oid]
        if table.name == PROJECT_REGISTRY:
            continue  # Its FK clears organization_id and retains the external identity.
        connection.execute(
            sql.SQL(
                "INSERT INTO organization_purge_rows(table_oid, row_ctid) "
                "SELECT %s, target.ctid FROM {}.{} target WHERE target.organization_id = %s "
                "ON CONFLICT DO NOTHING"
            ).format(sql.Identifier(table.schema), sql.Identifier(table.name)),
            (oid, organization_id),
        )


def _seed_legacy_assessment_rows(
    connection: psycopg.Connection,
    tables: dict[int, TableRef],
) -> None:
    by_name = {table.name: table for table in tables.values()}
    if by_name.get("organization_memberships") is None or by_name.get("users") is None:
        return
    for table_name in ("user_sessions", "assessment_preparation_jobs"):
        target = by_name.get(table_name)
        if target is None or target.oid not in _column_tables(connection, "user_id"):
            continue
        connection.execute(
            sql.SQL(
                "INSERT INTO organization_purge_rows(table_oid, row_ctid) "
                "SELECT %s, target.ctid FROM {}.{} target "
                "WHERE EXISTS (SELECT 1 FROM organization_purge_orphan_users candidate "
                "WHERE candidate.user_id = target.user_id) "
                "ON CONFLICT DO NOTHING"
            ).format(
                sql.Identifier(target.schema),
                sql.Identifier(target.name),
            ),
            (target.oid,),
        )


def _seed_orphan_users(
    connection: psycopg.Connection,
    tables: dict[int, TableRef],
    organization_id: int,
) -> None:
    by_name = {table.name: table for table in tables.values()}
    users = by_name.get("users")
    memberships = by_name.get("organization_memberships")
    if users is None or memberships is None:
        return
    _create_purge_account_scope(connection)
    connection.execute("""CREATE TEMP TABLE organization_purge_members(
        user_id BIGINT PRIMARY KEY) ON COMMIT DROP""")
    connection.execute(
        sql.SQL(
            "INSERT INTO organization_purge_members(user_id) "
            "SELECT DISTINCT user_id FROM {}.{} WHERE organization_id=%s"
        ).format(
            sql.Identifier(memberships.schema),
            sql.Identifier(memberships.name),
        ),
        (organization_id,),
    )
    subjects = by_name.get("telegram_assessment_subjects")
    if subjects is not None:
        # A technical user is provisioned for one organization. The opaque
        # binding still owns that user if the membership was removed earlier.
        connection.execute(sql.SQL("""
            INSERT INTO organization_purge_members(user_id)
            SELECT runtime_owner_id FROM {}.{} WHERE organization_id=%s ON CONFLICT DO NOTHING
            """).format(sql.Identifier(subjects.schema), sql.Identifier(subjects.name)), (organization_id,))
    connection.execute(
        sql.SQL(
            "INSERT INTO organization_purge_orphan_users(user_id) "
            "SELECT candidate.user_id FROM organization_purge_members candidate WHERE NOT EXISTS "
            "(SELECT 1 FROM {}.{} other_membership WHERE other_membership.user_id = candidate.user_id "
            "AND other_membership.organization_id <> %s)"
        ).format(
            sql.Identifier(memberships.schema),
            sql.Identifier(memberships.name),
        ),
        (organization_id,),
    )
    # Keep the ownership/attribution snapshot stable while preview or execute is
    # being built. A concurrent FK insert must wait and will either be included
    # by a fresh preview or make the old fingerprint stale.
    connection.execute(
        "SELECT account.id FROM users account "
        "JOIN organization_purge_orphan_users candidate ON candidate.user_id=account.id "
        "ORDER BY account.id FOR UPDATE"
    ).fetchall()
    # A former member can still own an assignment or a profile in another
    # organization. Keep that account even when its old membership is gone.
    scoped_tables = set(_column_tables(connection, "organization_id"))
    for column in USER_OWNERSHIP_COLUMNS:
        for oid in scoped_tables.intersection(_column_tables(connection, column)):
            table = tables[oid]
            connection.execute(sql.SQL("""
                DELETE FROM organization_purge_orphan_users candidate
                USING {}.{} other WHERE other.{}=candidate.user_id AND other.organization_id<>%s
                """).format(sql.Identifier(table.schema), sql.Identifier(table.name), sql.Identifier(column)),
                (organization_id,))
    connection.execute(
        sql.SQL(
            "INSERT INTO organization_purge_rows(table_oid, row_ctid) "
            "SELECT %s, target.ctid FROM {}.{} target "
            "JOIN organization_purge_orphan_users candidate ON candidate.user_id = target.id "
            "ON CONFLICT DO NOTHING"
        ).format(sql.Identifier(users.schema), sql.Identifier(users.name)),
        (users.oid,),
    )
    _seed_account_email_rows(connection, tables, organization_only=True)


def _create_purge_account_scope(connection) -> None:
    connection.execute("""CREATE TEMP TABLE organization_purge_orphan_users(
        user_id BIGINT PRIMARY KEY) ON COMMIT DROP""")
    connection.execute("""CREATE TEMP TABLE organization_purge_account_emails(
        email TEXT PRIMARY KEY) ON COMMIT DROP""")


def _seed_account_email_rows(connection: psycopg.Connection, tables: dict[int, TableRef],
                             *, organization_only: bool = False) -> None:
    """Include credentials and one-time tokens that intentionally have no user FK."""
    email_sources = sql.SQL("SELECT id AS user_id, email FROM users")
    if any(table.name == 'user_identities' for table in tables.values()):
        email_sources += sql.SQL(" UNION ALL SELECT user_id,email FROM user_identities WHERE is_verified")
    connection.execute(sql.SQL("""
        WITH addresses AS NOT MATERIALIZED (
            SELECT user_id,lower(btrim(email)) AS email FROM ({}) actual
            WHERE btrim(email) ~ '^[^@[:space:]]+@[^@[:space:].]+[^@[:space:]]*[.][^@[:space:]]+$'
        )
        INSERT INTO organization_purge_account_emails(email)
        SELECT DISTINCT address.email FROM addresses address
        JOIN organization_purge_orphan_users candidate USING(user_id)
        WHERE NOT EXISTS (
            SELECT 1 FROM addresses other WHERE other.email=address.email
            AND NOT EXISTS (SELECT 1 FROM organization_purge_orphan_users owns WHERE owns.user_id=other.user_id))
        """).format(email_sources))
    owned_columns = set(_column_tables(connection, "organization_id")) | set(_column_tables(connection, "user_id"))
    invitation_links = set(_column_tables(connection, "organization_invitation_id")) if organization_only else set()
    for column_name in ('email', 'recipient_email'):
        for oid in _column_tables(connection, column_name):
            table = tables[oid]
            if table.name in EMAIL_SCOPE_EXCLUDED_TABLES:
                continue
            if organization_only and (oid in owned_columns or table.name == 'users'):
                continue
            # Invitation-linked tokens follow their invitation FK. The same
            # address may be invited independently by another organization.
            unscoped = sql.SQL(" AND target.organization_invitation_id IS NULL") if oid in invitation_links else sql.SQL("")
            connection.execute(
                sql.SQL(
                    "INSERT INTO organization_purge_rows(table_oid,row_ctid) "
                    "SELECT %s,target.ctid FROM {}.{} target "
                    "WHERE EXISTS (SELECT 1 FROM organization_purge_account_emails account "
                    "WHERE account.email=LOWER(BTRIM(target.{}))){} ON CONFLICT DO NOTHING"
                ).format(sql.Identifier(table.schema), sql.Identifier(table.name),
                         sql.Identifier(column_name), unscoped),
                (oid,),
            )


def _seed_selected_user(connection: psycopg.Connection, tables: dict[int, TableRef], user_id: int) -> None:
    users = next(table for table in tables.values() if table.name == 'users')
    account = connection.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (user_id,)).fetchone()
    if account is None:
        raise LookupError(f'User id={user_id} not found.')
    _create_purge_account_scope(connection)
    connection.execute('INSERT INTO organization_purge_orphan_users VALUES(%s)', (user_id,))
    connection.execute(sql.SQL("""INSERT INTO organization_purge_rows(table_oid,row_ctid)
        SELECT %s,target.ctid FROM {}.{} target WHERE target.id=%s""").format(
        sql.Identifier(users.schema), sql.Identifier(users.name)), (users.oid,user_id))
    for oid in _column_tables(connection, 'user_id'):
        table = tables[oid]
        connection.execute(sql.SQL("""INSERT INTO organization_purge_rows(table_oid,row_ctid)
            SELECT %s,target.ctid FROM {}.{} target WHERE target.user_id=%s
            ON CONFLICT DO NOTHING""").format(sql.Identifier(table.schema),sql.Identifier(table.name)),
            (oid,user_id))
    _seed_account_email_rows(connection, tables)


def _expand_foreign_keys(
    connection: psycopg.Connection,
    tables: dict[int, TableRef],
    foreign_keys: Iterable[ForeignKey],
) -> None:
    foreign_keys = list(foreign_keys)
    while True:
        inserted = 0
        for foreign_key in foreign_keys:
            parent = tables[foreign_key.parent_oid]
            child = tables[foreign_key.child_oid]
            if child.name == PROJECT_REGISTRY or (child.name, foreign_key.child_columns) in NON_OWNING_REFERENCES:
                continue
            if parent.name == "users" and not all(
                column in USER_OWNERSHIP_COLUMNS for column in foreign_key.child_columns
            ):
                continue
            predicates = [
                sql.SQL("child.{} = parent.{}").format(
                    sql.Identifier(child_column), sql.Identifier(parent_column)
                )
                for child_column, parent_column in zip(
                    foreign_key.child_columns, foreign_key.parent_columns, strict=True
                )
            ]
            cursor = connection.execute(
                sql.SQL(
                    "INSERT INTO organization_purge_rows(table_oid, row_ctid) "
                    "SELECT %s, child.ctid FROM {}.{} child "
                    "JOIN {}.{} parent ON {} "
                    "JOIN organization_purge_rows selected "
                    "ON selected.table_oid = %s AND selected.row_ctid = parent.ctid "
                    "ON CONFLICT DO NOTHING"
                ).format(
                    sql.Identifier(child.schema),
                    sql.Identifier(child.name),
                    sql.Identifier(parent.schema),
                    sql.Identifier(parent.name),
                    sql.SQL(" AND ").join(predicates),
                ),
                (child.oid, parent.oid),
            )
            inserted += int(cursor.rowcount or 0)
        if inserted == 0:
            return


def _stage_user_attributions(
    connection: psycopg.Connection,
    tables: dict[int, TableRef],
    foreign_keys: Iterable[ForeignKey],
) -> None:
    """Freeze non-owned user references for preview and reject unsafe schema."""
    connection.execute("""CREATE TEMP TABLE IF NOT EXISTS organization_purge_attribution_rows(
        table_oid OID NOT NULL,row_ctid TID NOT NULL,fk_name TEXT NOT NULL,
        PRIMARY KEY(table_oid,row_ctid,fk_name)) ON COMMIT DROP""")
    connection.execute("""DELETE FROM organization_purge_attribution_rows attribution
        USING organization_purge_rows owned
        WHERE attribution.table_oid=owned.table_oid AND attribution.row_ctid=owned.row_ctid""")
    users = next((table for table in tables.values() if table.name == "users"), None)
    if users is None:
        return
    for foreign_key in foreign_keys:
        if foreign_key.parent_oid != users.oid or all(
            column in USER_OWNERSHIP_COLUMNS for column in foreign_key.child_columns
        ):
            continue
        child = tables[foreign_key.child_oid]
        predicates = [sql.SQL("child.{} = account.user_id").format(sql.Identifier(column))
                      for column in foreign_key.child_columns]
        unsafe = connection.execute(
            sql.SQL("SELECT 1 FROM {}.{} child JOIN organization_purge_orphan_users account ON {} "
                    "WHERE NOT EXISTS (SELECT 1 FROM organization_purge_rows selected "
                    "WHERE selected.table_oid=%s AND selected.row_ctid=child.ctid) LIMIT 1").format(
                sql.Identifier(child.schema), sql.Identifier(child.name), sql.SQL(" AND ").join(predicates)),
            (child.oid,),
        ).fetchone()
        if unsafe and not all(foreign_key.child_nullable):
            columns = ",".join(foreign_key.child_columns)
            raise RuntimeError(f"PURGE_ATTRIBUTION_SCHEMA_UNSAFE:{child.label}({columns})")
        if not unsafe:
            continue
        connection.execute(
            sql.SQL("INSERT INTO organization_purge_attribution_rows(table_oid,row_ctid,fk_name) "
                    "SELECT %s,child.ctid,%s FROM {}.{} child "
                    "JOIN organization_purge_orphan_users account ON {} "
                    "WHERE NOT EXISTS (SELECT 1 FROM organization_purge_rows selected "
                    "WHERE selected.table_oid=%s AND selected.row_ctid=child.ctid) ON CONFLICT DO NOTHING").format(
                sql.Identifier(child.schema), sql.Identifier(child.name), sql.SQL(" AND ").join(predicates)),
            (child.oid, foreign_key.name, child.oid),
        )


def _clear_user_attributions(connection: psycopg.Connection, tables: dict[int, TableRef],
                             foreign_keys: Iterable[ForeignKey]) -> None:
    users = next((table for table in tables.values() if table.name == "users"), None)
    if users is None:
        return
    by_table: dict[int, dict[str, set[str]]] = {}
    for foreign_key in foreign_keys:
        if foreign_key.parent_oid != users.oid or all(
            column in USER_OWNERSHIP_COLUMNS for column in foreign_key.child_columns
        ):
            continue
        columns = by_table.setdefault(foreign_key.child_oid, {})
        for column in foreign_key.child_columns:
            columns.setdefault(column, set()).add(foreign_key.name)
    for oid, columns in by_table.items():
        table = tables[oid]
        assignments = []
        for column, names in columns.items():
            assignments.append(sql.SQL("""{}=CASE WHEN EXISTS(
                SELECT 1 FROM organization_purge_attribution_rows selected
                WHERE selected.table_oid={} AND selected.row_ctid=child.ctid AND selected.fk_name IN ({}))
                THEN NULL ELSE child.{} END""").format(sql.Identifier(column), sql.Literal(oid),
                sql.SQL(',').join(sql.Literal(name) for name in sorted(names)), sql.Identifier(column)))
        # One UPDATE per table also clears several user references on one row:
        # separate UPDATEs would invalidate that row's staged ctid after the first.
        connection.execute(sql.SQL("""UPDATE {}.{} child SET {} WHERE EXISTS(
            SELECT 1 FROM organization_purge_attribution_rows selected
            WHERE selected.table_oid=%s AND selected.row_ctid=child.ctid)""").format(
            sql.Identifier(table.schema), sql.Identifier(table.name), sql.SQL(',').join(assignments)), (oid,))


def _disable_purge_triggers(connection, tables: dict[int, TableRef], selected_oids) -> list:
    attribution_oids = connection.execute(
        'SELECT DISTINCT table_oid::bigint AS table_oid FROM organization_purge_attribution_rows').fetchall()
    affected = set(selected_oids) | {int(_get(row, 'table_oid', 0)) for row in attribution_oids}
    previous = []
    for oid in sorted(affected):
        table = tables[oid]
        states = connection.execute('SELECT tgname,tgenabled FROM pg_trigger WHERE tgrelid=%s AND NOT tgisinternal',
                                    (oid,)).fetchall()
        previous.append((table, states))
        connection.execute(sql.SQL('ALTER TABLE {}.{} DISABLE TRIGGER USER').format(
            sql.Identifier(table.schema), sql.Identifier(table.name)))
    return previous


def _restore_purge_triggers(connection, previous) -> None:
    modes = {'O': 'ENABLE', 'D': 'DISABLE', 'R': 'ENABLE REPLICA', 'A': 'ENABLE ALWAYS'}
    for table, states in reversed(previous):
        for state in states:
            connection.execute(sql.SQL('ALTER TABLE {}.{} {} TRIGGER {}').format(
                sql.Identifier(table.schema), sql.Identifier(table.name),
                sql.SQL(modes[str(_get(state, 'tgenabled', 1))]),
                sql.Identifier(str(_get(state, 'tgname', 0)))))


def _delete_order(selected_oids: set[int], foreign_keys: Iterable[ForeignKey]) -> list[int]:
    edges = {
        (foreign_key.parent_oid, foreign_key.child_oid)
        for foreign_key in foreign_keys
        if foreign_key.parent_oid in selected_oids
        and foreign_key.child_oid in selected_oids
        and foreign_key.parent_oid != foreign_key.child_oid
        # The selected users have this nullable back-reference cleared before
        # deletion. Ignoring it breaks the users <-> profiles catalog cycle.
        and foreign_key.name != "users_active_profile_fk"
    }
    depths = {oid: 0 for oid in selected_oids}
    for iteration in range(len(selected_oids)):
        changed = False
        for parent_oid, child_oid in edges:
            candidate = depths[parent_oid] + 1
            if candidate > depths[child_oid]:
                depths[child_oid] = candidate
                changed = True
        if not changed:
            return sorted(selected_oids, key=lambda oid: (depths[oid], oid), reverse=True)
        if iteration == len(selected_oids) - 1:
            raise RuntimeError("Cyclic foreign-key dependency prevents safe automatic purge.")
    return []


def _observation_lock_groups(connection, relation: sql.Identifier, expected: set[str]) -> tuple[set[str], set[str]]:
    # Read the staged versions without locking a projection. If a staged source
    # has moved, stop before taking any projection locks.
    rows = connection.execute(sql.SQL("""
        SELECT ctid::text AS row_ctid,source FROM {} WHERE ctid=ANY(%s::tid[])
        """).format(relation), (sorted(expected),)).fetchall()
    if {_get(row, 'row_ctid', 0) for row in rows} != expected:
        raise ValueError('PURGE_PREVIEW_STALE')
    sources = {_get(row, 'row_ctid', 0) for row in rows if _get(row, 'source', 1) == 'assessment_incident'}
    return sources, expected - sources


def _lock_purge_rows(connection, tables: dict[int, TableRef], staging_tables: Iterable[str]) -> None:
    selectors = sql.SQL(' UNION ').join(sql.SQL('SELECT table_oid,row_ctid FROM {}').format(
        sql.Identifier(name)) for name in staging_tables)
    rows = connection.execute(sql.SQL('SELECT table_oid::bigint,row_ctid::text FROM ({}) selected').format(
        selectors)).fetchall()
    expected: dict[int, set[str]] = {}
    for row in rows:
        expected.setdefault(int(_get(row, 'table_oid', 0)), set()).add(str(_get(row, 'row_ctid', 1)))
    # An incident writer locks its Assignment, Assessment or Work before
    # touching the observation. Lock those owners first irrespective of DDL order.
    for oid in sorted(expected, key=lambda value: (tables[value].name == "preparation_observations", value)):
        table = tables[oid]
        relation = sql.Identifier(table.schema, table.name)
        if table.name == "preparation_observations":
            # incidents.deliver() claims incident sources before upserting
            # alarms. Use the same phases regardless of the heap layout.
            groups = _observation_lock_groups(connection, relation, expected[oid])
            order_by = sql.Identifier("id")
        else:
            groups = (expected[oid],)
            order_by = sql.Identifier("ctid")
        for group in groups:
            if not group:
                continue
            locked = connection.execute(sql.SQL('''SELECT ctid::text AS row_ctid FROM {}
                WHERE ctid=ANY(%s::tid[]) ORDER BY {} FOR UPDATE''').format(
                    relation, order_by), (sorted(group),)).fetchall()
            # Validate each phase before locking the next group. An UPDATE
            # during the wait invalidates the plan's physical row selector.
            if {str(_get(row, 'row_ctid', 0)) for row in locked} != group:
                raise ValueError('PURGE_PREVIEW_STALE')


def _stage_preparation_observations(connection, tables: dict[int, TableRef]) -> None:
    by_name = {table.name: table for table in tables.values()}
    observations = by_name.get("preparation_observations")
    if observations is None:
        return
    # Assignment and outbox ownership are checked against the writer's
    # organization. Older observations are reachable only during an explicit
    # purge and through an already selected historical owner.
    current_problems = "o.source='alarm' AND o.kind='assessment_case'"
    historical_findings = "(o.source='context_case_selection' OR (o.source='alarm' AND o.kind<>'assessment_case'))"
    links = (
        ("organization_assessment_assignments", "id", "o.scope_json->>'assignment_id'",
         f"(o.source='assessment_incident' OR ({current_problems})) "
         "AND p.organization_id::text=o.scope_json->>'organization_id'"),
        ("assessment_problem_outbox", "problem_id", "o.operation_id",
         f"{current_problems} AND p.payload->>'organization_id'=o.scope_json->>'organization_id' "
         "AND p.payload->>'assignment_id'=o.scope_json->>'assignment_id'"),
        ("m5_cycles", "cycle_id", "o.scope_json->>'cycle_id'", historical_findings),
        ("m5_assessment_situations", "assessment_situation_id", "o.scope_json->>'situation_id'",
         f"{historical_findings} AND NOT o.scope_json ? 'cycle_id'"),
        ("m5_cycles", "cycle_id", "o.operation_id", "o.source IN ('report','recovery')"),
        ("product_cycle_preparation_operations", "operation_id", "o.operation_id", "o.source='cycle'"),
        ("product_cycle_preparation_operations", "operation_id", "o.scope_json->>'operation_id'",
         f"{historical_findings} AND NOT o.scope_json ? 'cycle_id'"),
        ("users", "id", "o.scope_json->>'user_id'", "o.source='sync'"),
    )
    for parent_name, column, reference, source in links:
        parent = by_name.get(parent_name)
        if parent is None:
            continue
        connection.execute(sql.SQL("""
            INSERT INTO organization_purge_rows(table_oid,row_ctid)
            SELECT %s,o.ctid FROM {}.{} o WHERE EXISTS (
              SELECT 1 FROM {}.{} p JOIN organization_purge_rows selected ON selected.row_ctid=p.ctid
                AND selected.table_oid=%s WHERE p.{}::text=({}) AND {}
            ) ON CONFLICT DO NOTHING
            """).format(sql.Identifier(observations.schema), sql.Identifier(observations.name),
                        sql.Identifier(parent.schema), sql.Identifier(parent.name), sql.Identifier(column),
                        sql.SQL(reference), sql.SQL(source)), (observations.oid, parent.oid))


def _freeze_purge_plan(connection, tables: dict[int, TableRef], foreign_keys: list[ForeignKey],
                       *, organization_id: int | None = None) -> None:
    _expand_foreign_keys(connection, tables, foreign_keys)
    _stage_user_attributions(connection, tables, foreign_keys)
    _stage_preparation_observations(connection, tables)
    if organization_id is not None:
        registry = next((table for table in tables.values() if table.name == PROJECT_REGISTRY), None)
        if registry is not None:
            connection.execute(sql.SQL("""
                INSERT INTO organization_purge_attribution_rows(table_oid,row_ctid,fk_name)
                SELECT %s,ctid,'retire_project_registration' FROM {}.{} WHERE organization_id=%s
                """).format(sql.Identifier(registry.schema), sql.Identifier(registry.name)),
                (registry.oid, organization_id))
    while True:
        _lock_purge_rows(connection, tables, ('organization_purge_rows', 'organization_purge_attribution_rows'))
        before = connection.execute("""SELECT
            (SELECT COUNT(*) FROM organization_purge_rows) AS owned,
            (SELECT COUNT(*) FROM organization_purge_attribution_rows) AS attribution""").fetchone()
        # A child inserted before its selected parent's row lock can reference
        # only that parent, so the root user lock cannot prevent its insertion.
        # Expand again after pinning parents, then pin every newly found child.
        # Once the closure is stable, FK inserts are blocked by these row locks.
        _expand_foreign_keys(connection, tables, foreign_keys)
        _stage_user_attributions(connection, tables, foreign_keys)
        _stage_preparation_observations(connection, tables)
        after = connection.execute("""SELECT
            (SELECT COUNT(*) FROM organization_purge_rows) AS owned,
            (SELECT COUNT(*) FROM organization_purge_attribution_rows) AS attribution""").fetchone()
        if (_get(before, 'owned', 0), _get(before, 'attribution', 1)) == (
                _get(after, 'owned', 0), _get(after, 'attribution', 1)):
            return


def build_purge_plan(connection: psycopg.Connection, organization_id: int) -> tuple[dict[str, int], dict[int, TableRef], list[ForeignKey]]:
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (8_044_001,))
    organization = connection.execute(
        "SELECT id, code, name FROM organizations WHERE id = %s FOR UPDATE",
        (organization_id,),
    ).fetchone()
    if organization is None:
        raise LookupError(f"Organization id={organization_id} not found.")

    connection.execute(
        """
        CREATE TEMP TABLE organization_purge_rows (
            table_oid OID NOT NULL,
            row_ctid TID NOT NULL,
            PRIMARY KEY (table_oid, row_ctid)
        ) ON COMMIT DROP
        """
    )
    tables = _tables(connection)
    foreign_keys = _foreign_keys(connection, tables)
    organizations = next(table for table in tables.values() if table.name == "organizations")
    connection.execute(
        sql.SQL(
            "INSERT INTO organization_purge_rows(table_oid, row_ctid) "
            "SELECT %s, target.ctid FROM {}.{} target WHERE target.id = %s"
        ).format(sql.Identifier(organizations.schema), sql.Identifier(organizations.name)),
        (organizations.oid, organization_id),
    )
    _seed_by_organization_id(connection, tables, organization_id)
    _seed_orphan_users(connection, tables, organization_id)
    _seed_legacy_assessment_rows(connection, tables)
    _freeze_purge_plan(connection, tables, foreign_keys, organization_id=organization_id)

    # Stop on ownership that crosses the requested organization rather than
    # cascading through a malformed reference or an unrelated shared artifact.
    organizations_expected = set(_column_tables(connection, "organization_id")) | {organizations.oid}
    for oid in organizations_expected:
        table = tables[oid]
        column = "id" if oid == organizations.oid else "organization_id"
        if connection.execute(sql.SQL("""
            SELECT 1 FROM {}.{} target JOIN organization_purge_rows selected ON selected.row_ctid=target.ctid
            WHERE selected.table_oid=%s AND target.{}<>%s LIMIT 1
            """).format(sql.Identifier(table.schema), sql.Identifier(table.name), sql.Identifier(column)),
            (oid, organization_id)).fetchone():
            raise ValueError("PURGE_ORGANIZATION_SCOPE_CONFLICT")
    if connection.execute("""
        SELECT 1 FROM users target JOIN organization_purge_rows selected ON selected.row_ctid=target.ctid
        WHERE selected.table_oid='users'::regclass
          AND NOT EXISTS (SELECT 1 FROM organization_purge_orphan_users candidate WHERE candidate.user_id=target.id)
        LIMIT 1
        """).fetchone():
        raise ValueError("PURGE_ORGANIZATION_SCOPE_CONFLICT")

    rows = connection.execute(
        "SELECT table_oid::bigint AS table_oid, COUNT(*)::bigint AS row_count "
        "FROM organization_purge_rows GROUP BY table_oid"
    ).fetchall()
    counts = {
        tables[int(_get(row, "table_oid", 0))].label: int(_get(row, "row_count", 1))
        for row in rows
    }
    return counts, tables, foreign_keys


def build_account_purge_plan(connection: psycopg.Connection, user_id: int) -> tuple[dict[str, int], dict[int, TableRef], list[ForeignKey]]:
    connection.execute("""CREATE TEMP TABLE organization_purge_rows(
        table_oid OID NOT NULL,row_ctid TID NOT NULL,PRIMARY KEY(table_oid,row_ctid)
    ) ON COMMIT DROP""")
    tables = _tables(connection)
    foreign_keys = _foreign_keys(connection, tables)
    _seed_selected_user(connection, tables, user_id)
    _freeze_purge_plan(connection, tables, foreign_keys)
    rows = connection.execute("""SELECT table_oid::bigint AS table_oid,COUNT(*)::bigint AS row_count
        FROM organization_purge_rows GROUP BY table_oid""").fetchall()
    counts = {tables[int(_get(row,'table_oid',0))].label: int(_get(row,'row_count',1)) for row in rows}
    return counts,tables,foreign_keys


def require_account_plan_organization_scope(connection: psycopg.Connection, *,
        user_id: int, organization_ids: Iterable[int], tables: dict[int, TableRef],
        foreign_keys: Iterable[ForeignKey]) -> None:
    """Authorize every planned delete/detachment, including indirect parents.

    Membership alone cannot authorize a global account purge: an old assignment,
    invitation matched by email, or nullable operator reference can belong to a
    different organization. Unknown unscoped attribution is superadmin-only.
    """
    allowed = list(organization_ids)
    organization_columns = set(_column_tables(connection, 'organization_id'))
    users = next(table for table in tables.values() if table.name == 'users')
    if connection.execute(sql.SQL("""SELECT 1 FROM {}.{} target
            JOIN organization_purge_rows selected ON selected.row_ctid=target.ctid
            WHERE selected.table_oid=%s AND target.id<>%s LIMIT 1""").format(
            sql.Identifier(users.schema), sql.Identifier(users.name)), (users.oid, user_id)).fetchone():
        raise ValueError('ACCOUNT_PURGE_SCOPE_FORBIDDEN')
    # The plan only deletes an account. An ownership/schema mistake must never
    # turn an organization-admin request into deletion of an organization.
    organizations = next(table for table in tables.values() if table.name == 'organizations')
    if connection.execute('SELECT 1 FROM organization_purge_rows WHERE table_oid=%s LIMIT 1',
                          (organizations.oid,)).fetchone():
        raise ValueError('ACCOUNT_PURGE_SCOPE_FORBIDDEN')
    for column in USER_OWNERSHIP_COLUMNS:
        for oid in _column_tables(connection, column):
            table = tables[oid]
            if connection.execute(sql.SQL("""SELECT 1 FROM {}.{} target
                    JOIN organization_purge_rows selected ON selected.row_ctid=target.ctid
                    WHERE selected.table_oid=%s AND target.{} IS NOT NULL AND target.{}<>%s LIMIT 1""")
                    .format(sql.Identifier(table.schema), sql.Identifier(table.name),
                            sql.Identifier(column), sql.Identifier(column)), (oid, user_id)).fetchone():
                raise ValueError('ACCOUNT_PURGE_SCOPE_FORBIDDEN')
    attribution_oids = connection.execute(
        'SELECT DISTINCT table_oid::bigint AS table_oid FROM organization_purge_attribution_rows'
    ).fetchall()
    if any(int(_get(row, 'table_oid', 0)) not in organization_columns for row in attribution_oids):
        raise ValueError('ACCOUNT_PURGE_SCOPE_FORBIDDEN')
    connection.execute("""CREATE TEMP TABLE account_purge_scope_rows(
        table_oid OID NOT NULL,row_ctid TID NOT NULL,PRIMARY KEY(table_oid,row_ctid)) ON COMMIT DROP""")
    connection.execute("""INSERT INTO account_purge_scope_rows
        SELECT table_oid,row_ctid FROM organization_purge_rows UNION
        SELECT table_oid,row_ctid FROM organization_purge_attribution_rows""")
    # Follow references towards parents too: a row may carry only cycle_id or
    # assignment_id, while its organization lives on that parent.
    while True:
        inserted = 0
        for fk in foreign_keys:
            parent, child = tables[fk.parent_oid], tables[fk.child_oid]
            if parent.name == 'users' and not all(column in USER_OWNERSHIP_COLUMNS
                                                for column in fk.child_columns):
                continue
            predicates = [sql.SQL('child.{}=parent.{}').format(sql.Identifier(child_column),
                sql.Identifier(parent_column)) for child_column, parent_column in
                zip(fk.child_columns, fk.parent_columns, strict=True)]
            result = connection.execute(sql.SQL("""INSERT INTO account_purge_scope_rows(table_oid,row_ctid)
                SELECT %s,parent.ctid FROM {}.{} child JOIN {}.{} parent ON {}
                JOIN account_purge_scope_rows selected ON selected.table_oid=%s
                  AND selected.row_ctid=child.ctid ON CONFLICT DO NOTHING""").format(
                sql.Identifier(child.schema), sql.Identifier(child.name),
                sql.Identifier(parent.schema), sql.Identifier(parent.name), sql.SQL(' AND ').join(predicates)),
                (parent.oid, child.oid))
            inserted += int(result.rowcount or 0)
        if not inserted:
            break
    _lock_purge_rows(connection, tables, ('account_purge_scope_rows',))
    for oid in organization_columns | {organizations.oid}:
        table = tables[oid]
        column = 'id' if oid == organizations.oid else 'organization_id'
        if connection.execute(sql.SQL("""SELECT 1 FROM {}.{} target
                JOIN account_purge_scope_rows selected ON selected.row_ctid=target.ctid
                WHERE selected.table_oid=%s AND target.{} IS NOT NULL
                  AND NOT(target.{}=ANY(%s)) LIMIT 1""").format(sql.Identifier(table.schema),
                sql.Identifier(table.name), sql.Identifier(column), sql.Identifier(column)),
                (oid, allowed)).fetchone():
            raise ValueError('ACCOUNT_PURGE_SCOPE_FORBIDDEN')


def purge_plan_fingerprint(connection: psycopg.Connection, *, tables: dict[int, TableRef] | None = None) -> str:
    rows = connection.execute("""SELECT table_oid::bigint AS table_oid,row_ctid::text AS row_ctid
        FROM organization_purge_rows ORDER BY table_oid,row_ctid""").fetchall()
    destructive = [f"D:{_get(row,'table_oid',0)}:{_get(row,'row_ctid',1)}" for row in rows]
    attribution_rows = connection.execute("""SELECT table_oid::bigint,row_ctid::text,fk_name
        FROM organization_purge_attribution_rows ORDER BY table_oid,row_ctid,fk_name""").fetchall()
    attribution = [f"A:{_get(row,'table_oid',0)}:{_get(row,'row_ctid',1)}:{_get(row,'fk_name',2)}"
                   for row in attribution_rows]
    versions = []
    if tables is not None:
        # A physical slot can be reused after vacuum. Bind the preview to the
        # row versions too, while keeping legacy code-based fingerprints readable.
        selected_oids = {int(_get(row, 'table_oid', 0)) for row in [*rows, *attribution_rows]}
        for oid in sorted(selected_oids):
            table = tables[oid]
            selected = connection.execute(sql.SQL("""
                SELECT target.ctid::text AS location,target.xmin::text AS version FROM {}.{} target
                JOIN (SELECT row_ctid FROM organization_purge_rows WHERE table_oid=%s
                      UNION SELECT row_ctid FROM organization_purge_attribution_rows WHERE table_oid=%s) picked
                  ON picked.row_ctid=target.ctid ORDER BY target.ctid
                """).format(sql.Identifier(table.schema), sql.Identifier(table.name)), (oid, oid)).fetchall()
            versions.extend(f"V:{oid}:{_get(row,'location',0)}:{_get(row,'version',1)}" for row in selected)
    material = '\n'.join(destructive + attribution + versions)
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def organization_purge_fingerprint(physical_fingerprint: str, *, organization_id: int, actor_user_id: int) -> str:
    material = f'organization:{organization_id}:actor:{actor_user_id}:{physical_fingerprint}'
    digest = hashlib.sha256(material.encode('utf-8')).hexdigest()
    # Replay can recover the verified actor from an intent while the external
    # ledger keeps the same shape and remains readable after a code rollback.
    return f'{ORGANIZATION_FINGERPRINT_PREFIX}{actor_user_id:016x}{digest[:32]}'


def organization_purge_actor(fingerprint: str) -> int | None:
    if len(fingerprint) != 64 or not fingerprint.startswith(ORGANIZATION_FINGERPRINT_PREFIX):
        return None
    start = len(ORGANIZATION_FINGERPRINT_PREFIX)
    try:
        return int(fingerprint[start:start + 16], 16) or None
    except ValueError:
        return None


def purge_organization(
    connection: psycopg.Connection,
    *,
    organization_id: int,
    confirm_code: str | None = None,
    expected_fingerprint: str | None = None,
    actor_user_id: int | None = None,
    validate_accounts: Callable[[], None] | None = None,
    on_validated: Callable[[str], None] | None = None,
) -> dict[str, int]:
    if confirm_code is None and (actor_user_id is None or expected_fingerprint is None):
        raise ValueError('A verified actor and preview are required for organization purge.')
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (8_044_001,))
    organization = connection.execute(
        "SELECT code FROM organizations WHERE id = %s FOR UPDATE", (organization_id,)
    ).fetchone()
    if organization is None:
        raise LookupError(f"Organization id={organization_id} not found.")
    actual_code = str(_get(organization, "code", 0))
    if confirm_code is not None and confirm_code != actual_code:
        raise ValueError("Confirmation code does not match the selected organization.")

    connection.execute("""CREATE TABLE IF NOT EXISTS organization_deletion_tombstones(
        code_sha256 TEXT PRIMARY KEY,deleted_at TIMESTAMP NOT NULL DEFAULT NOW())""")
    counts, tables, foreign_keys = build_purge_plan(connection, organization_id)
    if validate_accounts is not None:
        validate_accounts()
    current_fingerprint = organization_purge_fingerprint(
        purge_plan_fingerprint(connection, tables=tables), organization_id=organization_id, actor_user_id=actor_user_id,
    ) if actor_user_id is not None else purge_plan_fingerprint(connection)
    if expected_fingerprint is not None and current_fingerprint != expected_fingerprint:
        if confirm_code is None or purge_plan_fingerprint(connection) != expected_fingerprint:
            raise ValueError('PURGE_PREVIEW_STALE')
        current_fingerprint = expected_fingerprint  # Previously confirmed command with the exact legacy code.
    if on_validated is not None:
        on_validated(current_fingerprint)
    label_to_oid = {table.label: oid for oid, table in tables.items()}
    selected_oids = {label_to_oid[label] for label in counts}
    order = _delete_order(selected_oids, foreign_keys)

    # A nested transaction is a savepoint when the caller already has an active
    # transaction. Any failure restores both deleted rows and trigger state.
    with connection.transaction():
        connection.execute("""INSERT INTO organization_deletion_tombstones(code_sha256)
            VALUES(%s) ON CONFLICT(code_sha256) DO NOTHING""",
            (hashlib.sha256(actual_code.encode('utf-8')).hexdigest(),))
        trigger_states = _disable_purge_triggers(connection, tables, order)
        _clear_user_attributions(connection, tables, foreign_keys)
        users = next((table for table in tables.values() if table.name == "users"), None)
        if users is not None:
            connection.execute(
                sql.SQL(
                    "UPDATE {}.{} SET active_profile_id = NULL "
                    "WHERE id IN (SELECT user_id FROM organization_purge_orphan_users)"
                ).format(sql.Identifier(users.schema), sql.Identifier(users.name))
            )
            # UPDATE creates a new row version and therefore a new ctid. Refresh
            # the physical-row selector before executing the deletion plan.
            connection.execute(
                "DELETE FROM organization_purge_rows WHERE table_oid = %s",
                (users.oid,),
            )
            connection.execute(
                sql.SQL(
                    "INSERT INTO organization_purge_rows(table_oid, row_ctid) "
                    "SELECT %s, target.ctid FROM {}.{} target "
                    "WHERE EXISTS (SELECT 1 FROM organization_purge_orphan_users candidate "
                    "WHERE candidate.user_id = target.id)"
                ).format(sql.Identifier(users.schema), sql.Identifier(users.name)),
                (users.oid,),
            )
        for oid in order:
            table = tables[oid]
            deleted = connection.execute(
                sql.SQL(
                    "DELETE FROM {}.{} target USING organization_purge_rows selected "
                    "WHERE selected.table_oid = %s AND selected.row_ctid = target.ctid"
                ).format(sql.Identifier(table.schema), sql.Identifier(table.name)),
                (oid,),
            ).rowcount
            if deleted != counts[table.label]:
                raise RuntimeError(f"Purge verification failed: deletion count differs for {table.label}.")
        _restore_purge_triggers(connection, trigger_states)

        if connection.execute("SELECT 1 FROM organizations WHERE id = %s", (organization_id,)).fetchone():
            raise RuntimeError("Purge verification failed: organization still exists.")
        for oid in _column_tables(connection, "organization_id"):
            table = tables[oid]
            row = connection.execute(
                sql.SQL("SELECT COUNT(*) FROM {}.{} WHERE organization_id = %s").format(
                    sql.Identifier(table.schema), sql.Identifier(table.name)
                ),
                (organization_id,),
            ).fetchone()
            if int(_get(row, "count", 0) or 0):
                raise RuntimeError(f"Purge verification failed: rows remain in {table.label}.")
        if users is not None:
            remaining_users = connection.execute(
                sql.SQL(
                    "SELECT COUNT(*) FROM {}.{} target "
                    "JOIN organization_purge_orphan_users candidate ON candidate.user_id = target.id"
                ).format(sql.Identifier(users.schema), sql.Identifier(users.name))
            ).fetchone()
            if int(_get(remaining_users, "count", 0) or 0):
                raise RuntimeError("Purge verification failed: orphan users remain.")
    return counts


def purge_account(connection: psycopg.Connection, *, user_id: int,
                  expected_fingerprint: str | None = None,
                  validate_scope: Callable[[dict[int, TableRef], list[ForeignKey]], None] | None = None,
                  on_validated: Callable[[str], None] | None = None) -> dict[str, int]:
    """Delete one account and all reachable/email-owned data, regardless of membership."""
    connection.execute('SELECT pg_advisory_xact_lock(%s)', (8_044_001,))
    counts,tables,foreign_keys = build_account_purge_plan(connection,user_id)
    if validate_scope is not None:
        validate_scope(tables, foreign_keys)
    current_fingerprint = purge_plan_fingerprint(connection)
    if expected_fingerprint is not None and current_fingerprint != expected_fingerprint:
        raise ValueError('PURGE_PREVIEW_STALE')
    if on_validated is not None:
        on_validated(current_fingerprint)
    label_to_oid = {table.label:oid for oid,table in tables.items()}
    order = _delete_order({label_to_oid[label] for label in counts},foreign_keys)
    users = next(table for table in tables.values() if table.name == 'users')
    with connection.transaction():
        trigger_states = _disable_purge_triggers(connection, tables, order)
        _clear_user_attributions(connection, tables, foreign_keys)
        connection.execute(sql.SQL("""UPDATE {}.{} SET active_profile_id=NULL WHERE id=%s""").format(
            sql.Identifier(users.schema),sql.Identifier(users.name)), (user_id,))
        connection.execute('DELETE FROM organization_purge_rows WHERE table_oid=%s',(users.oid,))
        connection.execute(sql.SQL("""INSERT INTO organization_purge_rows(table_oid,row_ctid)
            SELECT %s,target.ctid FROM {}.{} target WHERE target.id=%s""").format(
            sql.Identifier(users.schema),sql.Identifier(users.name)),(users.oid,user_id))
        for oid in order:
            table=tables[oid]
            connection.execute(sql.SQL("""DELETE FROM {}.{} target
                USING organization_purge_rows selected
                WHERE selected.table_oid=%s AND selected.row_ctid=target.ctid""").format(
                sql.Identifier(table.schema),sql.Identifier(table.name)),(oid,))
        _restore_purge_triggers(connection, trigger_states)
        if connection.execute('SELECT 1 FROM users WHERE id=%s',(user_id,)).fetchone():
            raise RuntimeError('Purge verification failed: user still exists.')
        for column in USER_OWNERSHIP_COLUMNS:
            for oid in _column_tables(connection, column):
                table = tables[oid]
                if connection.execute(sql.SQL('SELECT 1 FROM {}.{} WHERE {}=%s LIMIT 1').format(
                        sql.Identifier(table.schema), sql.Identifier(table.name), sql.Identifier(column)),
                        (user_id,)).fetchone():
                    raise RuntimeError(f'Purge verification failed: owned rows remain in {table.label}.')
        for column in ('email', 'recipient_email'):
            for oid in _column_tables(connection, column):
                table = tables[oid]
                if table.name in EMAIL_SCOPE_EXCLUDED_TABLES:
                    continue
                if connection.execute(sql.SQL('''SELECT 1 FROM {}.{} target
                        JOIN organization_purge_account_emails account ON account.email=LOWER(BTRIM(target.{}))
                        LIMIT 1''').format(sql.Identifier(table.schema), sql.Identifier(table.name),
                                         sql.Identifier(column))).fetchone():
                    raise RuntimeError(f'Purge verification failed: email-owned rows remain in {table.label}.')
    return counts


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dry-run or physically purge one organization from a test database."
    )
    parser.add_argument("--organization-id", type=int, required=True)
    parser.add_argument("--execute", action="store_true", help="Commit destructive purge.")
    parser.add_argument("--confirm-code", help="Exact organization code; required with --execute.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    database_url = str(os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
    if not database_url:
        raise SystemExit("Set TEST_DATABASE_URL or DATABASE_URL.")
    try:
        db_name = require_test_database(database_url)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.execute and not args.confirm_code:
        raise SystemExit("--execute requires --confirm-code.")

    with psycopg.connect(database_url) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        if args.execute:
            counts = purge_organization(
                connection,
                organization_id=args.organization_id,
                confirm_code=args.confirm_code,
            )
            connection.commit()
            mode = "PURGED"
        else:
            counts, _, _ = build_purge_plan(connection, args.organization_id)
            connection.rollback()
            mode = "DRY_RUN"

    print(f"mode={mode} database={db_name} organization_id={args.organization_id}")
    for table_name in sorted(counts):
        print(f"{table_name}: {counts[table_name]}")
    print(f"total_rows={sum(counts.values())}")
    if not args.execute:
        print("No data changed. Review the plan, then rerun with --execute.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
