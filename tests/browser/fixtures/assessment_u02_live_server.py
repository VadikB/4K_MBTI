"""Loopback fixture with a fresh DB and the actual Assessment HTTP routes for Chromium U02."""

from datetime import timedelta
import json
import os
from pathlib import Path
import re
import socket
import sys
from types import SimpleNamespace
from typing import Literal

from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from psycopg.conninfo import conninfo_to_dict
import pytest
import uvicorn

from Api import auth_service, routes, specialist_publication
from Api.config import settings
from Api.m5_case_runtime import checksum
from Api.assessment import retirement, routes as assessment_routes, storage
from tests.assessment_assignment_fixtures import isolated_release_db, publish_cabinet_program_successor
from tests.assessment_report_fixture import publish_controlled_result
from tests.integration.test_assessment_assignment_db import _controlled_as
from tests.integration.test_assessment_recovery_db import _fail, _publish, _work, recovery_scenario
from tests.integration.test_assessment_runtime_db import drain


ROOT = Path(__file__).resolve().parents[3]
SYNTHETIC_DIALOGUE = '0.0.902'


def publish_browser_dialogue(connection, program, publisher, participant):
    """Keep the original passport checks, but publish only a synthetic test edition."""
    if (program != 'specialist' or not re.fullmatch(r'specialist_release_pytest_[0-9a-f]{32}', connection.info.dbname)
            or connection.info.hostaddr != '127.0.0.1' or connection.info.port == 55432):
        raise RuntimeError('Expected the disposable browser fixture')
    archived = specialist_publication.m5_specialist_passport_catalog
    build_definition = specialist_publication._program

    def definition(*args):
        value = build_definition(*args)
        assert retirement.retired(value)
        return {**value, 'version': SYNTHETIC_DIALOGUE}

    # The file reader still checks the exact archived manifest and all its checksums.
    # Bind the publisher's lookup and the new definition to the same test version.
    # No retirement guards are changed, even temporarily.
    bank = SimpleNamespace(**{**vars(archived), 'PROGRAM_VERSION': SYNTHETIC_DIALOGUE})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(specialist_publication, 'm5_specialist_passport_catalog', bank)
        patch.setattr(specialist_publication, '_program', definition)
        published = _publish(connection, program, publisher, participant)
    assert published['program_version'] == SYNTHETIC_DIALOGUE
    assert not connection.execute("""SELECT 1 FROM assessment_program_definitions
        WHERE code='specialist_pilot' AND version='2.3'""").fetchone()
    return published


