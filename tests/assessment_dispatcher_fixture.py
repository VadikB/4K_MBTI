"""Run the production FastAPI lifecycle and dispatcher against one owned test database."""

from contextlib import contextmanager
from io import BytesIO
import json
import os
import re
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import httpx2
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pypdf import PdfReader


def _wait(read, ready, *, seconds=25):
    end = monotonic() + seconds
    while True:
        value = read()
        if ready(value):
            return value
        if monotonic() >= end:
            raise AssertionError(f"Dispatcher state timed out: {value}")
        sleep(0.06)


@contextmanager
def _app_process(dsn, directory, label, owner_session):
    from Api.routes import SESSION_COOKIE_NAME

    port_file = directory / f"{label}.port"
    log_file = directory / f"{label}.log"
    target = conninfo_to_dict(dsn)
    env = {name: os.environ[name] for name in ('PATH', 'HOME', 'TMPDIR', 'SYSTEMROOT') if name in os.environ}
    env.update(PYTHON_DOTENV_DISABLED='1', DB_HOST=target['host'], DB_PORT=target.get('port', '5432'),
               DB_NAME=target['dbname'], DB_USER=target['user'], DB_PASSWORD=target.get('password', ''),
               DB_POOL_MIN_SIZE='0', DB_POOL_TIMEOUT_SECONDS='3', DEEPSEEK_MAX_CONCURRENCY='1')
    with log_file.open('w') as log:
        process = subprocess.Popen([sys.executable, '-m', __name__, str(port_file)],
                                   env=env, stdout=log, stderr=subprocess.STDOUT)
    client = None
    try:
        def started():
            assert process.poll() is None, log_file.read_text()
            return port_file.read_text().strip() if port_file.exists() else None

        port = _wait(started, bool)
        client = httpx2.Client(base_url=f'http://127.0.0.1:{port}', timeout=5,
                               cookies={SESSION_COOKIE_NAME: owner_session}, trust_env=False)

        def health():
            assert process.poll() is None, log_file.read_text()
            try:
                return client.get('/health/ready').status_code
            except httpx2.ConnectError:
                return None

        _wait(health, lambda status: status == 200)
        yield client, process.pid
        assert client.post('/__legacy02_dispatcher/stop').status_code == 204
        assert process.wait(timeout=12) == 0, log_file.read_text()
        evidence = log_file.read_text()
        assert 'LEGACY02_RUNTIME_SQL_OK ' in evidence, evidence
        for line in evidence.splitlines():
            if line.startswith(('LEGACY02_BOOTSTRAP_SQL ', 'LEGACY02_RUNTIME_SQL_OK ')):
                print(label, line)
    finally:
        if client is not None:
            client.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def run_autonomous_student(connect, planned, plan, owner_session):
    from Api.assessment import m6, results, storage
    from Api.m5_case_runtime import checksum
    from tests.assessment_assignment_fixtures import payload

    identity = planned['assessment_id']
    plan_checksum = checksum(plan)
    with connect() as connection:
        dsn = make_conninfo(os.environ['TEST_DATABASE_URL'], dbname=connection.info.dbname)
    runtime = f'/users/assessment/{identity}/runtime'
    archive = f'/users/assessment/m8/cycles/{identity}'
    answer = 'Проверю условия и зафиксирую результат сверки.'
    with TemporaryDirectory(prefix='legacy02-dispatcher-') as directory:
        directory = Path(directory)
        with _app_process(dsn, directory, 'before-restart', owner_session) as (client, initial_pid):
            payload(client.post(f'{runtime}/prepare'))
            for position, entry in enumerate(plan['route']):
                ready = _wait(lambda: payload(client.get(runtime)), lambda state: state['position'] == position
                              and (state['current_situation'] or {}).get('state') == 'ready')
                assert ready['assignment_id'] == planned['assignment_id']
                assert ready['current_situation']['case_id'] == entry['case']['id']
                action = 'start' if position == 0 else 'next'
                active = payload(client.post(f'{runtime}/commands', json={
                    'kind': action, 'request_id': f'autonomous-{action}-{position}', 'expected_position': position,
                }))
                situation = active['current_situation']
                assert situation['state'] == 'active' and situation['materials']
                if position == len(plan['route']) - 1:
                    assert client.post('/__legacy02_dispatcher/reserve-transport').status_code == 204
                closed = payload(client.post(f'{runtime}/commands', json={
                    'kind': 'submit', 'request_id': f'autonomous-submit-{position}', 'expected_position': position,
                    'situation_id': situation['situation_id'], 'expected_revision': situation['revision'],
                    'recipients': ['participant'], 'text': answer,
                }))
            assert closed['waiting_for_result']
            def queued_work():
                with connect() as connection:
                    assert not results.logical(connection, identity)
                    return connection.execute("""SELECT id FROM assessment_work WHERE assessment_id=%s
                        AND kind='m6_indicator' AND state='queued' ORDER BY id""", (identity,)).fetchall()

            queued = _wait(queued_work, bool)

        with _app_process(dsn, directory, 'after-restart', owner_session) as (client, restarted_pid):
            assert restarted_pid != initial_pid
            report_status = _wait(lambda: payload(client.get(f'{archive}/status')),
                                  lambda status: status['report_id'] is not None, seconds=45)
            report_id = report_status['report_id']
            saved = payload(client.get(f'{archive}/results'))
            report = payload(client.get(f'{archive}/reports/latest'))
            assert report['id'] == report_id
            assert saved['results']['results_version'] == 'assessment-results/1.0.0'
            assert saved['assessment_id'] == report['assessment_id'] == identity
            assert saved['revision_id'] == report['results_revision_id']
            pdf = client.get(f'/users/assessment/m8/reports/{report_id}/pdf')
            assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF')
            assert PdfReader(BytesIO(pdf.content)).pages
            with connect() as connection:
                packet = m6.collection(connection, identity)
                assert packet['ready_for_total'] and packet['accepted_pairs'] == packet['expected_pairs'] == 39
                assert len(packet['closed_as']) == 5
                assert results.latest_report(connection, identity)['c67']['descriptive']['semantic_validation']['status'] == 'accepted'
                assert connection.execute("""SELECT count(*) AS count FROM assessment_history h
                    JOIN assessment_situations s ON s.situation_id=h.situation_id
                    WHERE s.assessment_id=%s AND h.payload->>'submission'='true'""", (identity,)).fetchone()['count'] == 5
                resumed = connection.execute("""SELECT id,state FROM assessment_work
                    WHERE id=ANY(%s) ORDER BY id""", ([item['id'] for item in queued],)).fetchall()
                assert resumed == [{**item, 'state': 'completed'} for item in queued]
                closure = storage.assessment(connection, identity)['collection_json']
                assert closure['plan_checksum'] == saved['results']['partial_result']['plan_revision_id'] == plan_checksum
                assert connection.execute("""SELECT count(*) AS count FROM assessment_work
                    WHERE assessment_id=%s AND kind='report' AND state='completed'""", (identity,)).fetchone()['count'] == 1
    print(f'LEGACY02_AUTONOMOUS_PASS Student 1.0, AS=5, M6=39, restored work={len(queued)}, C56+C67+PDF')


