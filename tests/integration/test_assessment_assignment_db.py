"""The ordinary publication, assignment and M4 confirmation persist an Assessment."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, database, routes, specialist_publication
from Api.assessment import routes as assessment_routes
from Api import web_session_service as sessions
from Api.config import settings
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from tests.assessment_assignment_fixtures import confirm_profile, create_assignment
from tests.assessment_assignment_fixtures import release_db, seed_baseline

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def _verify_profile_problem(release_db, monkeypatch, owner_client, admin, superadmin, organization, identity, prepare_path):
    from Api.assessment import assignment, problems

    def broken_route(*args, **kwargs):
        raise ValueError('ASSESSMENT_ROUTE_INVALID')

    with monkeypatch.context() as environment:
        environment.setattr(assignment,'_route',broken_route)
        failure=owner_client.post(prepare_path)
        assert failure.status_code==409, failure.text
    with release_db() as connection:
        problems.reconcile(connection)
    owner_path=f'/users/assessment/{identity}/problems'
    admin_path=f'/users/admin/organizations/{organization}/assessment-problems'
    owner_problem,=owner_client.get(owner_path).json()['items']
    assert owner_problem['stage']=='profile' and owner_problem['allowed_actions']==['retry_preparation']
    assert 'error_code' not in owner_problem
    assert admin.get(owner_path).status_code==404
    assert owner_client.get(admin_path).status_code==403
    assert admin.get(f'/users/admin/organizations/{organization+1}/assessment-problems').status_code==403
    admin_problem,=admin.get(admin_path).json()['items']
    assert admin_problem['reference']==owner_problem['reference']
    assert admin_problem['allowed_actions']==['escalate_to_platform_support']
    detail=superadmin.get('/users/admin/support/preparation/'+owner_problem['reference']).json()
    assert detail['assessment_id']==identity and detail['active']
    assert detail['finding']['evidence']['operation']=='prepare'

    prepared=owner_client.post(prepare_path)
    assert prepared.status_code==200,prepared.text
    with release_db() as connection:
        problems.reconcile(connection)
    assert owner_client.get(owner_path).json()['items']==[]
    detail=superadmin.get('/users/admin/support/preparation/'+owner_problem['reference']).json()
    assert detail['outcome']=='resolved' and not detail['active']


@pytest.mark.parametrize("addressable_m6", [False, True])
def test_specialist_published_assignment_freezes_plan_after_m4(release_db, monkeypatch, addressable_m6):
    monkeypatch.setattr(settings, "assessment_m6_addressable_enabled", addressable_m6)
    monkeypatch.setattr(settings, "assessment_as_review_catalog_enabled", addressable_m6)
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    with release_db() as connection:
        publisher, participant, organization, _, _ = seed_baseline(connection)
        baseline = connection.execute("SELECT id FROM assessment_configurations WHERE code='specialist_pilot_v1'").fetchone()
        role = connection.execute("""SELECT vp.role_profile_version_id
            FROM assessment_personalized_profiles vp WHERE user_id=%s""", (participant,)).fetchone()
        connection.execute("UPDATE users SET full_name='Синтетический участник' WHERE id=%s", (participant,))
        administrator = connection.execute("INSERT INTO users(email) VALUES('v23-admin@example.test') RETURNING id").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, administrator))
        bank = load_catalog(ROOT / CATALOG_PATH)
        route = [{"id": case_id, "version": version} for case_id, version in bank["cases"]]
        arguments = dict(publisher=publisher, baseline_configuration_id=baseline["id"],
                         role_id=role["role_profile_version_id"], route=route, reason="Задание №03, синтетическая проверка")
    with release_db() as connection:
        specialist_publication.publish(connection, **arguments)
        connection.rollback()
    with release_db() as connection:
        assert connection.execute(
            "SELECT 1 FROM assessment_program_definitions WHERE code='specialist_pilot' AND version='2.3'"
        ).fetchone() is None
        published = specialist_publication.publish(connection, **arguments)
    with release_db() as connection:
        assert specialist_publication.publish(connection, **arguments) == published
        assert connection.execute("""SELECT count(*) AS pairs,count(DISTINCT target.indicator_id) AS indicators
            FROM m5_case_targets target JOIN m5_case_versions version ON version.id=target.case_version_id
            WHERE version.package_id=%s""", (published["package_db_id"],)).fetchone() == {"pairs": 55, "indicators": 39}

    for module in (routes, sessions, auth_service, database):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    with TestClient(app) as admin, TestClient(app) as client, TestClient(app) as superadmin:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(administrator))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        superadmin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(publisher))
        selector = superadmin.get("/users/admin/assessment-programs")
        assert selector.status_code == 200, selector.text
        found = next(entry for entry in selector.json()["items"] if entry["id"] == published["program_id"])
        assert found["definition_checksum"] == published["program_checksum"]
        connected = superadmin.put(f"/users/admin/organizations/{organization}/assessment-program", json={
            "program_definition_id": published["program_id"], "operation_id": "v23-connect",
        })
        assert connected.status_code == 200, connected.text
        assignment_id = create_assignment(admin, organization, participant)
        path = f"/users/assessment/assignments/{assignment_id}/assessment"
        pending = client.get(path).json()
        assert pending["status"] == "awaiting_profile"
        before_confirmation = client.post(path.removesuffix('/assessment') + '/prepare')
        assert before_confirmation.status_code == 409, before_confirmation.text
        assert "route" not in pending
        assert admin.get(path).status_code == 404
        acquaintance = confirm_profile(client, participant, {
            "answer_1": "Проверяю заявки и рекомендую способ обработки.",
            "answer_2": "Сопоставляю данные и условия работы.",
            "answer_3": "Сроки и обещания подтверждает руководитель.",
        }, resolve=not addressable_m6)
        if addressable_m6:
            _verify_profile_problem(release_db, monkeypatch, client, admin, superadmin, organization,
                                    pending['assessment_id'], acquaintance + '/resolve-profile')
        prepared = client.post(path.removesuffix('/assessment') + '/prepare')
        assert prepared.status_code == 200, prepared.text
        planned = prepared.json()
        with release_db() as connection:
            saved_plan = connection.execute(
                "SELECT plan_json FROM assessments WHERE assignment_id=%s", (assignment_id,)
            ).fetchone()["plan_json"]
        if addressable_m6:
            from Api.assessment.m6_input import FACTUAL_VERSION, prompt_package
            assert saved_plan["m6_mechanism"] == prompt_package(FACTUAL_VERSION)["ref"]
            from Api.assessment.passport import CATALOG_VERSION, prompts
            assert saved_plan["as_prompt_package"] == prompts(CATALOG_VERSION)["ref"]
        else:
            assert "m6_mechanism" not in saved_plan and "as_prompt_package" not in saved_plan
        monkeypatch.setattr(settings, "assessment_m6_addressable_enabled", not addressable_m6)
        monkeypatch.setattr(settings, "assessment_as_review_catalog_enabled", not addressable_m6)
        assert client.post(path.removesuffix('/assessment') + '/prepare').json() == planned
        assert admin.post(path.removesuffix('/assessment') + '/prepare').status_code == 404
        assert client.get(path).json() == planned
        with release_db() as connection:
            connection.execute("UPDATE assessments SET elapsed_seconds=17 WHERE assignment_id=%s", (assignment_id,))
        resumed = client.post(path.removesuffix('/assessment') + '/prepare')
        assert resumed.status_code == 200, resumed.text
        assert resumed.json() == {**planned, "elapsed_seconds": 17}
        assert planned["assessment_id"] == pending["assessment_id"]
        assert planned["status"] == "planned"
        assert planned["route"] == route
        assert planned["timing"] == {"time_budget_seconds": 7200, "calendar_window_seconds": 259200}
        assert planned["catalog"]["checksum"] == published["catalog_checksum"]
        assert planned["catalog"]["m2_checksum"] == published["m2_checksum"]
        assert client.get(path).json() == resumed.json()
        legacy = client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": "v23-cycle", "selected_skills": ["K1", "K2", "K3", "K4"],
        })
        assert legacy.status_code == 404, legacy.text
        if addressable_m6:
            from hashlib import sha256
            from Api.assessment import research, runtime, storage, worker
            from scripts.assign_specialist_research_test import provision
            from tests.integration.test_assessment_runtime_db import command, drain, T

            worker.dispatcher.stop()
            monkeypatch.setattr(research, 'test_contour', lambda: True)
            monkeypatch.setattr(storage, 'now', lambda c: T)
            identity = pending['assessment_id']
            with release_db() as connection:
                runtime.prepare(connection,identity,participant,at=T)
            drain(release_db)
            with release_db() as connection:
                state=command(connection,identity,participant,'historic-start',{'kind':'start'},at=T)
            for i in range(3):
                drain(release_db)
                with release_db() as connection:
                    state=command(connection,identity,participant,f'historic-answer-{i}',
                        {'kind':'submit','expected_revision':state['current_situation']['revision'],
                         'text':'Синтетический ответ прежней попытки'},at=T)
                    if i<2:
                        state=command(connection,identity,participant,f'historic-next-{i}',{'kind':'next'},at=T)
            with release_db() as connection:
                previous=storage.assessment(connection,identity)
                digest=sha256(b'participant@example.test').hexdigest()
                first=provision(connection,digest,apply=True)
                second=provision(connection,digest,apply=True)
                assert first==second and first['state']=='planned' and first['started_at'] is None
                assert first['assignment_id']!=assignment_id and first['previous_submitted']==3
                assert research.owner_entry(connection,participant)['assignment_id']==first['assignment_id']
                assert research.owner_entry(connection,administrator) is None
                assert storage.assessment(connection,identity)==previous
            worker.dispatcher.stop()
    with release_db() as connection:
        assert connection.execute("SELECT 1 FROM m5_cycles WHERE assignment_id=%s", (assignment_id,)).fetchone() is None


@pytest.mark.parametrize("registry_recovery", [False, True])
def test_student_existing_publication_uses_same_assignment_and_plan(release_db, monkeypatch, registry_recovery):
    from Api import questionnaire_sources
    from scripts.student_pilot_test_bundle import load_test_release, publish_test_release

    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    bundle = load_test_release()
    with release_db() as connection:
        publisher, participant, organization, _, _ = seed_baseline(connection)
        connection.execute("UPDATE users SET full_name='Синтетический студент' WHERE id=%s", (participant,))
        administrator = connection.execute("INSERT INTO users(email) VALUES('stud-admin@example.test') RETURNING id").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, administrator))
        published = publish_test_release(connection, bundle, publisher=publisher, principal="p4k-03-owned-test")
    with release_db() as connection:
        replay = publish_test_release(connection, bundle, publisher=publisher, principal="p4k-03-owned-test")
        assert replay["result"] == "existing"
        assert replay["program_id"] == published["program_id"]

    for module in (routes, sessions, auth_service, database):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    with TestClient(app) as admin, TestClient(app) as client, TestClient(app) as superadmin:
        admin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(administrator))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        superadmin.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(publisher))
        base = f"/users/admin/organizations/{organization}"
        connected = superadmin.put(base + "/assessment-program", json={
            "program_definition_id": published["program_id"], "operation_id": "student-connect",
        })
        assert connected.status_code == 200, connected.text
        form = ROOT / "assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv"
        answers = questionnaire_sources.parse_csv(form.read_text(encoding="utf-8"))["answers"]
        answers["C01"].update(name="Учебная организация", organization_type="Университет",
                              activity_description="Учебные программы и совместные проекты")
        answers.pop("C02b", None)
        draft = admin.post(base + "/questionnaire/preview", json={
            "channel": "product_form", "assignment_ref": "student-pilot", "idempotency_key": "student-draft",
            "answers": answers,
        })
        assert draft.status_code == 201, draft.text
        confirmation = admin.post(base + f"/questionnaire/{draft.json()['id']}/confirm", json={})
        assert confirmation.status_code == 200, confirmation.text
        assignment = admin.post(base + "/assessment-assignments", json={
            "user_ids": [participant], "assignment_ref": "student-pilot", "operation_id": "student-assign",
        })
        assert assignment.status_code == 200, assignment.text
        assignment_id = assignment.json()["items"][0]["assignment_id"]
        path = f"/users/assessment/assignments/{assignment_id}/assessment"
        pending = client.get(path).json()
        assert pending["status"] == "awaiting_profile"
        before_confirmation = client.post(path.removesuffix('/assessment') + '/prepare')
        assert before_confirmation.status_code == 409, before_confirmation.text
        acquaintance = confirm_profile(client, participant, {
            "answer_5": "Стажировка в библиотеке, сверял списки."
        }, resolve=not registry_recovery)
        if registry_recovery:
            _verify_profile_problem(release_db, monkeypatch, client, admin, superadmin, organization,
                                    pending['assessment_id'], acquaintance + '/resolve-profile')
        prepared = client.post(path.removesuffix('/assessment') + '/prepare')
        assert prepared.status_code == 200, prepared.text
        planned = prepared.json()
        assert client.post(path.removesuffix('/assessment') + '/prepare').json() == planned
        assert admin.post(path.removesuffix('/assessment') + '/prepare').status_code == 404
        assert client.get(path).json() == planned
        with release_db() as connection:
            connection.execute("UPDATE assessments SET elapsed_seconds=17 WHERE assignment_id=%s", (assignment_id,))
        resumed = client.post(path.removesuffix('/assessment') + '/prepare')
        assert resumed.status_code == 200, resumed.text
        assert resumed.json() == {**planned, "elapsed_seconds": 17}
        assert planned["assessment_id"] == pending["assessment_id"]
        assert planned["status"] == "planned"
        assert planned["program"]["code"] == "student_pilot"
        assert planned["program"]["version"] == "1.0"
        assert planned["timing"] == {"time_budget_seconds": 3600, "calendar_window_seconds": 259200}
        assert [item["id"] for item in planned["route"]] == bundle.manifest["case_order"]
    with release_db() as connection:
        row = connection.execute("SELECT plan_json FROM assessments WHERE assignment_id=%s", (assignment_id,)).fetchone()
        assert row["plan_json"]["role"]["code"] == "student"
        assert all(item["targets"] for item in row["plan_json"]["route"])
        assert connection.execute("SELECT 1 FROM m5_cycles WHERE assignment_id=%s", (assignment_id,)).fetchone() is None

    # №04 использует тот же результат обычного назначения STUD, без Cycle/Session.
    from Api.assessment import runtime
    from tests.integration.test_assessment_runtime_db import drain
    from datetime import datetime,timezone
    now=datetime.now(timezone.utc)
    with release_db() as connection:
        ready=runtime.prepare(connection,planned['assessment_id'],participant,at=now)
        assert ready['state']=='preparing'
    assert drain(release_db,at=now)==2
    with release_db() as connection:
        opened=runtime.command(connection,planned['assessment_id'],participant,'student-start',{'kind':'start','expected_position':0},at=now)
        assert opened['state']=='active' and opened['remaining_seconds']==3583
        assert opened['current_situation']['materials']
        assert connection.execute('SELECT 1 FROM m5_cycles WHERE assignment_id=%s',(assignment_id,)).fetchone() is None

    # №07: complete the actual five-case STUD route on that same ordinary assignment.
    # Controlled replies validate execution/data contracts, never methodological quality.
    from Api.assessment import storage as db,m6,total,worker,report,results
    from tests.assessment_incident_fixtures import verify_incident_position
    from tests.integration.test_assessment_runtime_db import command
    from tests.integration.test_assessment_m6_db import fanout,pairs
    from datetime import timedelta
    identity=planned['assessment_id']
    frozen_ids=[]
    for position in range(5):
        drain(release_db,at=now)
        with release_db() as connection:
            state=runtime.read(connection,identity,participant,at=now)
            frozen_ids.append(state['current_situation']['situation_id'])
            assert state['position']==position and state['state']=='active'
            assert state['current_situation']['case_id']==bundle.manifest['case_order'][position]
            if position in (0, 4):
                verify_incident_position(connection, identity, position + 1, 5, now)
            command(connection,identity,participant,f'stud-submit-{position}',{'kind':'submit',
                'expected_revision':state['current_situation']['revision'],
                'text':'Синтетический контроль полного маршрута STUD.'},at=now)
            if position<4:command(connection,identity,participant,f'stud-next-{position}',{'kind':'next'},at=now)
    fanout(release_db)
    if registry_recovery:
        from tests.assessment_incident_fixtures import verify_terminal_m6,verify_result_chain
        verify_terminal_m6(release_db,identity,pairs)
        with release_db() as connection:
            assert m6.collection(connection,identity)['accepted_pairs']==39
        verify_result_chain(release_db,identity,monkeypatch)
        return
    assert pairs(release_db)==sum(len(x['targets']) for x in row['plan_json']['route'])
    with release_db() as connection:
        packet=m6.collection(connection,identity)
        assert packet['ready_for_total'] and len(packet['closed_as'])==5
        assert [x['as_id'] for x in packet['closed_as']]==frozen_ids
        saved=total.register(connection,identity)
        assert saved['results']['partial_result']['plan_completed']
        assert total.register(connection,identity)['revision_id']==saved['revision_id']
        queued=connection.execute("SELECT id FROM assessment_work WHERE kind='report'").fetchone()
        job=worker.claim(connection,queued['id'],at=now+timedelta(seconds=1))
    from tests.assessment_report_fixture import ControlledReportGateway
    report.process(release_db,job,gateway=ControlledReportGateway())
    with release_db() as connection:
        saved_report=results.latest_report(connection,identity)
        assert saved_report['c67']['descriptive']['status']=='ready'
        assert saved_report['results_revision_id']==saved['revision_id']
        assert connection.execute('SELECT count(*) AS n FROM m5_cycles').fetchone()['n']==0
        assert connection.execute('SELECT count(*) AS n FROM m6_cycle_calculations').fetchone()['n']==0
        from Api.m8_results import render_pdf
        assert render_pdf(saved_report).startswith(b'%PDF')
