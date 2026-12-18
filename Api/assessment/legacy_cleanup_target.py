"""Identity checks for disposable PostgreSQL 16 rehearsal databases."""

from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
import os
from pathlib import Path
import re
import stat


_TARGET_NAME = re.compile(r'legacy04_upgrade_test_[0-9a-f]{32}')
_TOKEN = re.compile(r'[0-9a-f]{64}')


def _marker(kind, token):
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ValueError('LEGACY04_SYNTHETIC_ATTESTATION_REQUIRED')
    return 'p4k-legacy04:' + kind + ':' + sha256(token.encode()).hexdigest()


def target_marker(token):
    return _marker('database', token)


def ci_cluster_marker(token):
    return _marker('ci-cluster', token)


def _private_guard_socket(connection, identity):
    if identity['server_address'] is not None or not connection.info.host.startswith('/'):
        return False
    try:
        run_dir = Path(os.environ['TMPDIR']).resolve(strict=True)
        socket_dir = Path(connection.info.host).resolve(strict=True)
        data_dir = Path(identity['data_directory']).resolve(strict=True)
        mode = socket_dir.stat()
        return (socket_dir.parent == data_dir.parent == run_dir
                and run_dir.name.startswith('pg-')
                and identity['listen_addresses'] == ''
                and Path(identity['socket_directories']).resolve(strict=True) == socket_dir
                and mode.st_uid == os.getuid() and stat.S_IMODE(mode.st_mode) == 0o700)
    except (KeyError, OSError):
        return False


def _attested_ci_service(connection, identity):
    if os.getenv('GITHUB_ACTIONS') != 'true' or identity['server_address'] is None:
        return False
    try:
        if not ip_address(connection.info.hostaddr).is_loopback:
            return False
        marker = ci_cluster_marker(os.getenv('P4K_LEGACY04_CI_CLUSTER_TOKEN'))
    except (TypeError, ValueError):
        return False
    row = connection.execute("""
        SELECT count(*) AS total FROM pg_database d
        WHERE d.datname ~ '(^|_)(test|pytest)($|_)'
          AND d.datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)
          AND shobj_description(d.oid, 'pg_database')=%s
    """, (marker,)).fetchone()
    return row['total'] == 1


def require_synthetic_cluster(connection):
    """Accept only the private native guard server or the attested CI service."""
    if connection.info.port == 55432 or connection.info.server_version // 10000 != 16:
        raise ValueError('LEGACY04_SYNTHETIC_GUARD_DATABASE_REQUIRED')
    # Identity checks must leave an initially idle connection idle. They also
    # run inside the application transaction when rechecking the target.
    with connection.transaction():
        identity = connection.execute("""
            SELECT inet_server_addr() AS server_address,
                   current_setting('data_directory') AS data_directory,
                   current_setting('listen_addresses') AS listen_addresses,
                   current_setting('unix_socket_directories') AS socket_directories
        """).fetchone()
        if not (_private_guard_socket(connection, identity) or _attested_ci_service(connection, identity)):
            raise ValueError('LEGACY04_SYNTHETIC_GUARD_DATABASE_REQUIRED')


def require_synthetic_connection(connection, *, target_token=None):
    """Match the exact disposable database created for one migration rehearsal."""
    if not _TARGET_NAME.fullmatch(connection.info.dbname):
        raise ValueError('LEGACY04_SYNTHETIC_GUARD_DATABASE_REQUIRED')
    marker = target_marker(target_token if target_token is not None else os.getenv('P4K_LEGACY04_TARGET_TOKEN'))
    require_synthetic_cluster(connection)
    with connection.transaction():
        verified = connection.execute("""
            SELECT 1 FROM pg_database d WHERE d.datname=current_database()
              AND d.datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)
              AND shobj_description(d.oid, 'pg_database')=%s
        """, (marker,)).fetchone()
        if verified is None:
            raise ValueError('LEGACY04_SYNTHETIC_ATTESTATION_REQUIRED')


@dataclass(frozen=True)
class ProtectedCopy:
    socket_dir: Path
    system_identifier: str
    archive_sha256: str
    token: str

    @property
    def marker(self):
        if not _TOKEN.fullmatch(self.archive_sha256):
            raise ValueError('LEGACY04_PROTECTED_COPY_ATTESTATION_REQUIRED')
        return _marker('protected-copy', self.token) + ':' + self.archive_sha256


def require_protected_copy(connection, target):
    """Admit an independently restored copy through its private, local socket."""
    reason = 'LEGACY04_PROTECTED_COPY_ATTESTATION_REQUIRED'
    if (connection.info.dbname not in {'c132_rehearsal_test', 'c132_restore_test'}
            or connection.info.port == 55432 or connection.info.server_version // 10000 != 16
            or Path(connection.info.host) != target.socket_dir
            or not target.socket_dir.is_absolute()):
        raise ValueError(reason)
    try:
        private_dir = target.socket_dir.parent
        if (target.socket_dir.resolve(strict=True) != target.socket_dir
                or not private_dir.name.startswith('.legacy04-c132.')
                or private_dir.stat().st_uid != os.getuid()
                or stat.S_IMODE(private_dir.stat().st_mode) != 0o700):
            raise ValueError(reason)
    except OSError as error:
        raise ValueError(reason) from error
    identity = connection.execute("""
        SELECT (pg_control_system()).system_identifier::text AS system_identifier,
               inet_server_addr() IS NULL AND current_setting('listen_addresses')='' AS local_only,
               pg_get_userbyid(d.datdba)=current_user AS owner,
               shobj_description(d.oid,'pg_database') AS marker,
               NOT EXISTS (SELECT 1 FROM pg_database other WHERE other.datallowconn AND NOT other.datistemplate
                           AND other.datname NOT IN ('postgres',current_database())) AS single_target
        FROM pg_database d WHERE d.datname=current_database()
        """).fetchone()
    if identity != {'system_identifier': target.system_identifier, 'local_only': True,
                    'owner': True, 'marker': target.marker, 'single_target': True}:
        raise ValueError(reason)
