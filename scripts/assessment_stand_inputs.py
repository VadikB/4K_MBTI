"""Synthetic published inputs and assignment for the Assessment browser contract."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.test_stand import environment, owned


def seed(state):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import routes, specialist_publication, assessment_programs
    from Api.database import get_connection
    from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
    from Api.web_session_service import web_session_service
    from tests.assessment_assignment_fixtures import seed_baseline, create_assignment

    with get_connection() as connection:
        publisher, participant, organization, _, _ = seed_baseline(connection)
        connection.execute("UPDATE users SET full_name='Синтетический участник' WHERE id=%s", (participant,))
        administrator = connection.execute("INSERT INTO users(email) VALUES('admin@example.test') RETURNING id").fetchone()['id']
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, administrator))
        baseline = connection.execute("SELECT id FROM assessment_configurations WHERE code='specialist_pilot_v1'").fetchone()['id']
        role = connection.execute("SELECT role_profile_version_id FROM assessment_personalized_profiles WHERE user_id=%s", (participant,)).fetchone()['role_profile_version_id']
        catalog = load_catalog(ROOT / CATALOG_PATH)
        route = [{'id': key, 'version': version} for key, version in catalog['cases']]
        published = specialist_publication.publish(connection, publisher=publisher, baseline_configuration_id=baseline,
            role_id=role, route=route, reason='Синтетический браузерный контракт №03')
        assessment_programs.connect(connection, organization_id=organization, program_definition_id=published['program_id'],
            actor_user_id=publisher, operation_id='browser-assessment-program')
        connection.commit()
    app = FastAPI()
    app.include_router(routes.router)
    admin_token = web_session_service.create_session(administrator)
    with TestClient(app) as admin:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, admin_token)
        assignment = create_assignment(admin, organization, participant)
    state['assessment_contract'] = {'assignment_id': assignment, 'user_id': participant,
        'cookie_name': routes.SESSION_COOKIE_NAME, 'owner_token': web_session_service.create_session(participant),
        'foreign_token': admin_token, 'route': route}
    # The state is already an owner-only file created by test_stand.
    Path(state['state_path']).write_text(json.dumps(state))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--internal', action='store_true')
    args = parser.parse_args()
    state = json.loads(args.state.read_text())
    with owned(state):
        pass
    if args.internal:
        seed(state)
    else:
        subprocess.run([sys.executable, '-B', __file__, '--state', str(args.state), '--internal'],
            env=environment(state), cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
