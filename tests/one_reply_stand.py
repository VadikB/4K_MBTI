"""Штатная v2, изолированное подключение и явно подтверждённый синтетический М4."""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import assessment_contexts, auth_service, database, m5_one_reply_catalog as bank
from Api import routes, web_session_service as sessions
from Api.assessment import routes as assessment_routes, storage, worker
from Api.assessment.legacy_cleanup_catalog import verify_target
from Api.config import settings
from Api.schema_bootstrap import check_schema, fingerprint, schema_marker, source_hash
from scripts import test_stand, release_specialist_test
from tests.assessment_assignment_fixtures import LOCAL_SUPERADMIN_EMAIL, confirm_profile, payload
from tests.integration.test_assessment_program_assignment_http_db import AssignmentContext, confirm_questionnaire, sign_in
from tests.integration.test_assessment_program_installation_db import sources
from tests.one_reply_support import provider_response, user_context


_START_APPLICATION = """
from fastapi.testclient import TestClient
from main import app
from Api.assessment.worker import dispatcher
# Запуск с управляемой очередью. Никаких внешних отправок или новой фоновой работы.
dispatcher.start = lambda: None
with TestClient(app) as client:
    response = client.get('/health/ready')
    assert response.status_code == 200 and response.json()['database'] == 'ready'
"""


def verify(c):
    check_schema(c)
    verify_target(c)
    assert schema_marker(c) == dict(version=2, source_hash=source_hash(), schema_hash=fingerprint(c))


def restart(state, env):
    subprocess.run([sys.executable, "scripts/test_stand.py", "bootstrap", "--state", str(state)],
                   cwd=bank.ROOT, check=True, env=env, timeout=300)


@pytest.fixture
def or_db(test_database_url, tmp_path, monkeypatch):
    params = conninfo_to_dict(test_database_url)
    if params.get("host") not in {"127.0.0.1", "localhost"} or int(params.get("port", 5432)) == 55432:
        pytest.skip("Требуется отдельная loopback PostgreSQL 16")
    with psycopg.connect(test_database_url) as admin:
        assert admin.info.server_version // 10000 == 16
    state = tmp_path / "stand.json"
    admin_url = make_conninfo(test_database_url, dbname="postgres")
    monkeypatch.setenv("STAND_ADMIN_URL", admin_url)
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "HOME", "STAND_ADMIN_URL", "TMPDIR") if k in os.environ}
    subprocess.run([sys.executable, "scripts/test_stand.py", "create", "--state", str(state),
                    "--provider", "disabled"], cwd=bank.ROOT, env=env, check=True)
    data = json.loads(state.read_text())
    dsn = make_conninfo(test_database_url, dbname=data["database"])

    pool = ConnectionPool(dsn, kwargs={"row_factory": dict_row}, min_size=0, max_size=6, open=True)

    @contextmanager
    def connect():
        with pool.connection() as c:
            yield c

    connect.fresh = lambda: psycopg.connect(dsn, row_factory=dict_row)
    try:
        for key, value in test_stand.environment(data).items():
            if key.startswith("AGENT4K_"):
                monkeypatch.setenv(key, value)
        connect.restart = lambda: restart(state, env)
        connect.application_check = lambda: subprocess.run(
            [sys.executable, "-B", "-c", _START_APPLICATION], cwd=bank.ROOT, check=True,
            env=test_stand.environment(data), timeout=300)
        connect.restart()
        with connect() as c:
            verify(c)
        for module in (routes, sessions, auth_service, database):
            monkeypatch.setattr(module, "get_connection", connect)
        monkeypatch.setattr(worker.dispatcher, "notify", lambda: None)
        with monkeypatch.context() as setup:
            publisher, _, _ = sources.__wrapped__(connect, setup)
        connect.publisher = publisher
        monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
        yield connect
        connect.restart()
        with connect() as c:
            verify(c)
    finally:
        pool.close()
        subprocess.run([sys.executable, "scripts/test_stand.py", "destroy", "--state", str(state)],
                       cwd=bank.ROOT, check=True, env=env)


def install(c, publisher):
    return release_specialist_test.install_working_on_stand(c, publisher=publisher)


