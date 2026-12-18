"""Versioned empty-database bootstrap. Existing untracked databases fail closed."""
from hashlib import sha256
from pathlib import Path

VERSION = 2
BASE = Path(__file__).resolve().parents[1] / 'database/bootstrap/v2/base.sql'
LEGACY_BASE = BASE.parent.parent / 'v1/base.sql'
TELEGRAM_TABLES = frozenset({'educational_channel_operations', 'external_educational_contexts',
                             'telegram_assessment_subjects'})
ACTIVE_FEATURE_TABLES = TELEGRAM_TABLES | {'agent_conversation_sessions', 'educational_project_organizations'}


def source_hash(source=BASE):
    return sha256(source.read_bytes()).hexdigest()


def schema_marker(connection):
    exists = connection.execute("SELECT to_regclass('public.app_bootstrap') AS name").fetchone()['name']
    if not exists:
        return None
    rows = connection.execute('SELECT version,source_hash,schema_hash FROM public.app_bootstrap').fetchall()
    if len(rows) != 1:
        raise ValueError('BOOTSTRAP_VERSION_MISMATCH')
    return rows[0]


def fingerprint(connection, *, version=VERSION):
    rows = connection.execute("""SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
        pg_get_expr(d.adbin,d.adrelid) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
        LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
        WHERE n.nspname='public' AND c.relkind='r' ORDER BY c.relname,a.attnum""").fetchall()
    constraints = connection.execute("""SELECT c.relname,x.conname,pg_get_constraintdef(x.oid)
        FROM pg_constraint x JOIN pg_class c ON c.oid=x.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' ORDER BY c.relname,x.conname""").fetchall()
    indexes=connection.execute("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY indexname").fetchall()
    triggers=connection.execute("""SELECT c.relname,t.tgname,pg_get_triggerdef(t.oid)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND NOT t.tgisinternal ORDER BY c.relname,t.tgname""").fetchall()
    signature = (rows, constraints, indexes, triggers)
    if version != 1:
        guards = connection.execute("""SELECT c.relname,t.tgname,t.tgenabled,p.proname,pg_get_functiondef(p.oid)
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal
            ORDER BY c.relname,t.tgname""").fetchall()
        structural = connection.execute("""SELECT c.relname, c.relkind,
                CASE WHEN c.relkind IN ('v','m') THEN pg_get_viewdef(c.oid) END AS definition
            FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('v','m','S')
            ORDER BY c.relname""").fetchall()
        signature += (guards, structural)
    return sha256(repr(signature).encode()).hexdigest()


def bootstrap_base(connection):
    if schema_marker(connection) is not None:
        require_schema_version(connection)
        return
    if connection.execute("""SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','S','f') LIMIT 1""").fetchone():
        raise ValueError('BOOTSTRAP_UNKNOWN_SCHEMA: an empty owned database is required')
    connection.execute(BASE.read_text())
    connection.execute('CREATE TABLE app_bootstrap(version INTEGER PRIMARY KEY,source_hash TEXT NOT NULL,schema_hash TEXT)')
    connection.execute('INSERT INTO app_bootstrap VALUES(%s,%s,NULL)', (VERSION, source_hash()))


def missing_active_feature_tables(tables):
    missing = ACTIVE_FEATURE_TABLES - set(tables)
    if missing & TELEGRAM_TABLES and not TELEGRAM_TABLES <= missing:
        raise ValueError('LEGACY04_TELEGRAM_GENERATION_SCHEMA_UNKNOWN')
    return missing


def active_feature_tables(connection):
    return {row['name'] for row in connection.execute("""
        SELECT relname AS name FROM pg_class WHERE relnamespace='public'::regnamespace
          AND relkind='r' AND relname=ANY(%s::text[])
    """, (sorted(ACTIVE_FEATURE_TABLES),))}


def install_active_feature_tables(connection, missing):
    """Install the declared v2 tables during bootstrap or the explicit migration."""
    if 'agent_conversation_sessions' in missing:
        connection.execute("""
            CREATE TABLE agent_conversation_sessions (
                session_id TEXT PRIMARY KEY,
                phone TEXT,
                login_identifier TEXT,
                mode TEXT NOT NULL,
                stage TEXT NOT NULL,
                user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                full_name TEXT,
                position TEXT,
                duties TEXT,
                selected_role_id INTEGER,
                telegram TEXT,
                consent_version INTEGER,
                consent_text TEXT,
                company_industry TEXT,
                history_json TEXT NOT NULL DEFAULT '[]',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """)
    if 'educational_project_organizations' in missing:
        from Api import educational_project_organizations
        educational_project_organizations.ensure_schema(connection)
    if TELEGRAM_TABLES <= missing:
        from Api import telegram_channel
        telegram_channel.ensure_schema(connection)


def require_schema_version(connection):
    row = schema_marker(connection)
    if row is None or row['version'] != VERSION or row['source_hash'] != source_hash():
        raise ValueError('BOOTSTRAP_VERSION_MISMATCH')
    return row


def check_schema(connection):
    import os
    if os.getenv('AGENT4K_ISOLATED_STAND') == '1':
        marker=connection.execute("SELECT shobj_description(oid,'pg_database') AS marker FROM pg_database WHERE datname=current_database()").fetchone()['marker']
        if not marker or marker!=os.getenv('AGENT4K_STAND_MARKER'):
            raise ValueError('STAND_NOT_OWNED')
    row = require_schema_version(connection)
    if not row['schema_hash'] or row['schema_hash']!=fingerprint(connection):
        raise ValueError('BOOTSTRAP_SCHEMA_MISMATCH')
    if active_feature_tables(connection) != ACTIVE_FEATURE_TABLES:
        raise ValueError('BOOTSTRAP_SCHEMA_MISMATCH: missing active feature tables')
