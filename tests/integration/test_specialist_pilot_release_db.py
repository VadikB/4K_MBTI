import json
import shutil
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from Api import assessment_contexts, assessment_programs, cycle_execution_manifest, database, m5_cycle_runtime, pilot_plan_binding
from Api.assessment_methodology_publication import publish_m2_qa_configuration
from Api.assessment_role_profiles import publish_base_roles
from Api.m5_catalog_integrity import case_admission, publish_catalog, resolve_configuration_catalog, resolve_profile_base_role
from Api.m5_cycle_runtime import create_cycle, create_session, read_cycle, start_session
from Api.m5_storage import import_package
from Api.m7_planning_package import methodology_targets
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from Api.schema_bootstrap import bootstrap_base
from scripts.plan_specialist_program_release import PACKAGE_DIR, build_admitted_materials
from scripts.release_specialist_pilot import RELEASE_DIR, ROOT, load_release, release, release_configuration
from tests.unit.test_m5_participant_grounding import FUNCTION_SUBSTITUTION, GroundingGateway
from tests.unit.test_m5_review_clarification import CLARITY, ClarifyingGateway
from tests.unit.test_m5_situation_review_policy import ReviewGateway


@pytest.fixture
def release_db(test_database_url, monkeypatch):
    name = "specialist_release_pytest_" + uuid4().hex
    admin = psycopg.connect(test_database_url, autocommit=True)
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = make_conninfo(test_database_url, dbname=name)

    @contextmanager
    def connect():
        with psycopg.connect(dsn, row_factory=dict_row) as connection:
            yield connection

    try:
        monkeypatch.setattr(database, "get_connection", connect)
        with connect() as connection:
            bootstrap_base(connection)
        database.ensure_core_schema()
        yield connect
    finally:
        admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        admin.close()


def seed_baseline(connection):
    publisher = connection.execute("INSERT INTO users(email) VALUES(%s) RETURNING id",
                                   (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    participant = connection.execute("INSERT INTO users(email) VALUES('participant@example.test') RETURNING id").fetchone()["id"]
    reason = "Isolated publication regression fixture"
    m2 = publish_m2_qa_configuration(connection, published_by_user_id=publisher, decision_basis=reason)
    role_package = ROOT / "assessment_definitions/role_profiles/competencies_4k/1.1"
    publish_base_roles(connection, package=json.loads((role_package / "base_roles.json").read_bytes()),
                       manifest=json.loads((role_package / "manifest.json").read_bytes()),
                       published_by_user_id=publisher, decision_basis=reason)
    role_id = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles p ON p.id=v.role_profile_id WHERE p.code='specialist_expert'""").fetchone()["id"]
    package, _, _ = build_admitted_materials(reason)
    bank = import_package(connection, package=package, manifest=json.loads((PACKAGE_DIR / "manifest.json").read_bytes()))
    catalog = publish_catalog(connection, catalog_id="specialist-pilot", catalog_version="1.0",
                              package_db_id=bank["package_db_id"], case_version_ids=[], usage_scope="assessment",
                              published_by=publisher, decision_basis=reason, idempotency_key="fixture-catalog")
    config = release_configuration(connection, code="specialist_pilot_v1", baseline={**m2, "name": "Baseline"},
                                   catalog_id=catalog["catalog_db_id"], publisher=publisher, reason=reason)
    manifest, _ = load_release(RELEASE_DIR)
    program = assessment_programs.publish_definition(
        connection, program={**manifest["program"], "version": "1.2",
                             "assessment_configuration_id": config["id"], "catalog_version_id": catalog["catalog_db_id"],
                             "source_refs_json": {key: config[key] for key in (
                                 "methodology_version_id", "scenario_version_id", "prompt_bundle_checksum")}},
        role_ids=[role_id], publisher_user_id=publisher,
    )
    org = connection.execute("INSERT INTO organizations(code,name) VALUES('fixture','Fixture') RETURNING id").fetchone()["id"]
    connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
        VALUES(%s,%s,'member','admin_add')""", (org, participant))
    context = assessment_contexts.create_organization_context_draft(connection, organization_id=org, definition={
        "name": "Fixture", "organization_type": "компания", "industry": "образование",
        "activity_description": "Техническая проверка", "case_reality_level": "обобщённый",
        "organization_name_usage_rules": "Не указывать название",
    })
    assessment_contexts.publish_organization_context(connection, version_id=context, confirmed_by_user_id=publisher)
    user_context = assessment_contexts.create_user_context_draft(
        connection, user_id=participant, identity={"full_name": "Fixture"},
        professional={"regular_tasks": ["Проверять технические примеры"]},
    )
    assessment_contexts.confirm_user_context(connection, version_id=user_context, user_id=participant)
    profile = assessment_contexts.create_personalized_profile(
        connection, user_id=participant, assessment_configuration_id=config["id"],
        organization_context_version_id=context, user_context_version_id=user_context, role_profile_version_id=role_id,
    )
    catalog_ref = resolve_configuration_catalog(connection, configuration_id=config["id"], usage_scope="assessment")
    cycle = create_cycle(connection, personalized_profile_id=profile["id"], created_by=participant,
                         selected_role_ref=resolve_profile_base_role(connection, role_profile_version_id=role_id),
                         target_set=methodology_targets(["K1", "K2", "K3", "K4"]), catalog_ref=catalog_ref,
                         time_budget_seconds=7200, calendar_window_seconds=259200, parameter_sources={})
    cycle_id = str(cycle["cycle_id"])
    session = create_session(connection, cycle_id=cycle_id, created_by=participant)
    start_session(connection, session_id=str(session["session_id"]))
    return publisher, participant, org, program, cycle_id


def assert_running_cycle_unchanged(before: dict, after: dict) -> None:
    # read_cycle derives these counters from the live collection clock.
    assert after["consumed_seconds"] >= before["consumed_seconds"]
    assert after["remaining_seconds"] <= before["remaining_seconds"]
    clock_fields = {"consumed_seconds", "remaining_seconds"}
    assert {key: value for key, value in after.items() if key not in clock_fields} == {
        key: value for key, value in before.items() if key not in clock_fields
    }


@pytest.mark.integration
def test_authorized_release_without_human_forms_is_idempotent_and_preserves_started_cycle(release_db, tmp_path):
    with release_db() as connection:
        publisher, participant, org, baseline, cycle_id = seed_baseline(connection)
        previous_cycle = read_cycle(connection, cycle_id)

    bad = tmp_path / "altered"
    shutil.copytree(RELEASE_DIR, bad)
    proposal_file = bad / "m7-proposal.json"
    proposal_file.write_bytes(proposal_file.read_bytes() + b" ")
    with release_db() as connection:
        with pytest.raises(ValueError, match="PILOT_PLAN_RELEASE_SOURCE_CHECKSUM_MISMATCH"):
            release(connection, directory=bad, publisher=publisher, principal="fixture-deployer")
        with pytest.raises(PermissionError, match="configuration.publish"):
            release(connection, directory=RELEASE_DIR, publisher=participant, principal="fixture-deployer")
        assert [row["version"] for row in assessment_programs.list_published(connection)] == ["1.2"]
        first = release(connection, directory=RELEASE_DIR, publisher=publisher, principal="fixture-deployer")
        assert first["result"] == "published"
        assert first["catalog_version"] == "1.4.4"
        assert connection.execute("SELECT count(*) AS n FROM m5_qa_evidence").fetchone()["n"] == 0
        assert_running_cycle_unchanged(previous_cycle, read_cycle(connection, cycle_id))
        assert connection.execute("SELECT count(*) AS n FROM organization_assessment_program_connections").fetchone()["n"] == 0
        program = connection.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                     (first["program_id"],)).fetchone()
        plan = pilot_plan_binding.validate_published_program(connection, program)
        assert plan.get("owner_decision") is None
        assert plan["publisher_release"]["publisher_user_id"] == publisher
        members = connection.execute("SELECT case_version_id FROM m5_catalog_case_versions WHERE catalog_db_id=%s",
                                     (first["catalog_db_id"],)).fetchall()
        assert len(members) == 9
        for member in members:
            assert case_admission(connection, **member, usage_scope="assessment",
                                  catalog_db_id=first["catalog_db_id"])["admitted"]
        assessment_programs.connect(connection, organization_id=org, program_definition_id=first["program_id"],
                                    actor_user_id=publisher, operation_id="isolated-connect")
        assert_running_cycle_unchanged(previous_cycle, read_cycle(connection, cycle_id))
    with release_db() as connection:
        repeat = release(connection, directory=RELEASE_DIR, publisher=publisher, principal="fixture-deployer")
        assert repeat == {**first, "result": "existing"}
        rows = assessment_programs.list_published(connection)
        assert [(row["id"], row["version"]) for row in rows] == [(baseline["id"], "1.2"), (first["program_id"], "2.0")]
        assert_running_cycle_unchanged(previous_cycle, read_cycle(connection, cycle_id))


