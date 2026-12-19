"""Validate/publish the explicitly selected Specialist v1.5 route in a local test DB."""
import argparse
import json
import os
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from Api.specialist_publication import publish, require_installable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publisher-user-id', type=int, required=True)
    parser.add_argument('--baseline-configuration-id', type=int, required=True)
    parser.add_argument('--role-version-id', type=int, required=True)
    parser.add_argument('--route-file', type=Path, required=True)
    parser.add_argument('--decision-basis', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    require_installable()
    url = os.environ.get('TEST_DATABASE_URL', '')
    parameters = conninfo_to_dict(url)
    database = parameters.get('dbname', '')
    if ('test' not in database.lower() or parameters.get('host') not in ('127.0.0.1', '::1')
            or database == os.environ.get('DB_NAME')
            or set(parameters) - {'dbname', 'host', 'port', 'user', 'password', 'sslmode', 'connect_timeout'}):
        parser.error('TEST_DATABASE_URL должен указывать на выделенную локальную test/pytest БД.')
    with psycopg.connect(url, row_factory=dict_row) as connection:
        if connection.info.hostaddr not in ('127.0.0.1', '::1'):
            raise ValueError('SPECIALIST_LOCAL_INTEGRATION_DATABASE_REQUIRED')
        result = publish(connection, publisher=args.publisher_user_id,
            baseline_configuration_id=args.baseline_configuration_id, role_id=args.role_version_id,
            route=json.loads(args.route_file.read_text(encoding='utf-8')), reason=args.decision_basis)
        if args.apply:
            connection.commit()
        else:
            connection.rollback()
        print(json.dumps({'applied': args.apply, 'database': database, **result}))


if __name__ == '__main__':
    main()
