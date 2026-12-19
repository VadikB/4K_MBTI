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
    from Api import routes, assessment_programs
    from Api.database import get_connection
    from scripts.release_specialist_test import install_working_on_stand, preview
    from tests.one_reply_stand import mandate, user
    from Api.assessment_methodology_publication import publish_m2_qa_configuration
    from Api.assessment_role_profiles import publish_base_roles
    from Api.org_access import LOCAL_SUPERADMIN_EMAIL
    from Api.web_session_service import web_session_service
    from tests.assessment_assignment_fixtures import create_assignment

    with get_connection() as connection:
        publisher = connection.execute("INSERT INTO users(email) VALUES(%s) RETURNING id",
                                       (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
        reason = "Synthetic OneReply browser stand"
        publish_m2_qa_configuration(connection, published_by_user_id=publisher, decision_basis=reason)
        roles = ROOT / "assessment_definitions/role_profiles/competencies_4k/1.1"
        publish_base_roles(connection, package=json.loads((roles / "base_roles.json").read_bytes()),
                           manifest=json.loads((roles / "manifest.json").read_bytes()),
                           published_by_user_id=publisher, decision_basis=reason)
        organization = connection.execute("""INSERT INTO organizations(code,name)
            VALUES('browser-stand','Синтетическая организация') RETURNING id""").fetchone()["id"]
        participant = user(connection, organization, "participant")
        administrator = user(connection, organization, "admin", "admin")
        route = preview(one_reply=True)["route"]
        published = install_working_on_stand(connection, publisher=publisher)
        assessment_programs.connect(connection, organization_id=organization, program_definition_id=published['program_id'],
            actor_user_id=publisher, operation_id='browser-assessment-program')
        connection.commit()
    app = FastAPI()
    app.include_router(routes.router)
    admin_token = web_session_service.create_session(administrator)
    with TestClient(app) as admin:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, admin_token)
        assignment = create_assignment(admin, organization, participant, program_definition_id=published["program_id"])
    with get_connection() as connection:
        mandate(connection, participant, assignment)
        connection.commit()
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
        subprocess.run([sys.executable, '-X', 'utf8', '-B', __file__, '--state', str(args.state), '--internal'],
            env=environment(state), cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
