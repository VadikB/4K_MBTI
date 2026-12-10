"""Validate/publish the explicitly selected Specialist v1.5 route in a local test DB."""
import argparse
import json
from pathlib import Path

from Api.database import get_connection
from Api.specialist_publication import publish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publisher-user-id', type=int, required=True)
    parser.add_argument('--baseline-configuration-id', type=int, required=True)
    parser.add_argument('--role-version-id', type=int, required=True)
    parser.add_argument('--route-file', type=Path, required=True)
    parser.add_argument('--budget-minutes', type=int, required=True)
    parser.add_argument('--generation-attempt-limit', type=int, required=True)
    parser.add_argument('--decision-basis', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    with get_connection() as connection:
        database = connection.execute('SELECT current_database() AS name').fetchone()['name']
        if 'test' not in database.lower() and 'pytest' not in database.lower():
            raise ValueError('SPECIALIST_LOCAL_INTEGRATION_DATABASE_REQUIRED')
        result = publish(connection, publisher=args.publisher_user_id,
            baseline_configuration_id=args.baseline_configuration_id, role_id=args.role_version_id,
            route=json.loads(args.route_file.read_text()), budget_minutes=args.budget_minutes,
            generation_attempt_limit=args.generation_attempt_limit, reason=args.decision_basis)
        if args.apply:
            connection.commit()
        else:
            connection.rollback()
        print(json.dumps({'applied': args.apply, 'database': database, **result}))


if __name__ == '__main__':
    main()