def _pin_evidence_mechanism(monkeypatch, version):
    dependencies = {**cycle_execution_manifest.DEFAULT_DEPENDENCIES,
                    "m6_evidence": f"assessment_definitions/prompts/m6_evidence/v{version}"}

    def build_frozen_manifest(**kwargs):
        return cycle_execution_manifest.build_manifest(**kwargs, dependencies=dependencies)

    monkeypatch.setattr(m5_cycle_runtime, "build_manifest", build_frozen_manifest)


@pytest.fixture
def pin_evidence_mechanism(monkeypatch):
    return lambda version: _pin_evidence_mechanism(monkeypatch, version)


@pytest.fixture
def pin_original_evidence_mechanism(monkeypatch):
    """The operator recovery targets a Cycle created on TEST 2.1.85."""
    _pin_evidence_mechanism(monkeypatch, "1.0.1")


@pytest.fixture
def opened_specialist_pilot(release_db, monkeypatch, request, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from Api import auth_service, product_cycle_preparation_queue as preparation, routes
    from Api import web_session_service as sessions
    from Api.llm import deepseek_gateway
    from Api.preparation_observation import read as observation_read
    from tests.integration.test_m5_battery_v04_db import V04Gateway

    controls = getattr(request, "param", None)
    review_options = controls if isinstance(controls, dict) else {}
    if review_options:
        controls = review_options["gateway"]
    program_version = "2.1" if controls == "2.1" else "2.0"
    with release_db() as connection:
        publisher, _, org, _, _ = seed_baseline(connection)
        # Use a fresh participant so that no pre-existing Cycle can satisfy the test.
        participant = connection.execute(
            "INSERT INTO users(email, full_name) VALUES('v7-start@example.test', 'Синтетический участник') RETURNING id"
        ).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (org, participant))
        administrator_id = connection.execute(
            "INSERT INTO users(email) VALUES('v7-org-admin@example.test') RETURNING id"
        ).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships
            (organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (org, administrator_id))
        published = release(connection, directory=RELEASE_DIR, publisher=publisher, principal="fixture-deployer")

    if program_version == "2.1":
        from scripts.release_specialist_pilot import publish_v06_program

        publish_v06_fixture(publisher, tmp_path)
        with release_db() as connection:
            published = publish_v06_program(connection, publisher=publisher, principal="fixture-deployer")

    with release_db() as connection:
        assessment_programs.connect(connection, organization_id=org, program_definition_id=published["program_id"],
                                    actor_user_id=publisher, operation_id="v7-start-connect")

    monkeypatch.setattr(routes, "get_connection", release_db)
    monkeypatch.setattr(preparation, "get_connection", release_db)
    monkeypatch.setattr(sessions, "get_connection", release_db)
    monkeypatch.setattr(auth_service, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    if program_version == "2.1":
        from tests.integration.test_m5_battery_v06_scenarios_db import ControlledV06Gateway

        controls = ControlledV06Gateway
    elif controls is None:
        controls = V04Gateway
    if isinstance(controls, tuple):
        gateway_factory, legacy_cycle = controls
    else:
        gateway_factory, legacy_cycle = controls, False
    gateway = gateway_factory()
    if legacy_cycle or review_options.get("unmarked_cycle"):
        def build_legacy_manifest(**kwargs):
            if review_options.get("unmarked_cycle"):
                kwargs.pop("situation_review")
            manifest, _ = cycle_execution_manifest.build_manifest(**kwargs)
            if legacy_cycle:
                del manifest["dependencies"][cycle_execution_manifest.M5_PARTICIPANT_GROUNDING_DEPENDENCY]
            return manifest, cycle_execution_manifest.checksum(manifest)

        monkeypatch.setattr(m5_cycle_runtime, "build_manifest", build_legacy_manifest)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    if review_options.get("broken_compiler"):
        def cannot_compile(*args, **kwargs):
            raise ValueError("SYNTHETIC_COMPILATION_ERROR")

        monkeypatch.setattr("Api.m5_battery_contract.compile_candidate", cannot_compile)
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)

    with TestClient(app) as administrator, TestClient(app) as client:
        administrator.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(administrator_id))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        admin_path = f"/users/admin/organizations/{org}"
        form = administrator.post(admin_path + "/questionnaire/preview", json={
            "assignment_ref": "specialist-pilot", "source_author": "Синтетическая организация",
            "idempotency_key": "v7-start-questionnaire", "channel": "csv",
            "csv_text": (ROOT / "assessment_definitions/questionnaires/corporate/0.1/example.synthetic.csv").read_text(),
        })
        assert form.status_code == 201, form.text
        confirmed = administrator.post(admin_path + f"/questionnaire/{form.json()['id']}/confirm",
                                       json={"recipients": ["participant"]})
        assert confirmed.status_code == 200, confirmed.text
        assignment_payload = {
            "user_ids": [participant], "assignment_ref": "specialist-pilot", "operation_id": "v7-start-assignment",
            **({"situation_review_mode": review_options["mode"]} if "mode" in review_options else {}),
        }
        assigned = administrator.post(admin_path + "/assessment-assignments", json=assignment_payload)
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["items"][0]["status"] == "assigned", assigned.text
        assignment_id = assigned.json()["items"][0]["assignment_id"]
        if "mode" in review_options:
            replay = administrator.post(admin_path + "/assessment-assignments", json=assignment_payload)
            assert replay.json() == assigned.json()
            altered = administrator.post(admin_path + "/assessment-assignments",
                                         json={**assignment_payload, "situation_review_mode": "standard"})
            assert altered.status_code == 409, altered.text

        acquaintance = f"/users/{participant}/acquaintance"
        initial = client.get(acquaintance).json()
        assert initial["readiness"]["status"] == "ready", initial["readiness"]
        assert initial["prepared_plan"] is None
        consent = client.post(acquaintance + "/consent", json={
            "version": initial["readiness"]["briefing"]["consent_version"],
        })
        assert consent.status_code == 200, consent.text
        answers = client.put(acquaintance + "/answers", json={"confirm": True, "answers": {
            "answer_1": "Сверяю рабочие предложения с требованиями и обсуждаю решения с коллегами.",
            "answer_2": "Готовлю рекомендации, решение согласовывает руководитель.",
            "answer_3": "Использую карточки задач и материалы проверок.",
        }})
        assert answers.status_code == 200, answers.text
        resolved = client.post(acquaintance + "/resolve-profile")
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["late_readiness"]["status"] == "ready_to_prepare"

        operation_id = "v7-start-preparation"
        queued = client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": operation_id, "selected_skills": ["K1", "K2", "K3", "K4"],
        })
        assert queued.status_code == 202, queued.text
        worker = preparation.product_cycle_preparation_queue
        job = worker._claim()
        assert job["operation_id"] == operation_id
        worker._process(job)
        operation = client.get(f"/users/assessment/cycles/preparation/{operation_id}")
        assert operation.status_code == 200, operation.text
        if review_options.get("unmarked_cycle") or review_options.get("broken_compiler"):
            assert operation.json()["status"] == "failed", operation.text
            yield SimpleNamespace(operation_id=operation_id, assignment_id=assignment_id, operation=operation.json())
            return
        assert operation.json()["status"] == "completed", operation.text
        roles = {call[0].split(":")[1] for call in gateway.calls}
        assert roles == {"generation", "tester", "challenger"}

        state = client.get(acquaintance).json()
        plan = state["prepared_plan"]
        readiness = plan["start_readiness"]
        cycle_id = plan["cycle_id"]
        assert state["assignment_id"] == assignment_id
        assert readiness["can_start"] is True and readiness["reasons"] == [], readiness
        assert readiness["plan_revision_id"] == plan["revision_id"]
        assert readiness["cycle_id"] == cycle_id
        assert readiness["pilot_admission"]["program_ref"]["version"] == program_version
        with release_db() as connection:
            before = read_cycle(connection, cycle_id)
            assert before["started_at"] is None and before["consumed_seconds"] == 0
            assert before["catalog_ref_json"]["version"] == published["catalog_version"]
            assert observation_read(connection, "cycle", operation_id)["status"] == "completed"

        request = {"cycle_id": cycle_id, "idempotency_key": "v7-start-click"}
        opened = client.post("/users/assessment/cycles/start", json=request)
        assert opened.status_code == 201, opened.text
        runtime = opened.json()["runtime"]
        first = runtime["current_situation"]
        assert first["assessment_situation_id"] == readiness["assessment_situation_id"]
        assert first["status"] == "active" and first["participant_payload"]
        assert runtime["trace"]
        with release_db() as connection:
            started_at = read_cycle(connection, cycle_id)["started_at"]
            assert started_at is not None
        yield SimpleNamespace(
            client=client, worker=worker, assignment_id=assignment_id, cycle_id=cycle_id, cycle_db_id=before["id"],
            first=first, started_at=started_at, participant_id=participant, start_request=request, gateway=gateway,
            publisher=publisher, organization_id=org, legacy_cycle=legacy_cycle, program_version=program_version,
            operation_id=operation_id,
        )


