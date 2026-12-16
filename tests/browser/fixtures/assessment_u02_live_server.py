"""Loopback fixture with a fresh DB and the actual Assessment HTTP routes for Chromium U02."""

from datetime import timedelta
import json
import os
from pathlib import Path
import re
import socket
import sys
from typing import Literal

from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from psycopg.conninfo import conninfo_to_dict
import pytest
import uvicorn

from Api import routes
from Api.assessment import routes as assessment_routes, storage
from tests.assessment_assignment_fixtures import isolated_release_db
from tests.integration.test_assessment_assignment_db import _controlled_as
from tests.integration.test_assessment_recovery_db import _fail, _work, recovery_scenario
from tests.integration.test_assessment_runtime_db import drain


ROOT = Path(__file__).resolve().parents[3]


def build(scenario):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    app.mount('/web', StaticFiles(directory=ROOT / 'web'), name='web')
    server = uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False,
                                          timeout_keep_alive=2, timeout_graceful_shutdown=8))

    @app.get('/', response_class=HTMLResponse)
    def index():
        # The browser calls the real source entry point explicitly in a synthetic session.
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        return re.sub(r'<script\b[^>]*>.*?</script>', '', html, flags=re.S | re.I)

    @app.get('/app-config.js')
    def app_config():
        return Response('', media_type='application/javascript')

    @app.get('/__u02/ready')
    def ready():
        return {'ready': True}

    @app.get('/__u02/session')
    def session(response: Response, actor: Literal['owner', 'other-admin'] = 'owner'):
        key = routes.SESSION_COOKIE_NAME
        account = scenario.owner if actor == 'owner' else scenario.admin
        response.set_cookie(key, account.cookies[key], httponly=True, samesite='strict')
        return {'assessment_id': scenario.identity, 'owner_id': scenario.participant,
                'situation_id': scenario.current['situation_id']}

    @app.post('/__u02/control/{action}')
    def control(action: Literal['fail-turn', 'drain', 'expire', 'revoke', 'stop']):
        if action == 'fail-turn':
            work = _fail(scenario, _work(scenario, 0, 'dialogue'))
            return {'work_id': str(work['id']), 'failure_version': work['attempt']}
        if action == 'drain':
            return {'processed': drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)}
        if action == 'expire':
            scenario.clock.now += timedelta(days=4)
        elif action == 'revoke':
            with scenario.connect() as connection:
                connection.execute("""UPDATE organization_assessment_assignments SET status='revoked',revoked_at=%s
                    WHERE id=%s""", (scenario.clock.now, scenario.assignment))
        else:
            server.should_exit = True
        return {'ready': True}

    @app.get('/__u02/evidence')
    def evidence():
        with scenario.connect() as connection:
            row = storage.assessment(connection, scenario.identity, lock=False)
            member = connection.execute('''SELECT role, is_participant FROM organization_memberships
                WHERE organization_id=%s AND user_id=%s''', (scenario.organization, scenario.participant)).fetchone()
            first = connection.execute('''SELECT state,revision,draft_json,close_reason FROM assessment_situations
                WHERE situation_id=%s''', (scenario.current['situation_id'],)).fetchone()
            turns = [entry for entry in storage.history(connection, scenario.current['situation_id'])
                     if entry['kind'] == 'turn' and entry['author'] == 'participant']
            actions = connection.execute('''SELECT request_id,request_json->>'kind' AS kind,state FROM assessment_actions
                WHERE assessment_id=%s ORDER BY created_at,id''', (scenario.identity,)).fetchall()
            receipts = connection.execute('''SELECT request_id,work_id,failure_version FROM assessment_recovery_receipts
                WHERE assessment_id=%s ORDER BY created_at''', (scenario.identity,)).fetchall()
            return storage.encoded({'state': row['status'], 'position': row['position'], 'started_at': row['started_at'],
                                    'elapsed_seconds': row['elapsed_seconds'], 'first': first, 'turns': turns,
                                    'actions': actions, 'receipts': receipts,
                                    'owner': {'role': member['role'], 'is_participant': member['is_participant'],
                                              'owns_assessment': row['owner_user_id'] == scenario.participant}})

    return server


def main():
    actor = sys.argv[1] if len(sys.argv) > 1 else 'member'
    if actor not in ('member', 'admin'):
        raise RuntimeError('Expected a synthetic member or admin owner')
    dsn = os.environ['TEST_DATABASE_URL']
    target = conninfo_to_dict(dsn)
    if (target.get('host') not in ('127.0.0.1', 'localhost')
            or 'test' not in target.get('dbname', '').lower()
            or target.get('dbname') == os.getenv('DB_NAME')):
        raise RuntimeError('A separate loopback test/pytest database is required')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with isolated_release_db(dsn, monkeypatch) as connect, recovery_scenario(
            connect, monkeypatch, owner_role=actor,
        ) as scenario:
            server = build(scenario)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(('127.0.0.1', 0))
                port = listener.getsockname()[1]
                print(f'U02_READY {json.dumps({"port": port})}', flush=True)
                server.run(sockets=[listener])


if __name__ == '__main__':
    main()