def _serve(port_file):
    from Api import database
    from Api.assessment import worker
    from Api.llm import deepseek_gateway
    from fastapi import Response
    from fastapi.routing import APIRouter
    from tests.assessment_report_fixture import ControlledReportGateway
    from tests.integration.test_assessment_assignment_db import (
        _addressed_review_provider, _controlled_m6, assessment_sql_cursor,
    )
    import uvicorn

    assert os.environ.get('DB_HOST') in {'localhost', '127.0.0.1'}
    assert os.environ.get('DB_NAME', '').startswith('specialist_release_pytest_')
    assert os.environ.get('PYTHON_DOTENV_DISABLED') == '1'
    boot = True
    bootstrap = set()
    runtime = {'statements': 0, 'legacy_relations': set()}

    def observe(statement, relations):
        if boot:
            sql = re.match(r'^\s*(?:(?:CREATE|ALTER|DROP)\s+(?:OR REPLACE |UNIQUE )?\w+|\w+)', statement, re.I)
            if relations and sql:
                bootstrap.update((sql[0].strip().upper(), name) for name in relations)
            return
        runtime['statements'] += 1
        runtime['legacy_relations'].update(relations)
        assert not relations, sorted(relations)

    database._connection_pool.kwargs['cursor_factory'] = assessment_sql_cursor(observe)
    prepare = _addressed_review_provider(database.get_connection, 'CASE.STUD.03')

    def controlled_provider(_dispatcher, messages, job):
        provider = _controlled_m6 if job['kind'] == 'm6_indicator' else prepare
        return provider(messages, job)

    worker.Dispatcher.provider = controlled_provider
    deepseek_gateway.DeepSeekGateway = ControlledReportGateway
    from main import app

    boot = False
    print('LEGACY02_BOOTSTRAP_SQL', json.dumps(sorted(bootstrap)), flush=True)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level='warning'))
    control = APIRouter(prefix='/__legacy02_dispatcher')

    @control.post('/reserve-transport')
    def reserve():
        assert worker.dispatcher.slots.acquire(timeout=4)
        return Response(status_code=204)

    @control.post('/stop')
    def stop():
        server.should_exit = True
        return Response(status_code=204)

    app.include_router(control)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        port_file.write_text(str(listener.getsockname()[1]))
        server.run(sockets=[listener])
    assert runtime['statements'] > 0 and not runtime['legacy_relations'], runtime
    print('LEGACY02_RUNTIME_SQL_OK', json.dumps({'statements': runtime['statements'], 'legacy_relations': []}), flush=True)


if __name__ == '__main__':
    _serve(Path(sys.argv[1]))