def build(scenario, *, versions=None):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    app.mount('/web', StaticFiles(directory=ROOT / 'web'), name='web')
    server = uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False,
                                          timeout_keep_alive=2, timeout_graceful_shutdown=8))

    @app.get('/', response_class=HTMLResponse)
    def index():
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
        if versions:
            return html
        # The draft harness calls the real source entry point in a synthetic session.
        return re.sub(r'<script\b[^>]*>.*?</script>', '', html, flags=re.S | re.I)

    @app.get('/app-config.js')
    def app_config():
        return Response('', media_type='application/javascript')

    @app.get('/__u02/ready')
    def ready():
        return {'ready': True}

    @app.get('/__u02/cabinet')
    def cabinet_scope():
        if not versions:
            return {}
        with scenario.connect() as connection:
            person = connection.execute('SELECT email FROM users WHERE id=%s', (scenario.participant,)).fetchone()
        return {'assessment_id': scenario.identity, 'assignment_id': scenario.assignment, 'owner_id': scenario.participant,
                'organization_id': scenario.organization, 'email': person['email'],
                'versions': [{key: version[key] for key in ('id', 'name', 'version', 'assignment_ref')}
                             for version in versions]}

    @app.get('/__u02/session')
    def session(response: Response, actor: Literal['owner', 'other-admin', 'platform'] = 'owner'):
        key = routes.SESSION_COOKIE_NAME
        account = {'owner': scenario.owner, 'other-admin': scenario.admin, 'platform': scenario.platform}[actor]
        response.set_cookie(key, account.cookies[key], httponly=True, samesite='strict')
        return {'assessment_id': scenario.identity, 'owner_id': scenario.participant,
                'situation_id': scenario.current['situation_id'] if scenario.current else None}

    @app.post('/__u02/control/{action}')
    def control(action: Literal['fail-turn', 'drain', 'tick', 'expire', 'revoke', 'stop', 'publish-result']):
        if action == 'publish-result':
            saved, published = publish_controlled_result(scenario.connect, scenario.identity, at=scenario.clock.now)
            return {'assessment_id': saved['assessment_id'], 'results_id': saved['id'],
                    'results_revision_id': saved['revision_id'], 'report_id': published['id'],
                    'status': published['status'], 'partial_result': saved['results']['partial_result']}
        if action == 'fail-turn':
            work = _fail(scenario, _work(scenario, 0, 'dialogue'))
            return {'work_id': str(work['id']), 'failure_version': work['attempt']}
        if action == 'drain':
            return {'processed': drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)}
        if action == 'tick':
            scenario.clock.now += timedelta(seconds=20)
        elif action == 'expire':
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
            positions = connection.execute('''SELECT situation_id,position,case_id,state,presented_at,closed_at,close_reason,final_json,final_checksum
                FROM assessment_situations WHERE assessment_id=%s ORDER BY position''', (scenario.identity,)).fetchall()
            first_id = positions[0]['situation_id'] if positions else None
            first = connection.execute('''SELECT state,revision,draft_json,close_reason FROM assessment_situations
                WHERE situation_id=%s''', (first_id,)).fetchone()
            turns = [entry for entry in storage.history(connection, first_id)
                     if entry['kind'] == 'turn' and entry['author'] == 'participant'] if first_id else []
            actions = connection.execute('''SELECT request_id,request_json->>'kind' AS kind,state FROM assessment_actions
                WHERE assessment_id=%s ORDER BY created_at,id''', (scenario.identity,)).fetchall()
            receipts = connection.execute('''SELECT request_id,work_id,failure_version FROM assessment_recovery_receipts
                WHERE assessment_id=%s ORDER BY created_at''', (scenario.identity,)).fetchall()
            if versions:
                for position in positions:
                    final = position.pop('final_json')
                    if final is None:
                        continue
                    assert checksum(final) == position['final_checksum']
                    submissions = [item for item in final['history']
                                   if item['kind'] == 'turn' and item['author'] == 'participant'
                                   and (item['payload'] or {}).get('submission') is True]
                    position['submission_checksum'] = checksum(submissions)
                    position['submission_count'] = len(submissions)
                assert connection.execute("SELECT to_regclass('m5_cycles') AS cycles, "
                                          "to_regclass('m5_cycle_sessions') AS sessions").fetchone() == {
                                              'cycles': None, 'sessions': None,
                                          }
                return storage.encoded({
                    'assessment_id': row['assessment_id'], 'assignment_id': row['assignment_id'], 'state': row['status'],
                    'close_reason': row['close_reason'],
                    'program_definition_id': row['program_definition_id'], 'plan_checksum': row['plan_checksum'],
                    'position': row['position'], 'positions': positions, 'started_at': row['started_at'],
                    'actions': actions, 'receipts': receipts,
                    'work': connection.execute('''SELECT kind,state,count(*) AS count FROM assessment_work
                        WHERE assessment_id=%s GROUP BY kind,state ORDER BY kind,state''', (scenario.identity,)).fetchall(),
                    'intervals': connection.execute('''SELECT kind,started_at,ended_at FROM assessment_clock_intervals
                        WHERE assessment_id=%s ORDER BY started_at,id''', (scenario.identity,)).fetchall(),
                    'legacy': {'cycles': 0, 'sessions': 0},
                })
            return storage.encoded({'state': row['status'], 'position': row['position'], 'started_at': row['started_at'],
                                    'elapsed_seconds': row['elapsed_seconds'], 'first': first, 'turns': turns,
                                    'actions': actions, 'receipts': receipts,
                                    'owner': {'role': member['role'], 'is_participant': member['is_participant'],
                                              'owns_assessment': row['owner_user_id'] == scenario.participant}})

    return server


def main():
    actor = sys.argv[1] if len(sys.argv) > 1 else 'member'
    program = sys.argv[2] if len(sys.argv) > 2 else None
    if actor not in ('member', 'admin') or program not in (None, 'specialist', 'student'):
        raise RuntimeError('Expected a synthetic member or admin owner')
    dsn = os.environ['TEST_DATABASE_URL']
    target = conninfo_to_dict(dsn)
    if (target.get('host') not in ('127.0.0.1', 'localhost')
            or 'test' not in target.get('dbname', '').lower()
            or target.get('dbname') == os.getenv('DB_NAME')):
        raise RuntimeError('A separate loopback test/pytest database is required')
    with pytest.MonkeyPatch.context() as monkeypatch:
        with isolated_release_db(dsn, monkeypatch) as connect, recovery_scenario(
            connect, monkeypatch, owner_role=actor, program=program or 'specialist',
            open_first=program is None, prepare_first=program is None,
            specialist_publisher=publish_browser_dialogue,
        ) as scenario:
            with connect() as connection:
                pinned = storage.assessment(connection, scenario.identity, lock=False)['plan_json']['program']
            assert retirement.retired({'code': 'specialist_pilot', 'version': '2.3'})
            assert not retirement.retired(pinned)
            if program:
                monkeypatch.setattr(settings, 'auth_magic_link_dev_mode', False)
                monkeypatch.setattr(routes.interviewer_agent, 'backfill_user_profile', lambda _user_id: None)
                salt, password_hash = auth_service._hash_password('Cabinet-synthetic-03!')
                with connect() as connection:
                    connection.execute("""INSERT INTO auth_password_credentials (user_id,email,password_hash,password_salt)
                        SELECT id,email,%s,%s FROM users WHERE id=%s""", (password_hash, salt, scenario.participant))
            server = build(scenario, versions=publish_cabinet_program_successor(scenario) if program else None)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(('127.0.0.1', 0))
                port = listener.getsockname()[1]
                print('U02_READY ' + json.dumps({'port': port, 'program': pinned}), flush=True)
                server.run(sockets=[listener])


if __name__ == '__main__':
    main()