@pytest.mark.integration
def test_synthetic_assignment_opens_the_prepared_v7_card_and_keeps_start_time(release_db, opened_specialist_pilot):
    pilot = opened_specialist_pilot
    assert pilot.client.post("/users/assessment/cycles/start", json=pilot.start_request).status_code == 201
    returned = pilot.client.get(f"/users/assessment/cycles/{pilot.cycle_id}/runtime")
    assert returned.status_code == 200, returned.text
    assert returned.json()["current_situation"] == pilot.first
    with release_db() as connection:
        assert read_cycle(connection, pilot.cycle_id)["started_at"] == pilot.started_at
        assert connection.execute("""SELECT count(*) AS n FROM m5_cycles WHERE assignment_id=%s""",
                                  (pilot.assignment_id,)).fetchone()["n"] == 1
        assert connection.execute("""SELECT count(*) AS n FROM m5_cycle_time_intervals
            WHERE cycle_db_id=%s AND interval_type='collecting'""", (pilot.cycle_db_id,)).fetchone()["n"] == 1
    assert {call[0].split(":")[1] for call in pilot.gateway.calls} == {"generation", "tester", "challenger"}


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [{
    "gateway": lambda: ReviewGateway(reject=("tester",)), "unmarked_cycle": True,
}], indirect=True, ids=["unmarked-blocks"])
def test_unmarked_cycle_still_blocks_a_reviewer_refusal(release_db, opened_specialist_pilot):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    with release_db() as connection:
        receipt = lookup(connection, reference("cycle", pilot.operation_id))[-1]["functional_preparation"]
        cycle = connection.execute("SELECT id,execution_manifest_json FROM m5_cycles WHERE assignment_id=%s",
                                   (pilot.assignment_id,)).fetchone()
        assert "situation_review" not in cycle["execution_manifest_json"]["runtime_refs"]
        assert not connection.execute("SELECT 1 FROM m5_assessment_situations WHERE cycle_db_id=%s",
                                      (cycle["id"],)).fetchone()
    assert receipt["decision"]["actual"] == {"admitted": False, "reason": "STANDARD_REVIEW_BLOCKED"}
    assert receipt["presented_version"] is None


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [{
    "gateway": lambda: ReviewGateway(transport="missing"), "unmarked_cycle": True,
}], indirect=True, ids=["review-timeout"])
def test_unmarked_cycle_retains_the_technical_retry(release_db, opened_specialist_pilot):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    assert pilot.operation["retry_allowed"] is True
    with release_db() as connection:
        receipt = lookup(connection, reference("cycle", pilot.operation_id))[-1]["functional_preparation"]
    assert receipt["role_statuses"] == {"tester": "INCOMPLETE", "challenger": "PASS"}
    assert receipt["decision"]["standard"]["admitted"] is False
    assert receipt["presented_version"] is None


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [{
    "gateway": lambda: ReviewGateway(reject=("challenger",)), "mode": "advisory", "broken_compiler": True,
}], indirect=True, ids=["server-failure"])
def test_advisory_queue_saves_both_reasons_for_a_server_block(release_db, opened_specialist_pilot):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    with release_db() as connection:
        receipt = lookup(connection, reference("cycle", pilot.operation_id))[-1]["functional_preparation"]
        assert not connection.execute("""SELECT 1 FROM m5_assessment_situations s
            JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.assignment_id=%s""",
            (pilot.assignment_id,)).fetchone()
    assert receipt["decision"]["actual"] == {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
    assert receipt["decision"]["server_failures"][0]["code"] == "M5_FUNCTIONAL_COMPILATION_FAILED"
    assert receipt["role_statuses"] == {"tester": "PASS", "challenger": "FAIL"}
    assert receipt["presented_version"] is None


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [{
    "gateway": lambda: ReviewGateway(reject=("tester",)), "mode": "advisory",
}], indirect=True, ids=["advisory"])
def test_advisory_cycle_resumes_and_preserves_the_original_finding_after_report(release_db, opened_specialist_pilot):
    from Api import m7_cycle_planner
    from Api.m5_situation_review_policy import cycle_rule
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup
    from tests.integration.test_m5_battery_scenario_db import submit
    from tests.integration.test_m10_product_path_db import _drain_product_pipeline, _resolve_interim_for_finish

    pilot = opened_specialist_pilot
    cycle_id = pilot.cycle_id
    runtime_path = f"/users/assessment/cycles/{cycle_id}/runtime"
    route_path = f"/users/assessment/m7/cycles/{cycle_id}"
    first_as = pilot.first["assessment_situation_id"]
    situation = first_as
    first_ref = reference("cycle", pilot.operation_id)
    with release_db() as connection:
        cycle = read_cycle(connection, cycle_id)
        frozen_rule = cycle_rule(cycle)
        route = m7_cycle_planner.read_plan(connection, cycle_id)["plan"]["route"]
        initial = lookup(connection, first_ref)[-1]["functional_preparation"]
    assert frozen_rule == {"mode": "advisory", "version": "1"}
    assert initial["role_statuses"] == {"tester": "FAIL", "challenger": "PASS"}
    assert initial["decision"]["standard"] == {"review_status": "FAIL", "admitted": False}
    assert initial["decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
    assert initial["presented_version"]["assessment_situation_id"] == first_as
    assert len(route) >= 2
    assert pilot.client.get(runtime_path).json()["current_situation"] == pilot.first

    for position, _ in enumerate(route, start=1):
        events, _ = submit(release_db, situation,
                           "Сопоставляю данные, предлагаю рабочий шаг и оговариваю предел проверки.",
                           {}, control="FINAL")
        assert any(event["event_type"] == "scenario_completed" for event in events)
        with release_db() as connection:
            _resolve_interim_for_finish(connection, release_db, situation, user_id=pilot.participant_id)
        finished = pilot.client.post(route_path + "/finish-situation", json={"idempotency_key": f"advisory-finish:{position}"})
        assert finished.status_code == 200, finished.text
        if position == len(route):
            break
        paused = pilot.client.get(runtime_path).json()
        assert paused["between_situations"] is True
        next_id = "next:" + situation
        queued = pilot.client.post(route_path + "/next", json={
            "idempotency_key": next_id, "after_assessment_situation_id": situation,
        })
        assert queued.status_code == 201, queued.text
        job = pilot.worker._claim()
        assert job["operation_id"] == next_id
        pilot.worker._process(job)
        operation = pilot.client.get(f"/users/assessment/cycles/preparation/{next_id}")
        assert operation.json()["status"] == "completed", operation.text
        ready = pilot.client.get(runtime_path).json()["next_presentation"]
        with release_db() as connection:
            waiting = lookup(connection, reference("cycle", next_id))[-1]["functional_preparation"]
        assert waiting["presented_version"] is None
        assert waiting["decision"]["rule"] == frozen_rule
        presented = pilot.client.post(route_path + "/present-next", json=ready)
        assert presented.status_code == 201, presented.text
        situation = ready["assessment_situation_id"]
        assert pilot.client.get(runtime_path).json()["current_situation"]["assessment_situation_id"] == situation
        with release_db() as connection:
            resumed = lookup(connection, reference("cycle", next_id))[-1]["functional_preparation"]
        assert resumed["presented_version"]["assessment_situation_id"] == situation
        assert resumed["presented_version"]["candidate_checksum"] == waiting["candidate_checksum"]

    _drain_product_pipeline(release_db)
    report = pilot.client.get(f"/users/assessment/m8/cycles/{cycle_id}/reports/latest")
    assert report.status_code == 200, report.text
    c67 = report.json()["c67"]
    assert any(skill["score"] is not None for skill in c67["skills"])
    assert any(competency["skill_ids"] for competency in c67["competencies"])
    pdf = pilot.client.get(f"/users/assessment/m8/reports/{c67['report_id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    with release_db() as connection:
        assert cycle_rule(read_cycle(connection, cycle_id)) == frozen_rule
        assert lookup(connection, first_ref)[-1]["functional_preparation"] == initial


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot,rule_version,closing_code", [
    (None, "1.8.4", "FINAL"),
    ("2.1", "1.10.4", "STOP"),
], indirect=["opened_specialist_pilot"], ids=["2.0-final", "2.1-stop"])
def test_spec03_saved_turn_uses_the_pinned_control_and_delivers_m04_once(
    release_db, opened_specialist_pilot, monkeypatch, rule_version, closing_code,
):
    from Api import m5_scenario_runtime as runtime
    from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
    from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched, submit
    from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish

    pilot = opened_specialist_pilot
    first = pilot.first["assessment_situation_id"]
    submit(release_db, first, "Сдаю итоговую рекомендацию.", {}, control="FINAL")
    with release_db() as connection:
        _resolve_interim_for_finish(connection, release_db, first, user_id=pilot.participant_id)

    client = pilot.client
    cycle_path = f"/users/assessment/cycles/{pilot.cycle_id}"
    next_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
    closed = client.post(next_path + "/finish-situation", json={"idempotency_key": "task16-finish-first"})
    assert closed.status_code == 200, closed.text
    next_key = "next:" + first
    queued = client.post(next_path + "/next", json={
        "idempotency_key": next_key, "after_assessment_situation_id": first,
    })
    assert queued.status_code == 201, queued.text
    pilot.worker._process(pilot.worker._claim())
    ready = client.get(cycle_path + "/runtime").json()["next_presentation"]
    presented = client.post(next_path + "/present-next", json=ready)
    assert presented.status_code == 201, presented.text
    as_id = ready["assessment_situation_id"]
    situation_path = f"/users/assessment/m5/situations/{as_id}"
    with release_db() as connection:
        opening = runtime.trace(connection, as_id)
        situation = runtime._as_row(connection, as_id)
        assert situation["snapshot_json"]["case_ref"]["id"] == "CASE.SPEC.03"
        design = situation["execution_payload_json"]["runtime_rules"]["battery_scenario"]
        m04 = design["concrete_materials"]["M04"]

    class Gateway(TurnGateway):
        controls = []
        raw = ""

        def chat(self, messages, **kwargs):
            sent = json.loads(messages[-1]["content"])
            condition = sent.get("condition")
            if isinstance(condition, dict) and "finish" in condition:
                self.controls.append(sent)
                return self.raw
            return super().chat(messages, **kwargs)

    colleagues = ["C1", "C2", "C3"]
    gateway = Gateway({"E01_UPDATE": matched(speaker_ids=colleagues), "E03_REPLY": matched(speaker_ids=colleagues)},
                      control="CONTINUE", recipients=colleagues)
    monkeypatch.setattr(runtime, "DeepSeekSemanticAdapter",
                        lambda *, operation: DeepSeekSemanticAdapter(gateway, operation=operation))
    monkeypatch.setattr(runtime, "DeepSeekCharacterAdapter",
                        lambda *, operation: DeepSeekCharacterAdapter(gateway, operation=operation))

    def snapshot():
        with release_db() as connection:
            return runtime.trace(connection, as_id)

    def send(key, text):
        return client.post(situation_path + "/turns", json={
            "request_id": key, "turn_id": str(uuid4()), "content": text,
        })

    assert not any(event["material_id"] == "M04" for event in client.get(situation_path + "/trace").json()["events"])
    gateway.raw = '{"code":"CONTINUE","basis":"Синтетическое предложение"}'
    gateway.rules["E01_UPDATE"] = matched(speaker_ids="C2")
    invalid_delivery = send("task16-invalid-delivery", "Коллеги, когда сможете сверить общий свод?")
    assert invalid_delivery.status_code == 502 and invalid_delivery.json()["detail"] == "SEMANTIC_OUTPUT_INVALID"
    before_retry = snapshot()
    assert before_retry["events"] == opening["events"] and not gateway.character_calls
    gateway.rules["E01_UPDATE"] = matched(speaker_ids=colleagues)

    command = {"request_id": "task16-proposal", "turn_id": str(uuid4()),
               "content": "Коллеги, сможете сверить свои части и затем обновить общий свод?"}
    identity = {key: command[key] for key in ("request_id", "turn_id")}
    invalid = ('{"code":"CONTINUE","basis":"Синтетическое предложение","type":"FINAL"}'
               if pilot.program_version == "2.0" else
               '{"code":"UNLISTED","basis":"Синтетическое предложение","type":"json_object"}')
    gateway.raw = invalid
    rejected = client.post(situation_path + "/turns", json=command)
    assert (rejected.status_code, rejected.json()["detail"]) == (502, "SEMANTIC_OUTPUT_INVALID")
    saved = snapshot()
    assert saved["events"] == before_retry["events"] and len(saved["turns"]) == len(before_retry["turns"]) + 1
    for _ in range(2):
        readback = client.get(situation_path + "/answer-status", params=identity).json()
        assert readback["status"] == "accepted" and readback["processing_status"] == "failed"
        assert readback["turn"]["content_text"] == command["content"]
    assert snapshot() == saved and len(gateway.controls) == 2 and not gateway.character_calls

    marked = '{"type":"json_object","code":"CONTINUE","basis":"Синтетическое предложение"}'
    gateway.raw = marked
    response = client.post(situation_path + "/turns", json=command)
    assert response.status_code == 200, response.text
    applied = response.json()
    update, = [event for event in applied["events"] if event["material_id"] == "M04"]
    assert update["event_type"] == "mandatory_update"
    assert update["payload_json"]["recipient_ids"] == ["assessee"]
    assert len(gateway.controls) == 3 and len(gateway.character_calls) == 3
    assert all(m04 not in call["character"]["known_facts"] for call in gateway.character_calls)
    processed = snapshot()
    assert client.post(situation_path + "/turns", json=command).json() == {**applied, "idempotent": True}
    assert client.get(situation_path + "/answer-status", params=identity).json()["processing_status"] == "applied"
    assert snapshot() == processed and len(gateway.controls) == 3 and len(gateway.character_calls) == 3
    assert sum(str(turn["turn_id"]) == command["turn_id"] for turn in processed["turns"]) == 1
    assert len(processed["turns"]) - len(saved["turns"]) == 3
    assert sum(event["material_id"] == "M04" for event in processed["events"]) == 1
    assert sum(event["material_id"] == "M04" for event in client.get(situation_path + "/trace").json()["events"]) == 1
    attempts = [row for row in processed["ai_attempts"] if row["action_key"] == "task16-proposal:SCENARIO_CONTROL"]
    assert [row["outcome"] for row in attempts] == ["rejected", "accepted"]
    assert [row["response_json"]["content"] for row in attempts] == [invalid, marked]
    assert [row["attempt_no"] for row in attempts] == [1, 2]
    for attempt in attempts:
        validation = attempt["validation_json"]
        assert validation["rule_version"] == rule_version and validation["turn_id"] == command["turn_id"]
        assert validation["request_id"] == command["request_id"]
        assert attempt["boundary_sequence"] == saved["turns"][-1]["sequence_no"]
    assert attempts[1]["accepted_result_ref"] and attempts[1]["validation_json"]["result"]["code"] == "CONTINUE"

    gateway.raw = '{"code":"CONTINUE","basis":"Синтетический вопрос"}'
    gateway.recipients = ["OUTSIDE_AS"]
    invalid_audience = send("task16-invalid-audience", "Коллега 3, можно уточнить ваш вклад?")
    assert invalid_audience.status_code == 200 and invalid_audience.json()["events"] == []
    assert len(gateway.character_calls) == 3

    gateway.recipients = ["C3"]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=["C3"])}
    private = send("task16-private", "Коллега 3, когда сможете сверить свою часть?")
    assert private.status_code == 200 and len(private.json()["events"]) == 1
    assert gateway.character_calls[-1]["character"]["character_id"] == "C3"
    assert m04 not in gateway.character_calls[-1]["character"]["known_facts"]

    gateway.recipients = ["C2"]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=["C2"])}
    owner = send("task16-m04-owner", "Коллега 2, когда сможете обновить свод?")
    assert owner.status_code == 200 and len(owner.json()["events"]) == 1
    assert gateway.character_calls[-1]["character"]["character_id"] == "C2"
    assert m04 in gateway.character_calls[-1]["character"]["known_facts"]

    gateway.raw = '{"type":"json_object","code":"UNKNOWN","basis":"Смысл неясен"}'
    unclear = send("task16-unclear", "Может быть.")
    assert unclear.status_code == 200
    assert [event["payload_json"]["speaker_id"] for event in unclear.json()["events"]] == ["FACILITATOR"]
    gateway.raw = json.dumps({"type": "json_object", "code": closing_code, "basis": "Синтетическое завершение"})
    closing = send("task16-closing", "Это мой итог." if closing_code == "FINAL" else "Останавливаю диалог.")
    assert closing.status_code == 200
    end, = closing.json()["events"]
    assert end["event_type"] == "scenario_completed"
    assert end["cause_json"]["reason"] == (
        "participant_final_submission" if closing_code == "FINAL" else "participant_ended_scenario"
    )


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [
    pytest.param(ClarifyingGateway, id="current-manifest"),
    pytest.param((ClarifyingGateway, True), id="persisted-2.0-manifest"),
], indirect=True)
def test_first_and_next_on_published_program_replay_targeted_clarification(
    release_db, opened_specialist_pilot, monkeypatch, tmp_path,
):
    from Api import assessment_start_readiness
    from tests.integration.test_m5_battery_scenario_db import submit
    from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish

    pilot = opened_specialist_pilot
    as_id = pilot.first["assessment_situation_id"]
    runtime_path = f"/users/assessment/cycles/{pilot.cycle_id}/runtime"
    next_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"

    def verify_saved(situation_id, operation_id, expected_case):
        with release_db() as connection:
            cycle = read_cycle(connection, pilot.cycle_id)
            assert cycle_execution_manifest.resolve_review_response(cycle) == (
                ROOT / cycle_execution_manifest.M5_REVIEW_RESPONSE_PACKAGE
            )
            saved = connection.execute(
                """SELECT execution_payload_json #>'{ai_operations,functional_personalization}' AS trace
                   FROM m5_assessment_situations WHERE assessment_situation_id=%s AND cycle_db_id=%s""",
                (situation_id, pilot.cycle_db_id),
            ).fetchone()["trace"]
        assert saved["source_snapshot"]["case_version"]["case_id"] == expected_case
        assert saved["source_snapshot"]["refs"]["protocol_package"]["version"] == "7.0.0"
        assert saved["source_snapshot"]["refs"]["review_response"]["version"] == "1.0.0"
        batch = saved["tester"]["provider_operation"]["batches"][0]
        assert batch["clarification"]["accepted_check_ids"] == [CLARITY]
        assert saved["repair"] is None
        for _ in range(2):
            assessment_start_readiness.functional_gate(
                saved, operation_id=operation_id, cycle=cycle, case_version=saved["source_snapshot"]["case_version"],
            )

    verify_saved(as_id, "v7-start-preparation", "CASE.SPEC.02")
    if pilot.legacy_cycle:
        from scripts.release_specialist_pilot import publish_v06_program

        publish_v06_fixture(pilot.publisher, tmp_path)
        with release_db() as connection:
            candidate = publish_v06_program(connection, publisher=pilot.publisher, principal="fixture-deployer")
            assert candidate["program_version"] == "2.1" and candidate["catalog_version"] == "1.4.5"
            old_cycle = read_cycle(connection, pilot.cycle_id)
            assert old_cycle["catalog_ref_json"]["version"] == "1.4.4"
            assert cycle_execution_manifest.resolve_participant_grounding(old_cycle) is None
        returned = pilot.client.get(runtime_path)
        assert returned.status_code == 200
        assert returned.json()["current_situation"] == pilot.first
    submit(release_db, as_id, "Сопоставляю подтверждённые сроки и сообщаю предел проверки.", {}, control="FINAL")
    with release_db() as connection:
        _resolve_interim_for_finish(connection, release_db, as_id, user_id=pilot.participant_id)
    closed = pilot.client.post(next_path + "/finish-situation", json={"idempotency_key": "task10-finish-first"})
    assert closed.status_code == 200, closed.text
    next_id = "next:" + as_id
    queued = pilot.client.post(next_path + "/next", json={"idempotency_key": next_id, "after_assessment_situation_id": as_id})
    assert queued.status_code == 201, queued.text
    job = pilot.worker._claim()
    assert job["operation_id"] == next_id
    gate_calls = []
    replay = assessment_start_readiness.functional_gate

    def record_gate(trace, **kwargs):
        replay(trace, **kwargs)
        gate_calls.append(kwargs["operation_id"])

    monkeypatch.setattr(assessment_start_readiness, "functional_gate", record_gate)
    pilot.worker._process(job)
    assert gate_calls == [next_id]
    operation = pilot.client.get(f"/users/assessment/cycles/preparation/{next_id}")
    assert operation.json()["status"] == "completed", operation.text
    ready = pilot.client.get(runtime_path).json()["next_presentation"]
    next_as = ready["assessment_situation_id"]
    assert next_as != as_id
    verify_saved(next_as, next_id, "CASE.SPEC.03")
    presented = pilot.client.post(next_path + "/present-next", json=ready)
    assert presented.status_code == 201, presented.text
    assert presented.json()["runtime"]["current_situation"]["assessment_situation_id"] == next_as
    if pilot.legacy_cycle:
        with release_db() as connection:
            continued = read_cycle(connection, pilot.cycle_id)
        assert continued["execution_manifest_checksum"] == old_cycle["execution_manifest_checksum"]
        assert continued["catalog_ref_json"] == old_cycle["catalog_ref_json"]


