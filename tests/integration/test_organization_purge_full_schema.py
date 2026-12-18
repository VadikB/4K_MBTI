"""HTTP and database regression coverage for P4K-SUP-UX-ORG-DELETE-01."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Error, errors, sql
from psycopg.types.json import Jsonb
import pytest

from Api import (
    auth_service, educational_project_organization_routes, educational_project_organizations,
    org_access, routes, telegram_channel, telegram_channel_routes, telegram_subjects, web_session_service,
)
from Api.assessment import incidents, problems, report, results, runtime, storage, total, worker
from Api.config import settings
from Api.deletion_ledger import assert_reconciled, read_intents
from scripts import purge_test_organization, replay_deletion_ledger
from tests.assessment_assignment_fixtures import payload, release_db
from tests.assessment_report_fixture import ControlledReportGateway
from tests.integration.test_assessment_m6_db import assessed, close_current, fanout, pairs
from tests.integration.test_assessment_runtime_db import T, assigned, command, fake

pytestmark = pytest.mark.integration
REGISTER = "/integration/v1/educational-project-organizations"
AUTHORIZATION = {"Authorization": "Bearer synthetic-only-organization-purge-integration"}


@pytest.fixture
def session_factory(release_db, monkeypatch, tmp_path):
    for module in (routes, auth_service, web_session_service, telegram_channel_routes,
                   educational_project_organization_routes, replay_deletion_ledger):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    web_session_service.web_session_service.ensure_schema()
    ledger = tmp_path / "deletion-ledger.jsonl"
    ledger.touch(mode=0o600)
    monkeypatch.setattr(settings, "deletion_ledger_path", str(ledger))
    monkeypatch.setattr(settings, "superadmin_emails_raw", org_access.LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(settings, "org_names_raw", "")
    monkeypatch.setattr(settings, "org_admin_emails_raw", "")
    monkeypatch.setattr(settings, "tg_project_organization_registration_enabled", True)
    monkeypatch.setattr(settings, "tg_bot_integration_token", AUTHORIZATION["Authorization"].split()[1])
    monkeypatch.setattr(settings, "app_base_url", educational_project_organizations.TEST_ORIGIN)
    monkeypatch.setattr(settings, "app_origin_mode", "public")
    with release_db() as c:
        educational_project_organizations.ensure_schema(c)
        telegram_channel.ensure_schema(c)

    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(telegram_channel_routes.router)
    app.include_router(educational_project_organization_routes.router)
    with ExitStack() as stack:
        def signed_in(user_id, selected_organization_id=None):
            http = stack.enter_context(TestClient(app))
            token = web_session_service.web_session_service.create_session(
                user_id, selected_organization_id=selected_organization_id,
            )
            http.cookies.set(routes.SESSION_COOKIE_NAME, token)
            return http

        yield signed_in, ledger


def organization_url(target):
    return f"/users/admin/organizations/{target}"


def preview_command(http, target):
    preview = payload(http.get(organization_url(target) + "/purge-preview"))
    return preview, {
        "operation_id": "organization-purge-" + uuid4().hex,
        "preview_fingerprint": preview["fingerprint"],
        "acknowledge_irreversible": True,
    }


def read_receipt(http, target, request):
    return http.get(organization_url(target) + "/purge/operations/" + request["operation_id"],
                    params={"preview_fingerprint": request["preview_fingerprint"]})


def create_organization(c, code, name=None):
    return c.execute("INSERT INTO organizations(code,name) VALUES(%s,%s) RETURNING id",
                     (code, name or code)).fetchone()["id"]


def add_operation(c, assignment_ref, key):
    c.execute("""INSERT INTO educational_channel_operations(assignment_ref,idempotency_key,
        request_checksum,request_json,execution_json,status) VALUES(%s,%s,'synthetic','{}','{}','processing')""",
        (assignment_ref, key))


def add_context(c, organization, subject, project_code, ref):
    user = telegram_subjects.load(c, subject, organization)["runtime_owner_id"]
    snapshot = {"project": {"code": project_code}}
    c.execute("""INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
        recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum)
        VALUES('4k_tg_bot',%s,%s,%s,%s,'canonical-ref','awaiting_admission',%s,%s)""",
        (ref, organization, user, subject, Jsonb(snapshot), telegram_channel.checksum(snapshot)))
    return user


def test_telegram_project_purge_binds_actor_scope_and_preserves_registration(
    release_db, session_factory, monkeypatch,
):
    signed_in, ledger = session_factory
    with release_db() as c:
        actor = routes._ensure_admin_user(c).id
        other_actor = c.execute("INSERT INTO users(email) VALUES('second-operator@example.test') RETURNING id").fetchone()["id"]
    monkeypatch.setattr(settings, "superadmin_emails_raw",
                        org_access.LOCAL_SUPERADMIN_EMAIL + ",second-operator@example.test")
    http, other = signed_in(actor), signed_in(other_actor)
    project = {"project_ref": "project:71", "project_code": "PRJ-A11223344556"}
    incoming = payload(http.post(REGISTER, json=project, headers=AUTHORIZATION))
    target = int(incoming["organization_ref"].split(":")[1])
    control_project = {"project_ref": "project:72", "project_code": "PRJ-A11223344557"}
    control = int(payload(http.post(REGISTER, json=control_project, headers=AUTHORIZATION))[
        "organization_ref"].split(":")[1])
    subject, control_subject = str(uuid4()), str(uuid4())
    ref, control_ref = "external-target-ref", "external-control-ref"
    monkeypatch.setattr(settings, "tg_student_channel_enabled", True)
    monkeypatch.setattr(settings, "tg_student_organization_id", target)
    monkeypatch.setattr(settings, "tg_student_allowed_subjects", frozenset({subject}))
    monkeypatch.setattr(settings, "tg_student_allowed_project_code", project["project_code"])
    subject_request = {"source_system": "telegram_student_bot", "external_subject_ref": subject,
                       "organization_ref": incoming["organization_ref"]}
    subject_path = "/integration/v1/subjects/resolve"
    assert payload(http.post(subject_path, json=subject_request, headers=AUTHORIZATION))["status"] == "provisioned"
    with release_db() as c:
        user = add_context(c, target, subject, project["project_code"], ref)
        former_subject = str(uuid4())
        telegram_subjects.resolve(c, external_subject_ref=former_subject, organization_id=target)
        former_user = telegram_subjects.load(c, former_subject, target)["runtime_owner_id"]
        c.execute("DELETE FROM organization_memberships WHERE organization_id=%s AND user_id=%s",
                  (target, former_user))
        telegram_subjects.resolve(c, external_subject_ref=control_subject, organization_id=control)
        other_user = add_context(c, control, control_subject, control_project["project_code"], control_ref)
        add_operation(c, ref, "same-key")
        add_operation(c, control_ref, "same-key")
        # A pre-upgrade orphan must survive, even after the constraint is installed.
        c.execute("ALTER TABLE educational_channel_operations DROP CONSTRAINT educational_channel_operations_context_fk")
        add_operation(c, "unknown-historical-ref", "same-key")
        telegram_channel.ensure_channel_operation_link(c)
        telegram_channel.ensure_channel_operation_link(c)
        assert c.execute("SELECT email FROM users WHERE id=%s", (user,)).fetchone()["email"] is None

    # A session scoped to this organization must survive having its selection cleared.
    http = signed_in(actor, target)
    path = organization_url(target) + "/purge"
    with release_db() as c:
        role = c.execute("INSERT INTO platform_roles(code,name) VALUES('purge-test-role','Platform fixture') RETURNING id").fetchone()["id"]
        permission = c.execute("INSERT INTO platform_permissions(code) VALUES('purge-test-permission') RETURNING id").fetchone()["id"]
        c.execute("INSERT INTO platform_role_permissions(platform_role_id,permission_id) VALUES(%s,%s)",
                  (role, permission))
        c.execute("INSERT INTO user_platform_roles(user_id,platform_role_id) VALUES(%s,%s)", (former_user, role))
    protected, protected_request = preview_command(http, target)
    assert protected["execution_blockers"] == [{"user_id": former_user, "email": None, "reason": "platform_account"}]
    assert http.post(path, json=protected_request).json()["detail"] == "CANNOT_PURGE_ORGANIZATION_WITH_PLATFORM_ACCOUNT"
    with release_db() as c:
        c.execute("UPDATE user_platform_roles SET revoked_at=NOW() WHERE user_id=%s", (former_user,))
    preview, request = preview_command(http, target)
    assert preview["accounts"] == [
        {"user_id": identity, "email": None, "will_delete_account": True, "preserved_reason": None}
        for identity in (user, former_user)
    ]
    assert preview["tables"]["public.educational_channel_operations"] == 1
    assert "public.web_user_sessions" not in preview["tables"]
    assert other.post(path, json=request).json()["detail"] == "PURGE_PREVIEW_STALE"
    assert http.post(organization_url(control) + "/purge", json=request).json()["detail"] == "PURGE_PREVIEW_STALE"
    assert http.post(path, json={**request, "acknowledge_irreversible": False}).status_code == 400
    assert read_receipt(http, target, request).status_code == 404
    with release_db() as locked:
        purge_test_organization.build_purge_plan(locked, target)
        with pytest.raises(errors.LockNotAvailable), release_db() as writer:
            writer.execute("SET LOCAL lock_timeout='100ms'")
            add_operation(writer, ref, "contended-with-plan")
    with release_db() as c:
        add_operation(c, ref, "arrived-after-preview")
    assert http.post(path, json=request).json()["detail"] == "PURGE_PREVIEW_STALE"
    assert read_intents(str(ledger)) == []
    preview, request = preview_command(http, target)
    assert preview["tables"]["public.educational_channel_operations"] == 2
    response = payload(http.post(path, json=request))
    assert target not in {item["id"] for item in response["items"]}
    assert payload(read_receipt(http, target, request)) == {
        "ok": True, "organization_id": target, "operation_id": request["operation_id"],
        "preview_fingerprint": request["preview_fingerprint"],
    }
    assert payload(http.post(path, json=request)) == response
    assert other.post(path, json=request).json()["detail"] == "DELETION_RECEIPT_ACTOR_MISMATCH"
    assert read_receipt(other, target, request).status_code == 409
    assert http.post(REGISTER, json=project, headers=AUTHORIZATION).json()["detail"] == "PROJECT_ORGANIZATION_CONFLICT"
    assert payload(http.post(REGISTER, json=control_project, headers=AUTHORIZATION))["status"] == "existing"
    assert http.post(subject_path, json=subject_request, headers=AUTHORIZATION).json()["detail"] == "SUBJECT_ORGANIZATION_NOT_AVAILABLE"
    retry = http.post(f"/integration/v1/educational-assignments/{ref}/channel-actions",
                      json={"schema_version": 1, "action_id": "old", "expected_revision": 0, "input": {}},
                      headers={**AUTHORIZATION, "Idempotency-Key": "same-key"})
    assert retry.status_code == 404
    with release_db() as c:
        assert not c.execute("SELECT 1 FROM users WHERE id=ANY(%s)", ([user, former_user],)).fetchone()
        assert not c.execute("SELECT 1 FROM external_educational_contexts WHERE assignment_ref=%s", (ref,)).fetchone()
        assert not c.execute("SELECT 1 FROM telegram_assessment_subjects WHERE external_subject_ref=%s", (subject,)).fetchone()
        assert c.execute("SELECT 1 FROM users WHERE id=%s", (other_user,)).fetchone()
        assert c.execute("SELECT organization_id FROM educational_project_organizations WHERE project_ref=%s",
                         (project["project_ref"],)).fetchone()["organization_id"] is None
        assert [row["assignment_ref"] for row in c.execute(
            "SELECT assignment_ref FROM educational_channel_operations ORDER BY assignment_ref").fetchall()
        ] == [control_ref, "unknown-historical-ref"]
        with pytest.raises(errors.ForeignKeyViolation), c.transaction():
            add_operation(c, ref, "late-insert")
        assert_reconciled(c, str(ledger))


def test_account_purge_removes_its_assessment_incidents_and_preserves_control(assigned):
    connect, identity, user, _ = assigned
    with connect() as connection:
        scope = storage.assessment(connection, identity)
        control = create_organization(connection, "observation-account-control")
        other_user = connection.execute(
            "INSERT INTO users(email) VALUES('observation-control@example.test') RETURNING id",
        ).fetchone()['id']
        control_assignment = connection.execute("""INSERT INTO organization_assessment_assignments
            (organization_id,recipient_user_id,assignment_ref,operation_id,request_fingerprint)
            VALUES(%s,%s,'observation-control','observation-control','observation-control') RETURNING id""",
            (control, other_user)).fetchone()['id']
        incidents.transition(connection, scope, 'calculation', 'account-test', 'failed', at=T)
        incidents.transition(connection, {'assignment_id': control_assignment, 'organization_id': control},
                             'assignment', 'account-control', 'failed', at=T)
        incidents.deliver(connection)

    with connect() as connection:
        counts = purge_test_organization.purge_account(connection, user_id=user)
        assert counts['public.preparation_observations'] == 2
        rows = connection.execute("""SELECT source, scope_json->>'assignment_id' AS assignment_id
            FROM preparation_observations ORDER BY source""").fetchall()
        assert rows == [{'source': source, 'assignment_id': str(control_assignment)}
                        for source in ('alarm', 'assessment_incident')]
        assert not connection.execute('SELECT 1 FROM assessments WHERE assessment_id=%s', (identity,)).fetchone()
        assert connection.execute('SELECT 1 FROM users WHERE id=%s', (other_user,)).fetchone()


def test_purge_verifies_full_assessment_and_derived_problems(assessed, session_factory):
    connect, identity, user, actor, _ = assessed
    signed_in, _ = session_factory
    http = signed_in(actor)
    close_current(assessed)
    with connect() as c:
        row = storage.assessment(c, identity)
        target = row["organization_id"]
        case = storage.current(c, row)
        problems.record(c, row, case, {"cause_key": "test-purge-scope"}, phase="admission", at=T)
        incidents.transition(c, row, "calculation", "synthetic-purge-incident", "failed", at=T)
        problems.reconcile(c)
        command(c, identity, user, "test-early-finish", {"kind": "finish"}, at=T)
        control = create_organization(c, "purge-control")
        published = c.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                              (row["program_definition_id"],)).fetchone()
    fanout(connect)
    assert pairs(connect) > 0
    with connect() as c:
        total.register(c, identity)
        job_id = c.execute("SELECT id FROM assessment_work WHERE assessment_id=%s AND kind='report'",
                           (identity,)).fetchone()["id"]
        job = worker.claim(c, job_id, at=datetime.now(timezone.utc))
    report.process(connect, job, gateway=ControlledReportGateway())
    with connect() as c:
        assert results.latest_report(c, identity)["c67"]["descriptive"]["status"] == "ready"

    preview, request = preview_command(http, target)
    tables = ("assessments", "assessment_situations", "assessment_history", "assessment_actions",
              "assessment_clock_intervals", "assessment_work", "assessment_llm_attempts",
              "assessment_m6_pairs", "assessment_m6_results", "m8_results", "m8_result_revisions",
              "m8_reports", "assessment_problem_outbox", "preparation_observations")
    for table in tables:
        assert preview["tables"]["public." + table] > 0, table
    payload(http.post(organization_url(target) + "/purge", json=request))
    payload(read_receipt(http, target, request))
    with connect() as c:
        for table in tables:
            assert c.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))).fetchone() is None, table
        assert c.execute("SELECT 1 FROM organizations WHERE id=%s", (control,)).fetchone()
        assert c.execute("SELECT * FROM assessment_program_definitions WHERE id=%s", (published["id"],)).fetchone() == published
        assert c.execute("SELECT to_regclass('m5_cycles') AS relation").fetchone()['relation'] is None


def test_late_provider_completion_cannot_recreate_work(assigned, session_factory):
    connect, identity, user, actor = assigned
    signed_in, _ = session_factory
    http = signed_in(actor)
    with connect() as c:
        runtime.prepare(c, identity, user, at=T)
        target = storage.assessment(c, identity)["organization_id"]
        work_id = c.execute("SELECT id FROM assessment_work WHERE assessment_id=%s", (identity,)).fetchone()["id"]
        job = worker.claim(c, work_id, at=T)
    seen = []

    def held_provider(prompt, claimed):
        preview, request = preview_command(http, target)
        assert preview["tables"]["public.assessment_work"] == 1
        payload(http.post(organization_url(target) + "/purge", json=request))
        seen.append(payload(read_receipt(http, target, request)))
        return fake(prompt, claimed)

    worker.process(connect, job, held_provider, at=T)
    assert len(seen) == 1
    with connect() as c:
        assert not c.execute("SELECT 1 FROM assessment_work WHERE id=%s", (work_id,)).fetchone()
        assert not c.execute("SELECT 1 FROM assessment_llm_attempts WHERE work_id=%s", (work_id,)).fetchone()


@pytest.mark.parametrize("entry", ["preview", "post"])
@pytest.mark.parametrize("existing", [False, True])
def test_purge_and_incident_writer_share_the_assessment_lock_order(assigned, session_factory, entry, existing):
    connect, identity, _, actor = assigned
    signed_in, ledger = session_factory
    client = signed_in(actor)
    with connect() as connection:
        scope = storage.assessment(connection, identity)
        target = scope["organization_id"]
        control = create_organization(connection, "incident-race-control")
        if existing:
            incidents.transition(connection, scope, "calculation", "concurrent-purge-incident", "failed", at=T)
    _, command_before = preview_command(client, target)
    url = organization_url(target)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connect() as writer, connect() as observer:
            writer.execute("SET LOCAL lock_timeout='8s'")
            writer.execute("SET LOCAL deadlock_timeout='100ms'")
            scope = storage.assessment(writer, identity)
            if entry == "preview":
                call = pool.submit(client.get, url + "/purge-preview")
            else:
                call = pool.submit(client.post, url + "/purge", json=command_before)
            deadline = monotonic() + 6
            while not observer.execute("""SELECT 1 FROM pg_stat_activity
                WHERE position('"assessments"' in query)>0
                  AND %s=ANY(pg_blocking_pids(pid))""", (writer.info.backend_pid,)).fetchone():
                assert monotonic() < deadline and not call.done(), "purge did not reach the locked Assessment"
                observer.commit()
                sleep(.02)
            incidents.transition(writer, scope, "calculation", "concurrent-purge-incident", "failed",
                                 code="TOTAL_INPUT_CHANGED", at=T)
        response = call.result(timeout=10)

    if entry == "preview" and not existing:
        after = payload(response)
        assert after["tables"]["public.preparation_observations"] == 1
        assert after["fingerprint"] != command_before["preview_fingerprint"]
    else:
        assert payload(response, 409)["detail"] == "PURGE_PREVIEW_STALE"
    assert read_intents(str(ledger)) == []
    assert read_receipt(client, target, command_before).status_code == 404
    with connect() as connection:
        assert connection.execute("SELECT 1 FROM assessments WHERE assessment_id=%s", (identity,)).fetchone()
        assert connection.execute("SELECT 1 FROM organizations WHERE id=%s", (control,)).fetchone()

    final_preview, final_command = preview_command(client, target)
    assert final_preview["tables"]["public.preparation_observations"] == 1
    assert final_preview["fingerprint"] != command_before["preview_fingerprint"]
    payload(client.post(url + "/purge", json=final_command))
    payload(read_receipt(client, target, final_command))
    with connect() as connection:
        incidents.transition(connection, scope, "calculation", "late-purge-incident", "failed", at=T)
        assert not connection.execute("SELECT 1 FROM preparation_observations WHERE scope_json->>'assessment_id'=%s",
                                      (str(identity),)).fetchone()
        assert not connection.execute("SELECT 1 FROM organizations WHERE id=%s", (target,)).fetchone()
        assert connection.execute("SELECT 1 FROM organizations WHERE id=%s", (control,)).fetchone()


@pytest.mark.parametrize("entry", ["preview", "post"])
@pytest.mark.parametrize("projection_first", [True, False], ids=["alarm-first", "source-first"])
def test_purge_and_incident_redelivery_lock_source_before_projection(
    assigned, session_factory, monkeypatch, entry, projection_first,
):
    connect, identity, _, actor = assigned
    signed_in, ledger = session_factory
    http = signed_in(actor)
    with connect() as connection:
        scope = storage.assessment(connection, identity)
        target = scope["organization_id"]
        control = create_organization(connection, "redelivery-control")
        control_user = connection.execute(
            "INSERT INTO users(email) VALUES('redelivery-control@example.test') RETURNING id",
        ).fetchone()["id"]
        control_assignment = connection.execute("""INSERT INTO organization_assessment_assignments
            (organization_id,recipient_user_id,assignment_ref,operation_id,request_fingerprint)
            VALUES(%s,%s,'redelivery-control','redelivery-control','redelivery-control') RETURNING id""",
            (control, control_user)).fetchone()["id"]
        incidents.transition(connection, scope, "calculation", "redelivery", "failed", at=T)
        incidents.transition(connection, {"organization_id": control, "assignment_id": control_assignment},
                             "assignment", "control", "failed", at=T)
        incidents.deliver(connection)

    def control_observations(connection):
        return connection.execute("""SELECT to_jsonb(o) AS row
            FROM preparation_observations o WHERE scope_json->>'assignment_id'=%s ORDER BY id""",
            (str(control_assignment),)).fetchall()

    with connect() as connection:
        control_before = control_observations(connection)
        assert len(control_before) == 2
        incidents.transition(connection, scope, "calculation", "redelivery", "failed",
                             code="TOTAL_INPUT_CHANGED", at=T)
        # Force either heap order after reopening the incident, even if a tuple
        # slot was reused. The projection and original already share a key.
        direction = sql.SQL("ASC" if projection_first else "DESC")
        connection.execute(sql.SQL("CREATE INDEX redelivery_heap_order ON preparation_observations (source {}, id)")
                           .format(direction))
        connection.execute("CLUSTER preparation_observations USING redelivery_heap_order")
        connection.execute("DROP INDEX redelivery_heap_order")
        rows = connection.execute("""SELECT source, status, operation_id FROM preparation_observations
            WHERE scope_json->>'assessment_id'=%s ORDER BY ctid""", (str(identity),)).fetchall()
        assert [row["source"] for row in rows] == (
            ["alarm", "assessment_incident"] if projection_first else ["assessment_incident", "alarm"])
        assert len({row["operation_id"] for row in rows}) == 1
        assert {row["source"]: row["status"] for row in rows} == {"assessment_incident": "pending", "alarm": "alarm"}

    original, old_command = preview_command(http, target)
    assert original["tables"]["public.preparation_observations"] == 2
    url = organization_url(target)
    source_claimed, continue_delivery = Event(), Event()
    delivery_pids, delivery_sqlstates = [], []

    def background_delivery():
        with connect() as writer:
            writer.execute("SET LOCAL deadlock_timeout='100ms'")
            writer.execute("SET LOCAL lock_timeout='8s'")
            delivery_pids.append(writer.info.backend_pid)
            execute = writer.execute

            def paused_execute(query, params=None):
                try:
                    cursor = execute(query, params)
                except Error as exc:
                    # deliver() records a failed attempt instead of propagating its SQLSTATE.
                    delivery_sqlstates.append(exc.sqlstate)
                    raise
                if "FOR UPDATE SKIP LOCKED" in query:
                    source_claimed.set()
                    assert continue_delivery.wait(8), "delivery was not released"
                return cursor

            with monkeypatch.context() as pause:
                pause.setattr(writer, "execute", paused_execute)
                incidents.deliver(writer)

    with ThreadPoolExecutor(max_workers=2) as pool:
        delivery = pool.submit(background_delivery)
        try:
            assert source_claimed.wait(6), "delivery did not claim the incident"
            call = (pool.submit(http.get, url + "/purge-preview") if entry == "preview"
                    else pool.submit(http.post, url + "/purge", json=old_command))
            deadline = monotonic() + 6
            with connect() as observer:
                while not observer.execute("""SELECT 1 FROM pg_stat_activity
                    WHERE position('"preparation_observations"' in query)>0
                      AND %s=ANY(pg_blocking_pids(pid))""", (delivery_pids[0],)).fetchone():
                    assert monotonic() < deadline and not call.done(), "purge did not wait for the claimed incident"
                    observer.commit()
                    sleep(.02)
        finally:
            continue_delivery.set()
        delivery.result(timeout=10)
        response = call.result(timeout=10)

    assert delivery_sqlstates == []
    assert payload(response, 409)["detail"] == "PURGE_PREVIEW_STALE"
    assert read_intents(str(ledger)) == []
    assert read_receipt(http, target, old_command).status_code == 404
    with connect() as connection:
        rows = connection.execute("""SELECT source,status,error_category,
            scope_json->'finding'->'evidence'->>'error_code' AS error_code
            FROM preparation_observations WHERE scope_json->>'assessment_id'=%s ORDER BY source""",
            (str(identity),)).fetchall()
        assert rows == [
            {"source": "alarm", "status": "alarm", "error_category": None, "error_code": "TOTAL_INPUT_CHANGED"},
            {"source": "assessment_incident", "status": "delivered", "error_category": None,
             "error_code": "TOTAL_INPUT_CHANGED"},
        ]
        assert connection.execute("SELECT 1 FROM organizations WHERE id=%s", (target,)).fetchone()
        assert connection.execute("SELECT 1 FROM assessments WHERE assessment_id=%s", (identity,)).fetchone()
        assert not connection.execute("SELECT 1 FROM organization_deletion_tombstones").fetchone()
        assert control_observations(connection) == control_before

    updated, new_command = preview_command(http, target)
    assert updated["tables"] == original["tables"]
    assert updated["fingerprint"] != original["fingerprint"]
    assert payload(http.post(url + "/purge", json=old_command), 409)["detail"] == "PURGE_PREVIEW_STALE"
    payload(http.post(url + "/purge", json=new_command))
    payload(read_receipt(http, target, new_command))
    assert [intent["operation_id"] for intent in read_intents(str(ledger))] == [new_command["operation_id"]]
    with connect() as connection:
        assert not connection.execute("SELECT 1 FROM organizations WHERE id=%s", (target,)).fetchone()
        assert not connection.execute("SELECT 1 FROM preparation_observations WHERE scope_json->>'assessment_id'=%s",
                                      (str(identity),)).fetchone()
        assert connection.execute("SELECT 1 FROM organizations WHERE id=%s", (control,)).fetchone()
        assert control_observations(connection) == control_before


def test_legacy_form_rollback_bootstrap_and_ledger_replay(release_db, session_factory, monkeypatch):
    signed_in, ledger = session_factory
    with release_db() as c:
        actor = routes._ensure_admin_user(c).id
        legacy = create_organization(c, "tg-prj-legacy", "Учебный проект PRJ-A0123456789")
        regular = create_organization(c, "regular-create")
    http = signed_in(actor)
    _, request = preview_command(http, legacy)
    with monkeypatch.context() as fault:
        def fail_verification(*_args):
            raise RuntimeError("controlled failure after the delete statements")

        fault.setattr(purge_test_organization, "_restore_purge_triggers", fail_verification)
        assert http.post(organization_url(legacy) + "/purge", json=request).json()["detail"] == "PURGE_EXECUTION_FAILED"
    assert read_receipt(http, legacy, request).status_code == 404
    assert read_intents(str(ledger)) == []
    with release_db() as c:
        assert c.execute("SELECT 1 FROM organizations WHERE id=%s", (legacy,)).fetchone()
        assert not c.execute("SELECT 1 FROM organization_deletion_tombstones").fetchone()
    payload(http.post(organization_url(legacy) + "/purge", json=request))
    assert payload(read_receipt(http, legacy, request))["ok"]

    _, regular_request = preview_command(http, regular)
    with release_db() as c:
        purge_test_organization.build_purge_plan(c, regular)
        regular_request["preview_fingerprint"] = purge_test_organization.purge_plan_fingerprint(c)
    assert http.post(organization_url(regular) + "/purge", json=regular_request).json()["detail"] == "PURGE_PREVIEW_STALE"
    payload(http.post(organization_url(regular) + "/purge", json={
        **regular_request, "confirmation_code": "regular-create",
    }))
    with release_db() as c:
        monkeypatch.setattr(settings, "org_names_raw", "tg-prj-legacy:Старый проект")
        org_access.ensure_configured_organizations(c)
        assert not c.execute("SELECT 1 FROM organizations WHERE code='tg-prj-legacy'").fetchone()
        # Model the restored pre-deletion data and receipts, leaving the ledger
        # outside the restored state.
        c.execute("INSERT INTO organizations(id,code,name) VALUES(%s,'tg-prj-legacy','Контроль восстановления')",
                  (legacy,))
        c.execute("DELETE FROM data_deletion_receipts WHERE operation_id=%s", (request["operation_id"],))
        with pytest.raises(RuntimeError, match="DELETION_LEDGER_REPLAY_REQUIRED"):
            assert_reconciled(c, str(ledger))
    monkeypatch.setattr(replay_deletion_ledger, "parse_args",
                        lambda: type("ReplayArgs", (), {"apply": True})())
    assert replay_deletion_ledger.main() == 0
    assert payload(read_receipt(http, legacy, request))["ok"]
    with release_db() as c:
        assert not c.execute("SELECT 1 FROM organizations WHERE id=%s", (legacy,)).fetchone()
        assert_reconciled(c, str(ledger))