def install_archived_shared(c, publisher, monkeypatch):
    """Create the original shared 2.4 definition for compatibility tests."""
    from Api import specialist_publication
    from Api.assessment import one_reply

    contract = release_specialist_test.preview(one_reply=True)
    with monkeypatch.context() as archived:
        archived.setattr(one_reply, "require_publication_version", one_reply.require_program_environment)
        return specialist_publication.publish(
            c, publisher=publisher, role_id=release_specialist_test._role(c, contract),
            route=contract["route"], reason="Archived shared 2.4 compatibility fixture",
            package_version=bank.PACKAGE_VERSION,
        )


def controlled_as(request, job):
    assert job["kind"] in ("prepare", "review")
    return {"content": json.dumps(provider_response(request), ensure_ascii=False)}


def user(c, org, name, role="member"):
    uid = c.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
                    (name + "@example.test", "Участник " + name)).fetchone()["id"]
    c.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
        VALUES(%s,%s,%s,'admin_add',TRUE)""", (org, uid, role))
    return uid


def mandate(c, participant, assignment, professional=None):
    version = assessment_contexts.create_user_context_draft(c, user_id=participant,
        identity={"full_name": "Синтетический специалист"},
        professional={**(professional or user_context()), "one_reply_assignment": assignment})
    assessment_contexts.confirm_user_context(c, version_id=version, user_id=participant)


ANSWERS = {"answer_1": "Проверяю заявки и предлагаю варианты.",
           "answer_2": "Оцениваю работу коллег и уточняю условия.",
           "answer_3": "Согласование остаётся за руководителем."}


@contextmanager
def organization(connect, monkeypatch, program, *, code="training", ref="specialist-pilot"):
    clock = SimpleNamespace(now=datetime.now(timezone.utc))
    monkeypatch.setattr(storage, "now", lambda connection: clock.now)
    with connect() as c:
        org = c.execute("INSERT INTO organizations(code,name) VALUES(%s,%s) RETURNING id",
                        (code, "Учебная организация " + code)).fetchone()["id"]
        participant = user(c, org, code + "-member")
        administrator = user(c, org, code + "-admin", "admin")
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    with ExitStack() as stack:
        def signed_in(uid):
            client = stack.enter_context(TestClient(app))
            if uid is not None:
                sign_in(client, uid)
            return client

        admin, owner, platform = map(signed_in, (administrator, participant, connect.publisher))
        base = f"/users/admin/organizations/{org}"
        payload(platform.put(base + "/assessment-program", json={
            "program_definition_id": program["program_id"], "operation_id": "initial-connect"}))
        confirm_questionnaire(admin, SimpleNamespace(path=base, program={"assignment_ref": ref}))
        yield SimpleNamespace(app=app, connect=connect, admin=admin, owner=owner, platform=platform, program=program,
            signed_in=signed_in, clock=clock, organization=org, participant=participant, administrator=administrator,
            path=base, assign_path=base + "/assessment-assignments", operator=connect.publisher)


def issue(s, program, uid, operation):
    return payload(s.admin.post(s.assign_path, json={"user_ids": [uid], "assignment_ref": "specialist-pilot",
        "program_definition_id": program["program_id"], "operation_id": operation}))["items"][0]["assignment_id"]


def prepare(s, *, professional=None):
    with s.connect() as c:
        mandate(c, s.participant, s.assignment, professional)
    confirm_profile(s.owner, s.participant, ANSWERS)
    prepared = payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"))
    s.identity = prepared["assessment_id"]
    s.url = f"/users/assessment/{s.identity}"
    assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"


@pytest.fixture
def one_reply_ready(or_db, monkeypatch):
    with or_db() as c:
        program = install(c, or_db.publisher)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "initial-issue")
        prepare(s)
        yield s


@pytest.fixture
def historical_one_reply_ready(or_db, monkeypatch):
    """Freeze a plan as it existed before №02 and use the real compatibility reader."""
    from Api.assessment import submission

    with or_db() as c:
        program = install(c, or_db.publisher)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "initial-issue")
        with monkeypatch.context() as legacy:
            legacy.setattr(submission, "freeze", lambda: {})
            prepare(s)
        yield s