def publish_v06_fixture(publisher, tmp_path):
    from scripts.plan_specialist_program_release import BATTERY_V06_PACKAGE

    return publish_battery_fixture(publisher, tmp_path, BATTERY_V06_PACKAGE)


def publish_v07_fixture(publisher, tmp_path):
    from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE

    return publish_battery_fixture(publisher, tmp_path, BATTERY_V07_PACKAGE)


def publish_battery_fixture(publisher, tmp_path, package_dir):
    from Api.cycle_execution_manifest import M5_BATTERY_PILOT_REVIEW_PACKAGES
    from Api.m5_battery_contract import load_scenario
    from Api.m5_case_runtime import checksum
    from Api.m5_passport_generation import read_as_package
    from scripts.plan_specialist_program_release import (
        ADMISSION_EVIDENCE, PILOT_BANKS, PILOT_REVIEW_BY_BANK, build_trace, publish_admitted_catalog,
    )

    runtime_dir, _, catalog_version, scenario = PILOT_BANKS[package_dir]
    bank = json.loads((package_dir / "case-package.json").read_bytes())
    source = build_trace(package_dir, runtime_dir)
    _, prepared_contract, review = read_as_package(ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES[PILOT_REVIEW_BY_BANK[package_dir]])
    proof = tmp_path / f"synthetic-{bank['version']}-publication.json"
    proof.write_text(json.dumps({
        "human_review_ref": "SYNTHETIC isolated publication contract fixture",
        "as_contract_ref": bank["as_contract_ref"],
        "prepared_as_contract_ref": prepared_contract,
        "review_package": review["protocol_package"],
        "scenario_ref": load_scenario(bank["cases"][0], ROOT / scenario)["ref"],
        "runtime_rule_ref": {key: source["runtime"][key] for key in ("id", "version", "manifest_checksum")},
        "scopes": dict.fromkeys(ADMISSION_EVIDENCE, "PASS"),
        "cases": {case["case_id"]: checksum(case) for case in bank["cases"]},
    }))
    return publish_admitted_catalog(
        source, published_by=publisher, decision_basis="SYNTHETIC isolated publication contract fixture",
        catalog_id="specialist-pilot", catalog_version=catalog_version, idempotency_key=f"fixture-{catalog_version}",
        organization_id=None, package_dir=package_dir, runtime_dir=runtime_dir, evidence_path=proof,
    )


