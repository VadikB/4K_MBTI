"""The destructive migration requires ownership on the exact synthetic server."""

from types import SimpleNamespace
from contextlib import nullcontext

import pytest

from Api.assessment.legacy_cleanup_target import (ci_cluster_marker, require_synthetic_connection,
                                                   target_marker)


class Connection:
    def __init__(self, *, host, server=None, data_directory='', port=5433,
                 name='legacy04_upgrade_test_' + '1' * 32, owner=True):
        self.info = SimpleNamespace(host=host, hostaddr=host, port=port, server_version=160017, dbname=name)
        self.identity = {'server_address': server, 'data_directory': data_directory,
                         'listen_addresses': '' if server is None else '*', 'socket_directories': host}
        self.token = '2' * 64
        self.ci_token = '3' * 64
        self.owner = owner

    def transaction(self):
        return nullcontext()

    def execute(self, query, parameters=None):
        if 'inet_server_addr' in query:
            row = self.identity
        elif 'SELECT count' in query:
            row = {'total': int(parameters == (ci_cluster_marker(self.ci_token),))}
        else:
            row = {'owned': True} if self.owner and parameters == (target_marker(self.token),) else None
        return SimpleNamespace(fetchone=lambda: row)


def test_guard_attestation_is_independent_of_port_role_and_home(tmp_path, monkeypatch):
    root = tmp_path / 'pg-owned'
    data = root / 'pgdata'
    socket = root / 'private-socket'
    data.mkdir(parents=True)
    socket.mkdir(mode=0o700)
    monkeypatch.setenv('TMPDIR', str(root))
    connection = Connection(host=str(socket), data_directory=str(data))
    require_synthetic_connection(connection, target_token=connection.token)
    connection.info.port = 55432
    with pytest.raises(ValueError, match='GUARD_DATABASE_REQUIRED'):
        require_synthetic_connection(connection, target_token=connection.token)


def test_loopback_ci_needs_cluster_attestation_and_exact_database_ownership(monkeypatch):
    connection = Connection(host='127.0.0.1', server='172.18.0.2')
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('P4K_LEGACY04_CI_CLUSTER_TOKEN', '4' * 64)
    with pytest.raises(ValueError, match='GUARD_DATABASE_REQUIRED'):
        require_synthetic_connection(connection, target_token=connection.token)
    monkeypatch.setenv('P4K_LEGACY04_CI_CLUSTER_TOKEN', connection.ci_token)
    require_synthetic_connection(connection, target_token=connection.token)
    with pytest.raises(ValueError, match='ATTESTATION_REQUIRED'):
        require_synthetic_connection(connection, target_token='9' * 64)
    connection.owner = False
    with pytest.raises(ValueError, match='ATTESTATION_REQUIRED'):
        require_synthetic_connection(connection, target_token=connection.token)
    connection.info.dbname = 'agent4k_test'
    with pytest.raises(ValueError, match='GUARD_DATABASE_REQUIRED'):
        require_synthetic_connection(connection, target_token=connection.token)


def test_protected_copy_requires_private_unshared_cluster(tmp_path, monkeypatch):
    from Api.assessment.legacy_cleanup_target import ProtectedCopy, require_protected_copy

    root = tmp_path / '.legacy04-c132.test'
    root.mkdir(mode=0o700)
    socket = root / 'socket'
    socket.mkdir()
    target = ProtectedCopy(socket.resolve(), '42', '1' * 64, '2' * 64)
    connection = Connection(host=str(socket.resolve()), name='c132_rehearsal_test')
    identity = {'system_identifier': '42', 'local_only': True, 'owner': True,
                'marker': target.marker, 'single_target': True}
    monkeypatch.setattr(connection, 'execute', lambda query: SimpleNamespace(fetchone=lambda: identity))
    require_protected_copy(connection, target)
    for field, rejected in [('single_target', False), ('system_identifier', '43'), ('marker', None)]:
        previous = identity[field]
        identity[field] = rejected
        with pytest.raises(ValueError, match='PROTECTED_COPY_ATTESTATION_REQUIRED'):
            require_protected_copy(connection, target)
        identity[field] = previous
    connection.info.dbname = 'agent4k_test'
    with pytest.raises(ValueError, match='PROTECTED_COPY_ATTESTATION_REQUIRED'):
        require_protected_copy(connection, target)
