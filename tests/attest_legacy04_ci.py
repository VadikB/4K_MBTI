"""Attest the freshly initialized PostgreSQL service before migration rehearsals."""

from ipaddress import ip_address
import os
from pathlib import Path
import secrets

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from Api.assessment.legacy_cleanup_target import ci_cluster_marker


def main():
    url = os.environ['TEST_DATABASE_URL']
    params = conninfo_to_dict(url)
    if (os.getenv('GITHUB_ACTIONS') != 'true' or params.get('port') == '55432'
            or not ip_address(params.get('host', '')).is_loopback
            or 'test' not in params.get('dbname', '')
            or set(params) - {'host', 'port', 'user', 'password', 'dbname', 'connect_timeout'}):
        raise RuntimeError('LEGACY04_REQUIRES_ISOLATED_CI_POSTGRESQL_SERVICE')
    token = secrets.token_hex(32)
    with psycopg.connect(url, row_factory=dict_row) as connection:
        present = connection.execute("""
            SELECT count(*) AS total FROM pg_class WHERE relnamespace='public'::regnamespace
        """).fetchone()['total']
        ownership = connection.execute("""
            SELECT pg_get_userbyid(datdba) AS owner,
                   (SELECT count(*) FROM pg_database WHERE datname NOT IN
                       ('postgres', 'template0', 'template1', current_database())) AS other_databases
            FROM pg_database WHERE datname=current_database()
        """).fetchone()
        if (connection.info.server_version // 10000 != 16 or present or ownership['other_databases']
                or ownership['owner'] != connection.info.user):
            raise RuntimeError('LEGACY04_REQUIRES_FRESH_OWNED_CI_POSTGRESQL_SERVICE')
        connection.execute(sql.SQL('COMMENT ON DATABASE {} IS {}').format(sql.Identifier(connection.info.dbname),
                                                                        sql.Literal(ci_cluster_marker(token))))
    with Path(os.environ['GITHUB_ENV']).open('a') as handle:
        handle.write(f'P4K_LEGACY04_CI_CLUSTER_TOKEN={token}\n')


if __name__ == '__main__':
    main()