@pytest.mark.integration
def test_v06_release_binds_an_admitted_catalog_without_switching_existing_cycle(release_db, tmp_path):
    from scripts.release_specialist_pilot import publish_v06_program

    with release_db() as connection:
        publisher, _, org, _, cycle_id = seed_baseline(connection)
        old_program = release(connection, directory=RELEASE_DIR, publisher=publisher, principal="fixture-deployer")
        assessment_programs.connect(connection, organization_id=org, program_definition_id=old_program["program_id"],
                                    actor_user_id=publisher, operation_id="v06-fixture-old-program")
        old_cycle = read_cycle(connection, cycle_id)
        with pytest.raises(ValueError, match="PILOT_PLAN_RELEASE_ADMITTED_CATALOG_REQUIRED"):
            publish_v06_program(connection, publisher=publisher, principal="fixture-deployer")

    admitted = publish_v06_fixture(publisher, tmp_path)
    with release_db() as connection:
        result = publish_v06_program(connection, publisher=publisher, principal="fixture-deployer")
        assert result["catalog_db_id"] == admitted["catalog"]["catalog_db_id"]
        assert result["catalog_version"] == "1.4.5" and result["program_version"] == "2.1"
        assert publish_v06_program(connection, publisher=publisher, principal="fixture-deployer") == {
            **result, "result": "existing",
        }
        assert_running_cycle_unchanged(old_cycle, read_cycle(connection, cycle_id))
        row = connection.execute("""SELECT program_definition_id FROM organization_assessment_program_connections
            WHERE organization_id=%s AND is_current""", (org,)).fetchone()
        assert row["program_definition_id"] == old_program["program_id"]
        program = connection.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                     (result["program_id"],)).fetchone()
        design = pilot_plan_binding.validate_published_program(connection, program)["review"]["payload"]
        assert design["route_requirements"] == {
            "minimum_target_count": 39, "required_target_ids": design["proposed_target_ids"],
        }
        assert len(design["cases"]) == 9 and design["catalog_ref"]["catalog_version"] == "1.4.5"


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", ["2.1"], indirect=True)
def test_v07_release_preserves_the_v09_cycle_and_eight_case_versions(release_db, opened_specialist_pilot, tmp_path):
    from scripts.release_specialist_pilot import publish_v07_program

    pilot = opened_specialist_pilot
    case_id = "CASE.SPEC.02"
    with release_db() as connection:
        old_cycle = read_cycle(connection, pilot.cycle_id)
        old_catalog = assessment_programs.current_connection(connection, organization_id=pilot.organization_id)

    admitted = publish_v07_fixture(pilot.publisher, tmp_path)
    repeated = publish_v07_fixture(pilot.publisher, tmp_path)
    assert repeated["catalog"]["catalog_db_id"] == admitted["catalog"]["catalog_db_id"]
    with release_db() as connection:
        release_args = {"publisher": pilot.publisher, "principal": "fixture-deployer"}
        published = publish_v07_program(connection, **release_args)
        assert published["catalog_db_id"] == admitted["catalog"]["catalog_db_id"]
        assert (published["program_version"], published["catalog_version"]) == ("2.2", "1.4.6")
        assert publish_v07_program(connection, **release_args) == {**published, "result": "existing"}

        def cases(catalog_id):
            rows = connection.execute("""SELECT cv.case_id,cv.case_version,cv.status,cv.base_role,
                cv.content_json,cv.content_checksum FROM m5_catalog_case_versions member
                JOIN m5_case_versions cv ON cv.id=member.case_version_id
                WHERE member.catalog_db_id=%s""", (catalog_id,)).fetchall()
            return {row["case_id"]: row for row in rows}

        previous = cases(old_catalog["catalog_version_id"])
        new = cases(published["catalog_db_id"])
        assert len(new) == 9
        assert new[case_id]["case_version"] == "v0.10-pilot.1"
        assert previous[case_id]["case_version"] == "v0.9-pilot.1"
        assert new[case_id]["content_json"]["passport_source"]["sha256"] == (
            "908c9c8ece5561491120b5c0b82086ac06c16e1090343f1478db770d41b7cdc9"
        )
        assert new[case_id]["content_checksum"] == "49b8bac3951ff9de462b9f97cf82c86ccfdcdfc93781f2c9cf83fa97865745ba"
        assert previous[case_id]["content_checksum"] == "0c24dee903c15472d87e3844ddf54dbcadb079b4881f307ad9339618ae17eef0"
        assert {k: v for k, v in new.items() if k != case_id} == {k: v for k, v in previous.items() if k != case_id}

        current = assessment_programs.current_connection(connection, organization_id=pilot.organization_id)
        assert current["program_version"] == "2.1"
        connection_ref = assessment_programs.connect(
            connection, organization_id=pilot.organization_id, program_definition_id=published["program_id"],
            actor_user_id=pilot.publisher, operation_id="v07-fixture-new-program",
        )
        assert connection_ref["program_version"] == "2.2"
        assert_running_cycle_unchanged(old_cycle, read_cycle(connection, pilot.cycle_id))
        frozen = connection.execute("""SELECT cv.case_id,cv.case_version,cv.content_checksum
            FROM m5_assessment_situations situation JOIN m5_case_versions cv ON cv.id=situation.case_version_id
            WHERE situation.cycle_db_id=%s AND situation.assessment_situation_id=%s""",
            (pilot.cycle_db_id, pilot.first["assessment_situation_id"])).fetchone()
        assert frozen == {key: previous[case_id][key] for key in ("case_id", "case_version", "content_checksum")}

    returned = pilot.client.get(f"/users/assessment/cycles/{pilot.cycle_id}/runtime")
    assert returned.status_code == 200, returned.text
    assert returned.json()["current_situation"] == pilot.first


def _role_repair_gateway():
    return GroundingGateway(defects=(("P00", FUNCTION_SUBSTITUTION),))


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [_role_repair_gateway], indirect=True)
def test_first_and_next_preserve_confirmed_m4_after_profile_edit(release_db, opened_specialist_pilot):
    from Api import assessment_start_readiness
    from Api.m5_battery_contract import FACILITATOR
    from tests.integration.test_m5_battery_scenario_db import matched, submit
    from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish

    pilot = opened_specialist_pilot
    first_id = pilot.first["assessment_situation_id"]
    runtime_path = f"/users/assessment/cycles/{pilot.cycle_id}/runtime"
    next_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"

    def trace(connection, as_id):
        row = connection.execute(
            """SELECT personalized_profile_id,
                      execution_payload_json #>'{ai_operations,functional_personalization}' AS trace
               FROM m5_assessment_situations WHERE assessment_situation_id=%s AND cycle_db_id=%s""",
            (as_id, pilot.cycle_db_id),
        ).fetchone()
        return row["personalized_profile_id"], row["trace"]

    assert len(pilot.gateway.calls) == 14
    pilot.gateway.defects = ()
    with release_db() as connection:
        cycle = read_cycle(connection, pilot.cycle_id)
        frozen_profile_id, saved_first = trace(connection, first_id)
        assert saved_first["repair"]["outcome"] == "PASS"
        assert any(FUNCTION_SUBSTITUTION in row["Текст"] for row in saved_first["repair"]["original_candidate_as"]["Материалы"])
        expected_start = saved_first["source_snapshot"]["participant_grounding"]["p00"]["task_opening"]
        assert pilot.first["participant_payload"]["introduction"].startswith(expected_start)
        assert cycle_execution_manifest.resolve_participant_grounding(cycle) == (
            ROOT / cycle_execution_manifest.M5_PARTICIPANT_GROUNDING_PACKAGE
        )
        before = saved_first["source_snapshot"]["grounded_profile"]
        user = before["user_context"]
        assert user["position_or_status"] == ""
        assert user["decision_situations"] == "Готовлю рекомендации, решение согласовывает руководитель."
        assert user["constraints_and_interactions"] == "Использую карточки задач и материалы проверок."
        source_ids = saved_first["source_snapshot"]["refs"]["profile"]["sources"]
        context_id = assessment_contexts.create_user_context_draft(
            connection, user_id=pilot.participant_id, identity={"full_name": "Синтетический участник"},
            professional={**user, "position_or_status": "Эксперт по складской логистике",
                          "decision_situations": "Утверждаю график только собственной смены."},
        )
        assessment_contexts.confirm_user_context(connection, version_id=context_id, user_id=pilot.participant_id)
        configuration = connection.execute(
            "SELECT assessment_configuration_id FROM assessment_personalized_profiles WHERE id=%s",
            (frozen_profile_id,),
        ).fetchone()
        new_profile = assessment_contexts.create_personalized_profile(
            connection, user_id=pilot.participant_id, assessment_configuration_id=configuration["assessment_configuration_id"],
            organization_context_version_id=source_ids["organization_context"], role_profile_version_id=source_ids["role_profile"],
            user_context_version_id=context_id,
        )
        assert new_profile["id"] != frozen_profile_id and len(pilot.gateway.calls) == 14

    returned = pilot.client.get(runtime_path)
    assert returned.status_code == 200, returned.text
    assert returned.json()["current_situation"] == pilot.first

    inappropriate_reply = "Как инженер внедрения, вы сами утверждаете срок за обе команды."
    events, character_calls = submit(
        release_db, first_id, "Что означает оговорка в M05?", {
            "E01_FACT": matched(speaker_ids=[FACILITATOR]),
            "@accepted": {"code": "NO_MATCH", "details": {"text": inappropriate_reply}},
        }, responses={FACILITATOR: inappropriate_reply}, replay=True,
    )
    assert character_calls[0]["reaction_constraint"]["profile"] == before
    reply = next(item["payload_json"] for item in events if item["event_type"] == "character_response")
    assert reply["scenario_event_ids"] == []
    assert inappropriate_reply not in reply["response"]

    submit(release_db, first_id, "Сопоставляю варианты и сдаю рекомендацию.", {}, control="FINAL")
    with release_db() as connection:
        _resolve_interim_for_finish(connection, release_db, first_id, user_id=pilot.participant_id)
    closed = pilot.client.post(next_path + "/finish-situation", json={"idempotency_key": "task11-close"})
    assert closed.status_code == 200, closed.text
    operation_id = "next:" + first_id
    queued = pilot.client.post(next_path + "/next", json={
        "idempotency_key": operation_id, "after_assessment_situation_id": first_id,
    })
    assert queued.status_code == 201, queued.text
    pilot.worker._process(pilot.worker._claim())
    assert len(pilot.gateway.calls) == 21
    ready = pilot.client.get(runtime_path).json()["next_presentation"]
    presented = pilot.client.post(next_path + "/present-next", json=ready)
    assert presented.status_code == 201, presented.text

    with release_db() as connection:
        current_cycle = read_cycle(connection, pilot.cycle_id)
        old_profile, saved_next = trace(connection, ready["assessment_situation_id"])
        assert old_profile == frozen_profile_id
        assert trace(connection, first_id)[1] == saved_first
        assert current_cycle["profile_ref_json"] == cycle["profile_ref_json"]
        source = saved_next["source_snapshot"]
        assert source["case_version"]["case_id"] == "CASE.SPEC.03"
        assert source["grounded_profile"] == before and source["refs"]["profile"]["sources"] == source_ids
        assessment_start_readiness.functional_gate(saved_next, operation_id=operation_id,
                                                   cycle=current_cycle, case_version=source["case_version"])
