import json
import shutil
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from Api import assessment_contexts, assessment_programs, cycle_execution_manifest, database, m5_cycle_runtime, pilot_plan_binding
from Api.assessment_methodology_publication import publish_m2_qa_configuration
from Api.assessment_role_profiles import publish_base_roles
from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.m5_catalog_integrity import case_admission, publish_catalog, resolve_configuration_catalog, resolve_profile_base_role
from Api.m5_cycle_runtime import create_cycle, create_session, read_cycle, start_session
from Api.m5_storage import import_package
from Api.m7_planning_package import methodology_targets
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from Api.schema_bootstrap import bootstrap_base
from scripts.plan_specialist_program_release import PACKAGE_DIR, build_admitted_materials
from scripts.release_specialist_pilot import RELEASE_DIR, ROOT, load_release, release, release_configuration
from tests.integration.test_m5_battery_v06_scenarios_db import ControlledV06Gateway
from tests.unit.test_m5_participant_grounding import FUNCTION_SUBSTITUTION, GroundingGateway
from tests.unit.test_m5_review_clarification import AUTHORITY, CLARITY, ClarifyingGateway


SCENARIO_EXECUTABILITY = "common.scenario_executability"
WRAPPED_EMPTY_REPAIR = '{"candidate_as":{}}'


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


class Pilot21ReviewGateway(ControlledV06Gateway):
    def __init__(self, *, reject=(), tester_transport=None, wire_gateway=None, repair=None,
                 target_case="CASE.SPEC.02", review_fault=None, invalid_material=False,
                 wrap_repair=False, remove_repair_materials=False):
        super().__init__()
        self.reject = reject
        self.tester_transport = tester_transport
        self.wire_gateway = wire_gateway
        self.repair = repair
        self.target_case = target_case
        self.review_fault = review_fault
        self.invalid_material = invalid_material
        self.wrap_repair = wrap_repair
        self.remove_repair_materials = remove_repair_materials

    def chat_with_trace(self, messages, **kwargs):
        key = kwargs["routing_key"]
        payload = json.loads(next(item["content"] for item in reversed(messages) if item["role"] == "user"))
        case_id = (payload.get("candidate_as") or payload.get("case") or {}).get("CaseID")
        if case_id != self.target_case:
            return super().chat_with_trace(messages, **kwargs)
        if self.tester_transport and ":tester:01:" in key and payload["review_dispatch"]["round"] == 1:
            self.calls.append((key, messages, payload))
            if self.wire_gateway:
                return self.wire_gateway.chat_with_trace(messages, **kwargs)
            raise LlmGatewayError("Synthetic Tester timeout", sent={"messages": messages})
        if ":generation:repair:" in key and self.repair not in {None, "changed"}:
            self.calls.append((key, messages, payload))
            if self.repair == "timeout":
                raise LlmGatewayError("Synthetic repair timeout", sent={"messages": messages})
            return SimpleNamespace(content=self.repair, sent={"messages": messages}, provider={})
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in key:
            candidate = json.loads(response.content)
            operation = key.split(":generation:", 1)[0]
            candidate["AssessmentSituationID"] = str(uuid5(NAMESPACE_URL, f"task1-review:{operation}:{case_id}"))
            if self.invalid_material:
                material = next(row for row in candidate["Материалы"] if row["MaterialID"] == "M03")
                material["Текст"] += "\n\nПлановая комплектность заявок варианта A за июль составляет 81 %."
            if self.repair == "changed" and ":generation:repair:" in key:
                candidate["Название"] += " · уточнённая редакция"
                if self.remove_repair_materials:
                    candidate["Материалы"] = []
                if self.wrap_repair:
                    candidate = {"candidate_as": candidate}
            response.content = json.dumps(candidate, ensure_ascii=False)
        if self.review_fault == "mismatch" and ":tester:01:" in key:
            response.sent["messages"] = [*messages, {"role": "system", "content": "Synthetic dispatch mismatch"}]
        return response

    def review_response(self, routing, payload, checks):
        dispatch = payload["review_dispatch"]
        if payload["candidate_as"]["CaseID"] == self.target_case and dispatch["round"] == 1:
            role = dispatch["reviewer"]
            for row in checks:
                if (row["check_id"] == SCENARIO_EXECUTABILITY and role == "tester"
                        and self.review_fault == "missing_requirement_ref"):
                    row.update(status="FAIL", reason="Синтетическое замечание о ходе сценария.", findings=[{
                        "code": "SCENARIO_WINDOW_INFEASIBLE", "severity": "blocking", "paths": row["evidence_paths"],
                        "reason": "Недостаточно времени на подтверждение полномочий.",
                    }])
                if row["check_id"] != AUTHORITY:
                    continue
                if role in self.reject:
                    row.update(status="FAIL", reason="Синтетическое замечание о мандате.", findings=[{
                        "code": "AUTHORITY_BLOCKER", "severity": "blocking", "paths": row["evidence_paths"],
                        "reason": "Отсутствует подтверждение полномочий.", "requirement_ref": AUTHORITY,
                    }])
                if role == "tester" and self.review_fault == "reported_code":
                    row.update(status="TECHNICAL_ERROR", reason="Синтетический код из ответа роли.",
                               protocol_error_code="REVIEW_DISPATCH_MISMATCH")
        return super().review_response(routing, payload, checks)


def _confirm_specialist_profile(client, participant_id, *, answer_suffix=""):
    acquaintance = f"/users/{participant_id}/acquaintance"
    initial = client.get(acquaintance).json()
    assert initial["readiness"]["status"] == "ready", initial["readiness"]
    assert initial["prepared_plan"] is None
    consent = client.post(acquaintance + "/consent", json={
        "version": initial["readiness"]["briefing"]["consent_version"],
    })
    assert consent.status_code == 200, consent.text
    answers = client.put(acquaintance + "/answers", json={"confirm": True, "answers": {
        "answer_1": "Сверяю рабочие предложения с требованиями и обсуждаю решения с коллегами." + answer_suffix,
        "answer_2": "Готовлю рекомендации, решение согласовывает руководитель.",
        "answer_3": "Использую карточки задач и материалы проверок.",
    }})
    assert answers.status_code == 200, answers.text
    resolved = client.post(acquaintance + "/resolve-profile")
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["late_readiness"]["status"] == "ready_to_prepare"
    return acquaintance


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
    program_version = "2.1" if review_options or controls == "2.1" else "2.0"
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
        controls = ControlledV06Gateway
    elif controls is None:
        controls = V04Gateway
    if isinstance(controls, tuple):
        gateway_factory, legacy_cycle = controls
    else:
        gateway_factory, legacy_cycle = controls, False
    gateway = gateway_factory()
    if review_options:
        faults = review_options.get("faults", {})
        wire = {"invalid_wire": b'{"choices":[', "empty_choices": b'{"choices":[]}'}.get(faults.get("tester_transport"))
        if wire is not None:
            from contextlib import nullcontext

            monkeypatch.setattr(deepseek_gateway.request, "urlopen",
                                lambda *_args, **_kwargs: nullcontext(SimpleNamespace(read=lambda: wire)))
        wire_gateway = DeepSeekGateway(api_keys=["synthetic-control"]) if wire is not None else None
        gateway = Pilot21ReviewGateway(**faults, wire_gateway=wire_gateway)
    if legacy_cycle or review_options.get("unmarked_cycle"):
        def build_legacy_manifest(**kwargs):
            if review_options.get("unmarked_cycle"):
                kwargs.pop("situation_review")
            manifest, _ = cycle_execution_manifest.build_manifest(**kwargs)
            if legacy_cycle:
                del manifest["dependencies"][cycle_execution_manifest.M5_PARTICIPANT_GROUNDING_DEPENDENCY]
            return manifest, cycle_execution_manifest.checksum(manifest)

        monkeypatch.setattr(m5_cycle_runtime, "build_manifest", build_legacy_manifest)
    from tests.context_case_review_fixture import context_reply

    chat = gateway.chat_with_trace

    def controlled_chat(messages, **options):
        if ":context-case:" in options["routing_key"]:
            return context_reply(messages, classify=lambda sources, stage: None)
        return chat(messages, **options)

    monkeypatch.setattr(gateway, "chat_with_trace", controlled_chat)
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
        with release_db() as connection:
            connected = assessment_programs.current_connection(connection, organization_id=org)
        assert (connected["program_code"], connected["program_version"]) == ("specialist_pilot", program_version)
        assert connected["program_status"] == "published" and connected["program_definition_id"] == published["program_id"]
        assigned = administrator.post(admin_path + "/assessment-assignments", json=assignment_payload)
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["items"][0]["status"] == "assigned", assigned.text
        assignment_id = assigned.json()["items"][0]["assignment_id"]
        with release_db() as connection:
            binding = connection.execute("""SELECT assessment_configuration_id FROM organization_assessment_source_bindings
                WHERE assignment_id=%s ORDER BY id DESC LIMIT 1""", (assignment_id,)).fetchone()
        assert binding["assessment_configuration_id"] == connected["assessment_configuration_id"]
        if "mode" in review_options:
            replay = administrator.post(admin_path + "/assessment-assignments", json=assignment_payload)
            assert replay.json() == assigned.json()
            altered = administrator.post(admin_path + "/assessment-assignments",
                                         json={**assignment_payload, "situation_review_mode": "standard"})
            assert altered.status_code == 409, altered.text

        internal_run = None
        if review_options.get("internal_run"):
            from Api import cycle_review_publication, cycle_review_store

            operator = SimpleNamespace(id=publisher, email=LOCAL_SUPERADMIN_EMAIL)
            documents = [
                {"name": "Организация", "text": "Синтетическое описание организации.", "boundary": None},
                {"name": "Должность", "text": "Готовит рекомендации по заявкам. <em>Текст источника</em>",
                 "boundary": "Получен первый раздел"},
            ]
            with release_db() as connection:
                internal_run = cycle_review_store.register(connection, operator, assignment_id=assignment_id,
                    documents=documents, release=cycle_review_store.app_release())
                if review_options.get("checkpoint_before_cycle"):
                    from Api import cycle_review_html_v1, cycle_review_html_v2

                    for template in (cycle_review_html_v1, cycle_review_html_v2):
                        with monkeypatch.context() as legacy:
                            legacy.setattr(cycle_review_publication, "cycle_review_html", template)
                            cycle_review_publication.checkpoint(
                                connection, operator, internal_run["run_no"], step="До знакомства",
                                reason=f"Проверка пересборки формы {template.VERSION}",
                            )
            internal_run = dict(internal_run, document_fixture=documents, actor=operator,
                                administrator_id=administrator_id)
        acquaintance = _confirm_specialist_profile(client, participant)

        operation_id = "v7-start-preparation"
        queued = client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": operation_id, "selected_skills": ["K1", "K2", "K3", "K4"],
        })
        assert queued.status_code == 202, queued.text
        worker = preparation.product_cycle_preparation_queue
        if review_options.get("stop_before_claim"):
            yield SimpleNamespace(
                client=client, administrator=administrator, worker=worker, assignment_id=assignment_id,
                participant_id=participant, admin_path=admin_path, assignment_payload=assignment_payload,
                operation_id=operation_id, internal_run=internal_run,
            )
            return
        job = worker._claim()
        assert job["operation_id"] == operation_id
        worker._process(job)
        operation = client.get(f"/users/assessment/cycles/preparation/{operation_id}")
        assert operation.status_code == 200, operation.text
        from Api.m7_cycle_planner import read_plan

        with release_db() as connection:
            saved = connection.execute("SELECT cycle_id FROM m5_cycles WHERE assignment_id=%s", (assignment_id,)).fetchone()
            cycle_id = str(saved["cycle_id"])
            before = read_cycle(connection, cycle_id)
            frozen_plan = read_plan(connection, cycle_id)["plan"]
        program = frozen_plan["pilot_plan_binding"]["program_ref"]
        assert (program["code"], program["version"], program["id"]) == (
            connected["program_code"], connected["program_version"], connected["program_definition_id"],
        )
        assert before["catalog_ref_json"]["version"] == published["catalog_version"]
        if review_options:
            assert before["catalog_ref_json"]["version"] == "1.4.5"
        pilot = SimpleNamespace(
            client=client, worker=worker, assignment_id=assignment_id, cycle_id=cycle_id, cycle_db_id=before["id"],
            participant_id=participant, gateway=gateway, publisher=publisher, organization_id=org,
            legacy_cycle=legacy_cycle, program_version=program_version, operation_id=operation_id,
            operation=operation.json(), internal_run=internal_run,
        )
        assert pilot.operation["status"] == review_options.get("first_status", "completed"), pilot.operation.get("error")
        if pilot.operation["status"] == "failed":
            yield pilot
            return
        roles = {call[0].split(":")[1] for call in gateway.calls}
        assert roles == {"generation", "tester", "challenger"}

        state = client.get(acquaintance).json()
        plan = state["prepared_plan"]
        readiness = plan["start_readiness"]
        assert cycle_id == plan["cycle_id"]
        assert state["assignment_id"] == assignment_id
        assert readiness["can_start"] is True and readiness["reasons"] == [], readiness
        assert readiness["plan_revision_id"] == plan["revision_id"]
        assert readiness["cycle_id"] == cycle_id
        assert readiness["pilot_admission"]["program_ref"]["version"] == program_version
        with release_db() as connection:
            assert before["started_at"] is None and before["consumed_seconds"] == 0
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
        pilot.first = first
        pilot.started_at = started_at
        pilot.start_request = request
        yield pilot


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
    "faults": {"reject": ("tester",)}, "unmarked_cycle": True, "first_status": "failed",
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
    "faults": {"tester_transport": "timeout"}, "unmarked_cycle": True, "first_status": "failed",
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
    "faults": {"reject": ("challenger",)}, "mode": "advisory", "broken_compiler": True, "first_status": "failed",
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
@pytest.mark.parametrize(("opened_specialist_pilot", "outcome", "wire"), [
    ({"mode": "advisory", "faults": {"tester_transport": "invalid_wire"}}, "invalid_json", '{"choices":['),
    ({"mode": "advisory", "faults": {"tester_transport": "empty_choices"}}, "invalid_envelope", '{"choices":[]}'),
], indirect=["opened_specialist_pilot"], ids=["damaged-json", "empty-choices"])
def test_advisory_first_saves_bad_tester_http_completion(release_db, opened_specialist_pilot, outcome, wire):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    with release_db() as connection:
        receipt = lookup(connection, reference("cycle", pilot.operation_id))[-1]["functional_preparation"]
    call = receipt["initial_reviews"]["tester"][0]["calls"][0]
    assert call["partial_response_content"] == wire
    assert call["provider"]["transport_attempts"][0]["outcome"] == outcome
    assert call["review_binding_matches"] is True
    assert receipt["role_statuses"] == {"tester": "INCOMPLETE", "challenger": "PASS"}
    assert receipt["decision"]["standard"]["reason"] == "PROVIDER_CALL_UNAVAILABLE"
    assert receipt["decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
    assert receipt["presented_version"]["assessment_situation_id"] == pilot.first["assessment_situation_id"]


@pytest.mark.integration
@pytest.mark.parametrize(("opened_specialist_pilot", "repair_responses", "presented"), [
    ({"mode": "advisory", "faults": {"reject": ("tester",), "repair": "{"}}, ["{", "{"], True),
    ({"mode": "advisory", "faults": {"reject": ("tester",), "repair": "timeout"}}, None, True),
    ({"mode": "advisory", "first_status": "failed",
      "faults": {"reject": ("tester",), "repair": "{", "invalid_material": True}}, ["{", "{"], False),
    ({"first_status": "failed", "faults": {"reject": ("tester",), "repair": "{", "invalid_material": True}},
     ["{", "{"], False),
    ({"mode": "advisory", "first_status": "failed",
      "faults": {"reject": ("tester",), "repair": "{}", "invalid_material": True}}, ["{}"], False),
    ({"first_status": "failed", "faults": {"reject": ("tester",), "repair": "{}", "invalid_material": True}},
     ["{}"], False),
], indirect=["opened_specialist_pilot"], ids=[
    "invalid-json", "repair-timeout", "original-material-blocked", "standard-material-blocked",
    "empty-repair-advisory-material-blocked", "empty-repair-standard-material-blocked",
])
def test_advisory_bad_repair_reuses_only_an_admissible_original(
    release_db, opened_specialist_pilot, repair_responses, presented,
):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    with release_db() as connection:
        receipt = lookup(connection, reference("cycle", pilot.operation_id))[-1]["functional_preparation"]
        context_reviews = connection.execute("""
            SELECT scope_json->'context_case_reviews' AS reviews FROM preparation_observations
            WHERE source='cycle' AND operation_id=%s AND scope_json ? 'context_case_reviews'
            ORDER BY id DESC LIMIT 1
        """, (pilot.operation_id,)).fetchone()["reviews"]
    repair = receipt["repair"]
    assert repair["original_candidate_checksum"] == receipt["candidate_checksum"] == receipt["decision"]["checked_version"]["checksum"]
    assert receipt["recheck"] is None and repair["original_role_results"] == receipt["role_results"]
    assert receipt["initial_reviews"]["tester"] and receipt["initial_reviews"]["challenger"]
    if repair_responses is not None:
        assert repair["outcome"] == "INVALID_REPAIR_RESPONSE"
        assert [call["response_content"] for call in repair["calls"]] == repair_responses
    else:
        assert repair["outcome"] == "REPAIR_CALL_UNAVAILABLE"
        assert repair["calls"][0]["call_error"] == "PROVIDER_CALL_UNAVAILABLE"
    checks = [event["receipt"] for event in context_reviews if "receipt" in event]
    assert [row["stage"] for row in checks] == ["selection", "materials"]
    assert checks[-1]["candidate_checksum"] == receipt["candidate_checksum"]
    selections = [event for event in context_reviews if "selected" in event]
    if presented:
        selection, = selections
        assert selection["selected"]["checksum"] == receipt["presented_version"]["candidate_checksum"]
        assert selection["selected"]["verified"] is True
        assert receipt["presented_version"]["candidate_checksum"] == receipt["candidate_checksum"]
        assert receipt["decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
    else:
        assert not selections
        assert receipt["decision"]["actual"] == {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
        assert {"stage": "validation", "code": "SPEC02_EXTRA_CLAIM"} in receipt["decision"]["server_failures"]
        assert any(row["code"] == "SPEC02_EXTRA_CLAIM" and row["path"] == "candidate_as/Материалы/M03/Текст"
                   and "81 %" in row["actual"] for row in receipt["deterministic_validation"]["checks"])
        assert receipt["presented_version"] is None


@pytest.mark.integration
@pytest.mark.parametrize(("opened_specialist_pilot", "advisory"), [
    ({"first_status": "failed",
      "faults": {"tester_transport": "timeout", "reject": ("challenger",), "repair": "changed"}}, False),
    ({"mode": "advisory",
      "faults": {"tester_transport": "timeout", "reject": ("challenger",), "repair": "changed"}}, True),
], indirect=["opened_specialist_pilot"], ids=["default-standard", "advisory"])
def test_standard_verdict_keeps_transport_priority_when_the_other_role_requests_repair(
    release_db, opened_specialist_pilot, advisory,
):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    with release_db() as connection:
        detail = lookup(connection, reference("cycle", pilot.operation_id))[-1]
    receipt = detail["functional_preparation"]
    assert receipt["initial_reviews"]["tester"][0]["calls"][0]["call_error"] == "PROVIDER_CALL_UNAVAILABLE"
    assert receipt["decision"]["standard"]["reason"] == "PROVIDER_CALL_UNAVAILABLE"
    assert receipt["decision"]["standard"]["admitted"] is False
    if advisory:
        assert receipt["repair"]["original_role_statuses"] == {"tester": "INCOMPLETE", "challenger": "FAIL"}
        assert receipt["repair"]["original_candidate_checksum"] != receipt["candidate_checksum"]
        assert receipt["role_statuses"] == {"tester": "PASS", "challenger": "PASS"}
        assert receipt["decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
    else:
        assert receipt["role_statuses"] == {"tester": "INCOMPLETE", "challenger": "FAIL"}
        assert receipt["repair"] is None and not any(":generation:repair:" in call[0] for call in pilot.gateway.calls)
        assert receipt["decision"]["rule"]["mode"] == "standard"
        assert detail["operation"]["error_code"] == "LlmGatewayError"
        assert pilot.operation["retry_allowed"] is True and receipt["presented_version"] is None


def _prepare_next_after_spec02(release_db, pilot, *, first_submitted=False):
    from tests.integration.test_m5_battery_scenario_db import submit
    from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish

    route_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
    first_as = pilot.first["assessment_situation_id"]
    if not first_submitted:
        submit(release_db, first_as, "Сопоставляю данные и формулирую рекомендацию.", {}, control="FINAL")
    with release_db() as connection:
        _resolve_interim_for_finish(connection, release_db, first_as, user_id=pilot.participant_id)
    response = pilot.client.post(route_path + "/finish-situation", json={"idempotency_key": "finish-spec02"})
    assert response.status_code == 200, response.text
    next_id = "next:" + first_as
    queued = pilot.client.post(route_path + "/next", json={
        "idempotency_key": next_id, "after_assessment_situation_id": first_as,
    })
    assert queued.status_code == 201, queued.text
    job = pilot.worker._claim()
    assert job["operation_id"] == next_id
    pilot.worker._process(job)
    operation = pilot.client.get(f"/users/assessment/cycles/preparation/{next_id}")
    assert operation.status_code == 200, operation.text
    return next_id, operation.json()


@pytest.mark.integration
@pytest.mark.parametrize(("opened_specialist_pilot", "admitted", "reason", "review_error"), [
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "review_fault": "reported_code"}},
     True, "ADVISORY_REVIEW", "REVIEW_DISPATCH_MISMATCH"),
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "review_fault": "mismatch"}},
     False, "SERVER_CHECK_FAILED", "REVIEW_DISPATCH_MISMATCH"),
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "review_fault": "missing_requirement_ref"}},
     True, "ADVISORY_REVIEW", "FINDING_BASIS_REQUIRED"),
    ({"faults": {"target_case": "CASE.SPEC.03", "review_fault": "missing_requirement_ref"}},
     False, "STANDARD_REVIEW_BLOCKED", "FINDING_BASIS_REQUIRED"),
], indirect=["opened_specialist_pilot"],
    ids=["code-from-tester", "gateway-dispatch-mismatch", "advisory-incomplete", "standard-incomplete"])
def test_next_review_errors_use_the_frozen_rule_and_gateway_receipt(
    release_db, opened_specialist_pilot, admitted, reason, review_error,
):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    next_id, status = _prepare_next_after_spec02(release_db, pilot)
    assert status["status"] == ("completed" if admitted else "failed"), status
    if admitted:
        runtime_path = f"/users/assessment/cycles/{pilot.cycle_id}/runtime"
        route_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
        ready = pilot.client.get(runtime_path).json()["next_presentation"]
        presented = pilot.client.post(route_path + "/present-next", json=ready)
        assert presented.status_code == 201, presented.text
    with release_db() as connection:
        receipt = lookup(connection, reference("cycle", next_id))[-1]["functional_preparation"]
    assert receipt["role_statuses"] == {"tester": "INCOMPLETE", "challenger": "PASS"}
    assert receipt["decision"]["standard"] == {"review_status": "INCOMPLETE", "admitted": False}
    assert receipt["decision"]["actual"] == {"admitted": admitted, "reason": reason}
    dispatch_mismatch = reason == "SERVER_CHECK_FAILED"
    assert receipt["decision"]["server_failures"] == (
        [{"stage": "review_dispatch", "code": "REVIEW_DISPATCH_MISMATCH"}] if dispatch_mismatch else []
    )
    if admitted:
        assert receipt["presented_version"]["assessment_situation_id"] == ready["assessment_situation_id"]
    else:
        assert receipt["presented_version"] is None
    batches = receipt["initial_reviews"]["tester"]
    errors = [(batch, item) for batch in batches for item in batch["protocol_errors"] if item["code"] == review_error]
    assert errors
    if review_error == "FINDING_BASIS_REQUIRED":
        batch, error = errors[0]
        assert error["check_id"] == SCENARIO_EXECUTABILITY and error["path"].endswith("/requirement_ref")
        raw = json.loads(batch["calls"][0]["response_content"])
        finding, = next(row["findings"] for row in raw["checks"] if row["check_id"] == SCENARIO_EXECUTABILITY)
        assert finding["code"] == "SCENARIO_WINDOW_INFEASIBLE" and "requirement_ref" not in finding
        assert batch["calls"][0]["review_binding_matches"] is True
    else:
        assert batches[0]["calls"][0]["review_binding_matches"] is not dispatch_mismatch


@pytest.mark.integration
@pytest.mark.parametrize(("opened_specialist_pilot", "repair_responses", "admitted"), [
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "{"}},
     ["{", "{"], True),
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "null"}},
     ["null"], True),
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "{}"}},
     ["{}"], True),
    ({"faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "{}"}}, ["{}"], False),
    ({"mode": "advisory",
      "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": WRAPPED_EMPTY_REPAIR}},
     [WRAPPED_EMPTY_REPAIR], True),
    ({"faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": WRAPPED_EMPTY_REPAIR}},
     [WRAPPED_EMPTY_REPAIR], False),
    ({"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",),
                                   "repair": '{"candidate_as":{"candidate_as":{}}}'}},
     ['{"candidate_as":{"candidate_as":{}}}'], True),
], indirect=["opened_specialist_pilot"], ids=[
    "damaged-json", "json-null", "empty-object", "empty-object-standard",
    "wrapped-empty", "wrapped-empty-standard", "nested-empty",
])
def test_next_repair_without_a_candidate_preserves_spec03(
    release_db, opened_specialist_pilot, repair_responses, admitted, record_property,
):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    next_id, status = _prepare_next_after_spec02(release_db, pilot)
    preparation_ref = reference("cycle", next_id)
    with release_db() as connection:
        receipt = lookup(connection, preparation_ref)[-1]["functional_preparation"]
    repair = receipt["repair"]
    original_checksum = repair["original_candidate_checksum"]
    record_property("preparation", preparation_ref)
    record_property("repair_responses", json.dumps(repair_responses))
    record_property("original_checksum", original_checksum)
    record_property("selected_checksum", receipt["candidate_checksum"])
    record_property("admission", receipt["decision"]["actual"]["reason"])
    assert status["status"] == ("completed" if admitted else "failed"), receipt["decision"]
    assert repair["outcome"] == "INVALID_REPAIR_RESPONSE"
    assert [call["response_content"] for call in repair["calls"]] == repair_responses
    assert receipt["recheck"] is None
    assert receipt["role_statuses"] == repair["original_role_statuses"] == {"tester": "FAIL", "challenger": "PASS"}
    assert receipt["role_results"] == repair["original_role_results"]
    assert receipt["initial_reviews"]["tester"] and receipt["initial_reviews"]["challenger"]
    assert receipt["deterministic_validation"] == repair["original_deterministic_validation"]
    assert receipt["deterministic_validation"]["status"] == "PASS"
    assert receipt["decision"]["standard"] == {"review_status": "FAIL", "admitted": False}
    assert receipt["decision"]["server_failures"] == []
    assert receipt["candidate_checksum"] == receipt["decision"]["checked_version"]["checksum"] == original_checksum
    assert receipt["presented_version"] is None

    if admitted:
        runtime_path = f"/users/assessment/cycles/{pilot.cycle_id}/runtime"
        route_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
        ready = pilot.client.get(runtime_path).json()["next_presentation"]
        presented = pilot.client.post(route_path + "/present-next", json=ready)
        assert presented.status_code == 201, presented.text
        with release_db() as connection:
            receipt = lookup(connection, preparation_ref)[-1]["functional_preparation"]
        assert receipt["decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
        assert receipt["presented_version"]["assessment_situation_id"] == ready["assessment_situation_id"]
        assert receipt["presented_version"]["candidate_checksum"] == original_checksum
        record_property("presented_checksum", receipt["presented_version"]["candidate_checksum"])
    else:
        assert receipt["decision"]["actual"] == {"admitted": False, "reason": "STANDARD_REVIEW_BLOCKED"}


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [
    {"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "changed"}},
    {"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "changed",
                                  "wrap_repair": True}},
    {"mode": "advisory", "faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": "changed",
                                  "wrap_repair": True, "remove_repair_materials": True}},
], indirect=True, ids=["direct", "wrapped", "wrapped-without-materials"])
def test_next_repair_with_new_spec03_is_checked(release_db, opened_specialist_pilot, record_property):
    from Api.preparation_observation import reference
    from scripts.preparation_diagnostics import lookup

    pilot = opened_specialist_pilot
    next_id, status = _prepare_next_after_spec02(release_db, pilot)
    preparation_ref = reference("cycle", next_id)
    with release_db() as connection:
        receipt = lookup(connection, preparation_ref)[-1]["functional_preparation"]
    repair = receipt["repair"]
    record_property("preparation", preparation_ref)
    record_property("original_checksum", repair["original_candidate_checksum"])
    record_property("selected_checksum", receipt["candidate_checksum"])
    record_property("admission", receipt["decision"]["actual"]["reason"])
    assert repair["original_role_statuses"] == {"tester": "FAIL", "challenger": "PASS"}
    assert receipt["candidate_checksum"] != repair["original_candidate_checksum"]
    assert receipt["decision"]["checked_version"]["checksum"] == receipt["candidate_checksum"]
    assert receipt["presented_version"] is None

    raw = json.loads(repair["calls"][0]["response_content"])
    candidate = raw["candidate_as"] if pilot.gateway.wrap_repair else raw
    assert candidate["Название"].endswith(" · уточнённая редакция")
    if pilot.gateway.remove_repair_materials:
        assert candidate["Материалы"] == []
        assert status["status"] == "failed"
        assert repair["outcome"] == "FAIL"
        assert receipt["decision"]["actual"] == {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
        assert {"stage": "validation", "code": "battery_namespace"} in receipt["decision"]["server_failures"]
    else:
        assert status["status"] == "completed"
        assert repair["outcome"] == "PASS"
        assert receipt["role_statuses"] == {"tester": "PASS", "challenger": "PASS"}
        assert receipt["recheck"]["tester"] and receipt["recheck"]["challenger"]
        assert receipt["decision"]["actual"] == {"admitted": True, "reason": "STANDARD_RULE_PASSED"}
        runtime_path = f"/users/assessment/cycles/{pilot.cycle_id}/runtime"
        route_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
        ready = pilot.client.get(runtime_path).json()["next_presentation"]
        presented = pilot.client.post(route_path + "/present-next", json=ready)
        assert presented.status_code == 201, presented.text
        with release_db() as connection:
            presented_version = lookup(connection, preparation_ref)[-1]["functional_preparation"]["presented_version"]
        assert presented_version["candidate_checksum"] == receipt["candidate_checksum"]
        assert presented_version["assessment_situation_id"] == ready["assessment_situation_id"]
        record_property("presented_checksum", presented_version["candidate_checksum"])


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [
    {"faults": {"reject": ("tester",)}, "mode": "advisory"},
    {"faults": {"target_case": "CASE.SPEC.03", "reject": ("tester",), "repair": WRAPPED_EMPTY_REPAIR},
     "mode": "advisory"},
], indirect=True, ids=["advisory", "wrapped-empty-repair"])
def test_advisory_cycle_resumes_and_preserves_the_original_finding_after_report(
    release_db, opened_specialist_pilot, record_property,
):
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
    assert initial["decision"]["rule"] == frozen_rule
    assert initial["presented_version"]["assessment_situation_id"] == first_as
    expected_cases = [
        ("CASE.SPEC.02", "v0.9-pilot.1"), ("CASE.SPEC.03", "v0.6-pilot.1"),
        ("CASE.SPEC.04", "v0.8-pilot.1"), ("CASE.SPEC.07", "v0.7-pilot.1"),
        ("CASE.SPEC.05", "v0.7-pilot.1"), ("CASE.SPEC.01", "v0.8-pilot.1"),
        ("CASE.SPEC.06", "v0.6-pilot.1"), ("CASE.SPEC.08", "v0.7-pilot.1"),
    ]
    assert [(row["case_id"], row["case_version"]) for row in route] == expected_cases
    disputed_case = pilot.gateway.target_case
    disputed = (first_ref, initial) if disputed_case == expected_cases[0][0] else None
    assert pilot.client.get(runtime_path).json()["current_situation"] == pilot.first

    presence = pilot.client.post(route_path + "/presence", json={
        "client_id": str(uuid4()), "expected_assessment_situation_id": first_as,
    })
    assert presence.status_code == 200, presence.text
    with release_db() as connection:
        connection.execute("""UPDATE m5_cycle_time_intervals SET started_at=started_at-INTERVAL '3 minutes'
            WHERE cycle_db_id=%s AND interval_type='collecting' AND ended_at IS NULL""", (pilot.cycle_db_id,))
        connection.execute("""UPDATE m7_return_presence_clients
            SET last_seen_at=last_seen_at-INTERVAL '3 minutes', lease_expires_at=lease_expires_at-INTERVAL '3 minutes'
            WHERE cycle_db_id=%s""", (pilot.cycle_db_id,))
    returning = pilot.client.get(route_path + "/return-state")
    assert returning.status_code == 200 and returning.json()["allowed_action"] == "continue_current", returning.text
    continued = pilot.client.post(route_path + "/return-continue", json={
        "position_no": 1, "idempotency_key": "advisory-resume-first", "expected_state": "active",
        "expected_assessment_situation_id": first_as,
    })
    assert continued.status_code == 200 and continued.json()["assessment_situation_id"] == first_as, continued.text
    assert continued.json()["branch"] == "continued_current"

    for position, (case_id, _) in enumerate(expected_cases, start=1):
        events, _ = submit(release_db, situation,
                           "Сопоставляю данные, предлагаю рабочий шаг и оговариваю предел проверки.",
                           {}, control="STOP" if case_id == "CASE.SPEC.03" else "FINAL")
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
        next_ref = reference("cycle", next_id)
        with release_db() as connection:
            waiting = lookup(connection, next_ref)[-1]["functional_preparation"]
        assert waiting["presented_version"] is None
        assert waiting["decision"]["rule"] == frozen_rule
        presented = pilot.client.post(route_path + "/present-next", json=ready)
        assert presented.status_code == 201, presented.text
        situation = ready["assessment_situation_id"]
        assert pilot.client.get(runtime_path).json()["current_situation"]["assessment_situation_id"] == situation
        with release_db() as connection:
            resumed = lookup(connection, next_ref)[-1]["functional_preparation"]
        assert resumed["presented_version"]["assessment_situation_id"] == situation
        assert resumed["presented_version"]["candidate_checksum"] == waiting["candidate_checksum"]
        if expected_cases[position][0] == disputed_case:
            disputed = (next_ref, resumed)

    assert disputed is not None
    disputed_ref, disputed_receipt = disputed
    assert disputed_receipt["role_statuses"] == {"tester": "FAIL", "challenger": "PASS"}
    assert disputed_receipt["decision"]["standard"] == {"review_status": "FAIL", "admitted": False}
    assert disputed_receipt["decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
    if pilot.gateway.repair == WRAPPED_EMPTY_REPAIR:
        repair = disputed_receipt["repair"]
        assert repair["outcome"] == "INVALID_REPAIR_RESPONSE"
        assert [call["response_content"] for call in repair["calls"]] == [WRAPPED_EMPTY_REPAIR]
        assert repair["original_candidate_checksum"] == disputed_receipt["presented_version"]["candidate_checksum"]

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
        assert lookup(connection, disputed_ref)[-1]["functional_preparation"] == disputed_receipt
        presented_route = connection.execute("""SELECT d.selected_case_id, d.selected_case_version
            FROM m7_route_decisions d JOIN m7_route_assignments a ON a.decision_id=d.id
            WHERE d.cycle_db_id=%s AND a.presented_at IS NOT NULL ORDER BY a.presented_at, d.created_at""",
            (pilot.cycle_db_id,)).fetchall()
    assert [(row["selected_case_id"], row["selected_case_version"]) for row in presented_route] == expected_cases
    record_property("program", "specialist_pilot@2.1")
    record_property("cycle_id", cycle_id)
    record_property("first_preparation_reference", first_ref)
    record_property("disputed_preparation_reference", disputed_ref)
    record_property("disputed_presented_checksum", disputed_receipt["presented_version"]["candidate_checksum"])
    record_property("catalog_version", cycle["catalog_ref_json"]["version"])
    record_property("presented_route", json.dumps(
        [{"position": index, **row} for index, row in enumerate(presented_route, start=1)], ensure_ascii=False,
    ))
    record_property("radar_competencies", len(c67["competencies"]))
    record_property("radar_scored_skills", sum(skill["score"] is not None for skill in c67["skills"]))
    record_property("pdf_bytes", len(pdf.content))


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


def _fail_and_retry_first_turn(release_db, pilot):
    from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
    from Api.m5_scenario_runtime import submit_turn_detached
    from tests.integration.test_m5_battery_scenario_db import TurnGateway

    class InvalidFirstResponse(TurnGateway):
        def chat(self, messages, **kwargs):
            if not self.failed:
                self.failed = True
                return "{"
            return super().chat(messages, **kwargs)

    first_as = pilot.first["assessment_situation_id"]
    with release_db() as connection:
        operations = connection.execute(
            "SELECT execution_payload_json->'ai_operations' AS operations FROM m5_assessment_situations"
            " WHERE assessment_situation_id=%s", (first_as,),
        ).fetchone()["operations"]
    gateway = InvalidFirstResponse({}, control="FINAL")
    gateway.failed = False
    request_id, turn_id = str(uuid4()), str(uuid4())
    args = {
        "assessment_situation_id": first_as, "request_id": request_id, "turn_id": turn_id,
        "content": "Сопоставляю данные и формулирую рекомендацию.", "connection_factory": release_db,
        "semantic_adapter": DeepSeekSemanticAdapter(gateway, operation=operations["semantic_decision"]),
        "character_adapter": DeepSeekCharacterAdapter(gateway, operation=operations["character_response"]),
    }
    with pytest.raises(ValueError, match="SEMANTIC_OUTPUT_INVALID"):
        submit_turn_detached(**args)
    result = submit_turn_detached(**args)
    assert any(event["event_type"] == "scenario_completed" for event in result["events"])
    with release_db() as connection:
        attempt = connection.execute(
            "SELECT status,attempt_no,attempt_token FROM m5_turn_operations WHERE request_id=%s", (request_id,),
        ).fetchone()
        assert attempt["status"] == "applied" and attempt["attempt_no"] == 2
    return request_id, turn_id, str(attempt["attempt_token"])


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [{"internal_run": True, "mode": "advisory"}], indirect=True)
def test_p4k11_marked_turn_attempts_match_the_saved_c45(release_db, opened_specialist_pilot):
    from Api import cycle_review_store, m10_input_resolver, m5_scenario_runtime
    from Api.m5_case_runtime import checksum

    pilot = opened_specialist_pilot
    run_no = pilot.internal_run["run_no"]
    situation = pilot.first["assessment_situation_id"]
    request_id, turn_id, retry_token = _fail_and_retry_first_turn(release_db, pilot)

    with release_db() as connection:
        handoff = m5_scenario_runtime.build_c45(connection, situation, mode="interim")
        handoff_id = str(handoff["handoff_id"])
        as_db_id, material = m10_input_resolver.resolve(connection, handoff_id)
        snapshot = connection.execute(
            "SELECT assessment_situation_id,cycle_db_id,snapshot_json,snapshot_checksum"
            " FROM m5_assessment_situations WHERE id=%s", (as_db_id,),
        ).fetchone()
        assert snapshot["cycle_db_id"] == pilot.cycle_db_id
        assert str(snapshot["assessment_situation_id"]) == material["as_id"] == situation
        assert checksum(snapshot["snapshot_json"]) == snapshot["snapshot_checksum"]
        assert material["as_snapshot_ref"]["checksum"] == snapshot["snapshot_checksum"]
        assert material["cycle_id"] == pilot.cycle_id
        saved = m5_scenario_runtime.trace(connection, situation)
        turn, = [item for item in saved["turns"] if item["request_id"] == request_id]
        assert str(turn["turn_id"]) == turn_id
        assert turn["speaker_type"] == turn["speaker_id"] == "assessee"
        handed_turn, = [item for item in material["turns"] if item["turn_id"] == turn_id]
        assert (handed_turn["sequence_no"], handed_turn["content"]) == (turn["sequence_no"], turn["content_text"])
        completed, = [item for item in saved["events"] if item["event_key"] == f"transition:turn:{turn_id}"]
        event_id = str(completed["event_id"])
        assert completed["event_type"] == "scenario_completed"
        assert completed["sequence_no"] == handoff["boundary_sequence"] > turn["sequence_no"]
        assert event_id in handoff["envelope_json"]["boundary"]["event_ids"]

        outcomes = [event for event in cycle_review_store.read_events(connection, run_no)
                    if event["kind"] == "dialogue_attempt_outcome" and event["scope"]["operation_id"] == request_id]
        failed, applied = outcomes
        for item, number, status in zip(outcomes, (1, 2), ("failed", "applied"), strict=True):
            scope = item["scope"]
            assert (scope["cycle_id"], scope["assessment_situation_id"], scope["snapshot_checksum"], scope["turn_id"]) == (
                pilot.cycle_id, situation, snapshot["snapshot_checksum"], turn_id,
            )
            assert scope["operation_attempt"] == number
            assert (item["body"]["status"], item["body"]["sequence_no"]) == (status, turn["sequence_no"])
        assert failed["id"] < applied["id"] and failed["body"]["code"] == "SEMANTIC_OUTPUT_INVALID"
        assert applied["scope"]["attempt_token"] == retry_token
        assert applied["scope"]["previous_attempt_token"] == failed["scope"]["attempt_token"] != retry_token

        # A journal reference with a correct scope still has to resolve to an applied event.
        journal_only = "p4k11-journal-only"
        reference = {
            "schema_version": 1, "kind": "assessment", "cycle_id": pilot.cycle_id, "as_id": situation,
            "as_version": snapshot["snapshot_checksum"], "material": None, "turn_id": turn_id,
            "event": {"key": journal_only, "sequence_no": turn["sequence_no"] + 1},
            "actor": {"kind": "participant", "id": "assessee"}, "recipients": [],
            "proposal": None, "attempt": {"id": retry_token, "number": 2},
            "result": {"status": "applied", "code": "SYNTHETIC_CONTROL"},
        }
        control_id = cycle_review_store.append(
            connection, run_no, "dialogue_reference_control", {**applied["scope"], "reference": reference}, {},
        )

    with release_db() as connection:
        journal = cycle_review_store.read_events(connection, run_no)
        assert [item["scope"]["reference"] for item in journal if item["id"] == control_id] == [reference]
        reread = m5_scenario_runtime.build_c45(connection, situation, mode="interim")
        assert reread == handoff
        assert m10_input_resolver.resolve(connection, handoff_id) == (as_db_id, material)
        assert journal_only not in [item["event_key"] for item in m5_scenario_runtime.trace(connection, situation)["events"]]

    print("P4K11_TASK02_RECEIPT " + json.dumps({
        "run_no": run_no, "cycle_id": pilot.cycle_id, "assessment_situation_id": situation,
        "snapshot_checksum": snapshot["snapshot_checksum"], "request_id": request_id, "turn_id": turn_id,
        "turn_sequence_no": turn["sequence_no"], "actor": turn["speaker_id"],
        "attempts": [{"journal_id": item["id"], "number": item["scope"]["operation_attempt"],
                      "status": item["body"]["status"], "code": item["body"]["code"]}
                     for item in outcomes],
        "event": {"id": event_id, "key": completed["event_key"], "sequence_no": completed["sequence_no"],
                  "type": completed["event_type"]},
        "c45": {"id": handoff_id, "mode": "interim", "checksum": handoff["envelope_checksum"],
                "boundary_sequence": handoff["boundary_sequence"]},
        "negative_control": {"journal_id": control_id, "event_key": journal_only, "saved_event_count": 0},
        "reread": "same C45 and normalized M6 input",
    }))


@pytest.mark.integration
@pytest.mark.parametrize(("opened_specialist_pilot", "advisory"), [
    ({"internal_run": True, "checkpoint_before_cycle": True, "mode": "advisory",
      "faults": {"target_case": "CASE.SPEC.03", "review_fault": "missing_requirement_ref"}}, True),
    ({"internal_run": True, "faults": {"target_case": "CASE.SPEC.03",
      "review_fault": "missing_requirement_ref"}}, False),
], indirect=["opened_specialist_pilot"], ids=["advisory-completed", "standard-stopped"])
def test_internal_cycle_review_uses_the_same_preparation_and_m8_revision(
    release_db, opened_specialist_pilot, advisory, tmp_path, monkeypatch,
):
    import os
    import subprocess
    import sys

    from Api import cycle_review_publication as publication, cycle_review_store as store, web_session_service as sessions
    from Api.m7_cycle_planner import read_plan
    from Api.preparation_observation import reference
    from tests.integration.test_m5_battery_scenario_db import submit
    from tests.integration.test_m10_product_path_db import _drain_product_pipeline, _resolve_interim_for_finish

    pilot = opened_specialist_pilot
    run_no, actor = pilot.internal_run["run_no"], pilot.internal_run["actor"]
    with release_db() as connection:
        plan = read_plan(connection, pilot.cycle_id)["plan"]
        recorded = store.read_events(connection, run_no)
        assert any(e["kind"] == "acquaintance" for e in recorded)
        assert any(e["kind"] == "request_prepared" and e["scope"]["role"] == "generator" for e in recorded)
        if advisory:
            for legacy_version in (1, 2):
                partial = publication.export(connection, actor, run_no, version=legacy_version)
                assert "ещё не создан" in bytes(partial["html"]).decode()
                assert partial["template_version"] == str(legacy_version)
                rebuilt_partial = publication.rebuild(connection, actor, run_no, version=legacy_version)
                assert rebuilt_partial["html"] == partial["html"]
        with pytest.raises(PermissionError):
            publication.export(connection, None, run_no)
        with pytest.raises(PermissionError):
            publication.export(connection, SimpleNamespace(id=pilot.internal_run["administrator_id"],
                               email="v7-org-admin@example.test"), run_no)
        with pytest.raises(PermissionError):
            publication.export(connection, SimpleNamespace(id=pilot.participant_id, email=LOCAL_SUPERADMIN_EMAIL), run_no)

    if advisory:
        failed_request, failed_turn, retry_token = _fail_and_retry_first_turn(release_db, pilot)
    next_id, result = _prepare_next_after_spec02(release_db, pilot, first_submitted=advisory)
    assert result["status"] == ("completed" if advisory else "failed")
    disputed_reference = reference("cycle", next_id)
    runtime_path = f"/users/assessment/cycles/{pilot.cycle_id}/runtime"
    route_path = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
    participant = None
    if advisory:
        from Api import m8_descriptive_report
        from Api.llm.contracts import LlmResponse

        validate_m8 = m8_descriptive_report._validated_response

        def with_receipt(gateway, **kwargs):
            class RecordedM8Transport:
                def chat_with_trace(self, messages, *, routing_key, **options):
                    content = ('{"summary":null,"claims":[]}' if kwargs["schema"] is not None
                               and routing_key.startswith("m8-description:") and not routing_key.endswith(":technical-correction")
                               else gateway.chat(messages, routing_key=routing_key, **options))
                    return LlmResponse(content, {"request_id": routing_key},
                                       {"model": "controlled-m8", "messages": messages})

            return validate_m8(RecordedM8Transport(), **kwargs)

        monkeypatch.setattr(m8_descriptive_report, "_validated_response", with_receipt)
        for index, entry in enumerate(plan["route"][1:], 2):
            ready = pilot.client.get(runtime_path).json()["next_presentation"]
            presented = pilot.client.post(route_path + "/present-next", json=ready)
            assert presented.status_code == 201, presented.text
            situation = ready["assessment_situation_id"]
            events, _ = submit(release_db, situation,
                               "Сопоставляю данные, предлагаю рабочий шаг и оговариваю предел проверки.",
                               {}, control="STOP" if entry["case_id"] == "CASE.SPEC.03" else "FINAL")
            assert any(event["event_type"] == "scenario_completed" for event in events)
            with release_db() as connection:
                _resolve_interim_for_finish(connection, release_db, situation, user_id=pilot.participant_id)
            finished = pilot.client.post(route_path + "/finish-situation",
                                         json={"idempotency_key": f"internal-review-finish:{index}"})
            assert finished.status_code == 200, finished.text
            if index < len(plan["route"]):
                operation = "next:" + situation
                queued = pilot.client.post(route_path + "/next", json={
                    "idempotency_key": operation, "after_assessment_situation_id": situation,
                })
                assert queued.status_code == 201, queued.text
                job = pilot.worker._claim()
                assert job["operation_id"] == operation
                pilot.worker._process(job)
        _drain_product_pipeline(release_db)
        participant = pilot.client.get(f"/users/assessment/m8/cycles/{pilot.cycle_id}/reports/latest")
        assert participant.status_code == 200, participant.text
        c67 = participant.json()["c67"]
        pdf = pilot.client.get(f"/users/assessment/m8/reports/{c67['report_id']}/pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        assert run_no.encode() not in pdf.content

    assert publication.publish_pending(release_db) == (2 if advisory else 1)

    idle_connections = []

    def idle_factory():
        idle_connections.append(True)
        return release_db()

    assert publication.publish_pending(idle_factory) == 0
    assert len(idle_connections) == 1
    with release_db() as connection:
        saved = publication.export(connection, actor, run_no)
        history = publication.history(connection, actor, run_no)
        saved_events = store.read_events(connection, run_no)
        versions = [row["version"] for row in history["versions"]]
        assert versions == ([1, 2, 3, 4] if advisory else [1])
        assert saved["template_version"] == "3"
        if advisory:
            stopped_version = versions[-2]
            stopped = publication.export(connection, actor, run_no, version=stopped_version)
            stop_snapshot = connection.execute("""
                SELECT c.body FROM internal_cycle_review_files f JOIN internal_cycle_review_content c
                  ON c.run_no=f.run_no AND c.sha256=f.snapshot_sha256
                WHERE f.run_no=%s AND f.version=%s
            """, (run_no, stopped_version)).fetchone()
            snapshot = json.loads(store.unpack(stop_snapshot["body"]))
            state = snapshot["state"]
            assert state["status"] == "stopped" and state["reason"] == "SEMANTIC_OUTPUT_INVALID"
            assert state["operation_id"] == failed_request and state["turn_id"] == failed_turn
            assert state["operation_attempt"] == 1 and state["attempt_token"] != retry_token
            assert "late_source_read" not in state and snapshot["report"] is None
            assert [e["scope"]["operation_attempt"] for e in snapshot["events"]
                    if e["scope"].get("operation_id") == failed_request and e["kind"] == "dialogue_input"] == [1]
            assert state["reason"].encode() in stopped["html"]
            assert failed_request.encode() in stopped["html"]
            rebuilt_stop = publication.rebuild(connection, actor, run_no, version=stopped_version)
            assert rebuilt_stop["html"] == stopped["html"]
            assert stopped["html_sha256"] == store.digest(stopped["html"])
        assert history["cycle_id"] == pilot.cycle_id or str(history["cycle_id"]) == pilot.cycle_id
        for role in ("generator", "tester", "challenger"):
            messages = store.messages_for(connection, run_no, saved_events)
            request = next(event for event in saved_events if event["kind"] == "request_prepared"
                           and event["scope"]["operation_id"] == next_id and event["scope"]["role"] == role)
            fixture = next(sent for key, sent, _ in pilot.gateway.calls if key == request["scope"]["request_key"])
            assert [{**{k: v for k, v in ref.items() if k != "content_sha256"},
                     "content": messages[ref["content_sha256"]]} for ref in request["scope"]["messages"]] == fixture
            assert next(event for event in saved_events if event["kind"] == "provider_result"
                        and event["scope"]["attempt_id"] == request["id"])["body"]["response_content"]
        from Api.cycle_review_html import _model_calls, _verified_messages
        calls = _model_calls({"events": saved_events})
        proof = [item for item in calls if item[0]["scope"]["role"] == "context_review"]
        assert len(proof) == (16 if advisory else 4)
        assert all(any(v.get("kind") == "context_review" for v in validations) for _, _, validations in proof)
        fit_calls = [validations for event, _, validations in calls if event["scope"]["role"] == "profile_fit"]
        assert len(fit_calls) == 1
        assert any(v.get("kind") == "profile_fit" and v["status"] == "accepted" for v in fit_calls[0])
        if advisory:
            outcomes = [event for event in saved_events if event["kind"] == "dialogue_attempt_outcome"
                        and event["scope"].get("operation_id") == failed_request]
            assert [event["scope"]["operation_attempt"] for event in outcomes] == [1, 2]
            stopped_attempt, resumed_attempt = outcomes
            assert stopped_attempt["body"]["status"] == "failed"
            assert stopped_attempt["body"]["code"] == "SEMANTIC_OUTPUT_INVALID"
            assert resumed_attempt["body"]["status"] == "applied"
            assert resumed_attempt["scope"]["attempt_token"] == retry_token
            semantic_calls = [item for item in calls if item[0]["scope"].get("operation_id") == failed_request
                              and item[0]["scope"]["role"] == "m5-semantic"]
            rejected, applied = semantic_calls
            assert [item[0]["scope"]["operation_attempt"] for item in semantic_calls] == [1, 2]
            assert applied[0]["scope"]["previous_attempt_token"] == rejected[0]["scope"]["attempt_token"]
            assert any(row["kind"] == "dialogue_decision" and row["status"] == "rejected"
                       and row["code"] == "SEMANTIC_OUTPUT_INVALID" for row in rejected[2])
            assert any(row["kind"] == "dialogue_decision" and row["status"] == "accepted" for row in applied[2])
            indicator_receipts = [row for _, _, validations in calls for row in validations
                                  if row.get("kind") == "indicator_assessment" and row.get("status") == "stored"]
            assert [sum(row["mode"] == mode for row in indicator_receipts) for mode in ("interim", "final")] == [8, 8]
            assert all(row["assessment_revision_id"] and row["c54_revision_id"] for row in indicator_receipts)
            first, corrected = [item for item in calls if item[0]["scope"]["role"] == "m8-description"]
            assert corrected[0]["scope"]["call_attempt"] == 2
            assert corrected[0]["scope"]["retry_of_attempt_id"] == first[0]["id"]
            assert first[2][0]["status"] == "rejected"
            assert first[2][0]["code"] == "M8_DESCRIPTION_SUMMARY_INVALID"
            assert any(row["status"] == "accepted" for row in corrected[2])
            assert _verified_messages(corrected[1])
            assert any(item[0]["scope"]["phase"] == "evidence" and _verified_messages(item[1]) is None
                       for item in calls)
        built = publication.rebuild(connection, actor, run_no, version=saved["version"])
        assert bytes(built["html"]) == bytes(saved["html"])
    html = bytes(saved["html"]).decode()
    for expected in ("Оценка целиком", "Ситуация и диалог", "Обмен при подготовке", "Что отправлено",
                     "Что вернулось дословно", "Tester", "Challenger", "SCENARIO_WINDOW_INFEASIBLE",
                     "FINDING_BASIS_REQUIRED", "INCOMPLETE", disputed_reference, "CASE.SPEC.03",
                     "&lt;em&gt;Текст источника&lt;/em&gt;"):
        if expected not in html:
            pytest.fail(f"В отчёте отсутствует {expected}", pytrace=False)
    if advisory:
        assert history["state"]["status"] == "completed"
        required = ("ADVISORY_REVIEW", "Исходная реплика</a>", c67["report_id"],
                    participant.json()["results_revision_id"], "SEMANTIC_OUTPUT_INVALID",
                    "M8_DESCRIPTION_SUMMARY_INVALID")
        missing = [value for value in required if value not in html]
        assert not missing, missing
        assert all(text not in participant.text for text in (run_no, "request_prepared", "SCENARIO_WINDOW_INFEASIBLE"))
    else:
        assert history["state"]["status"] == "stopped"
        required = ("STANDARD_REVIEW_BLOCKED", "Участнику не предъявлена")
        missing = [value for value in required if value not in html]
        assert not missing, missing

    cli_path = tmp_path / "export.html"
    token = sessions.web_session_service.create_session(actor.id)
    with release_db() as connection:
        parameters = connection.info.get_parameters()
        password = connection.info.password
    cli_environment = {**os.environ, "AGENT4K_INTERNAL_RUN_SESSION": token, "SUPERADMIN_EMAILS": LOCAL_SUPERADMIN_EMAIL}
    cli_environment.update({destination: parameters[source] for source, destination in
        (("host", "DB_HOST"), ("port", "DB_PORT"), ("dbname", "DB_NAME"), ("user", "DB_USER")) if source in parameters})
    if password:
        cli_environment["DB_PASSWORD"] = password
    command = [sys.executable, str(ROOT / "scripts/cycle_review.py"), "export", run_no, "--output", str(cli_path)]
    process = subprocess.run(command, env=cli_environment, text=True, capture_output=True, timeout=40)
    assert process.returncode == 0, process.stderr
    cli_result = json.loads(process.stdout)
    assert cli_result["html_sha256"] == saved["html_sha256"]
    assert cli_path.read_bytes() == bytes(saved["html"])
    assert cli_path.stat().st_mode & 0o777 == 0o600
    if advisory:
        cli_stopped = tmp_path / "export-stopped.html"
        stopped_command = command[:-2] + ["--version", str(stopped_version), "--output", str(cli_stopped)]
        reexport = subprocess.run(stopped_command, env=cli_environment, text=True, capture_output=True, timeout=40)
        assert reexport.returncode == 0, reexport.stderr
        assert json.loads(reexport.stdout)["html_sha256"] == stopped["html_sha256"]
        assert cli_stopped.read_bytes() == stopped["html"]
    if artifact_dir := os.getenv("P4K_INTERNAL_RUN_ACCEPTANCE_DIR"):
        folder = ROOT.parent / artifact_dir
        folder.mkdir(parents=True, exist_ok=True)
        mode = "advisory" if advisory else "standard"
        (folder / f"{mode}.html").write_bytes(cli_path.read_bytes())
        version_info = {"run_no": run_no, "cycle_id": pilot.cycle_id, "assignment_id": pilot.assignment_id,
                        "disputed_preparation": disputed_reference, "catalog": "specialist-pilot@1.4.5",
                        "program": "specialist_pilot@2.1", "release": store.app_release(),
                        "file_version": saved["version"], "template_version": saved["template_version"],
                        "sha256": saved["html_sha256"],
                        "passport_versions": [(item["case_id"], item["case_version"]) for item in plan["route"]],
                        "fixture": "synthetic", "state": history["state"]}
        (folder / f"{mode}.json").write_text(json.dumps(version_info, ensure_ascii=False, default=str, indent=2))
        if advisory:
            proof_dir = folder / "Остановка и продолжение"
            proof_dir.mkdir(exist_ok=True)
            (proof_dir / "advisory-stopped.html").write_bytes(cli_stopped.read_bytes())
            proof = {
                "run_no": run_no, "cycle_id": pilot.cycle_id, "assignment_id": pilot.assignment_id,
                "case_id": plan["route"][0]["case_id"], "case_version": plan["route"][0]["case_version"],
                "file_version": stopped["version"], "sha256": stopped["html_sha256"],
                "template_version": stopped["template_version"], "state": state,
                "retry": {"request_id": failed_request, "turn_id": failed_turn, "attempt": 2,
                          "attempt_token": retry_token, "status": "applied"},
                "completed_version": saved["version"], "completed_sha256": saved["html_sha256"],
                "rebuilt_matches": rebuilt_stop["html"] == stopped["html"],
                "reexport_matches": cli_stopped.read_bytes() == stopped["html"], "fixture": "synthetic",
            }
            (proof_dir / "advisory-stopped.json").write_text(
                json.dumps(proof, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )


@pytest.mark.integration
@pytest.mark.parametrize(("opened_specialist_pilot", "old_state"), [
    ({"mode": "advisory", "internal_run": True, "stop_before_claim": True}, "queued"),
    ({"mode": "advisory", "internal_run": True, "stop_before_claim": True}, "running"),
    ({"mode": "advisory", "stop_before_claim": True}, "queued"),
], indirect=["opened_specialist_pilot"], ids=["marked-queued", "marked-running", "unmarked-queued"])
def test_internal_cycle_review_replaced_assignment_publishes_only_old_run(release_db, opened_specialist_pilot, old_state):
    import os

    from Api import cycle_review_publication as publication, cycle_review_store as store
    from Api.product_cycle_preparation_queue import ASSIGNMENT_SCOPE_CHANGED

    pilot = opened_specialist_pilot
    old_operation = pilot.operation_id
    old_path = f"/users/assessment/cycles/preparation/{old_operation}"
    old_job = pilot.worker._claim() if old_state == "running" else None
    if old_job:
        assert old_job["operation_id"] == old_operation
    assert pilot.client.get(old_path).json()["status"] == old_state
    cancelled = pilot.administrator.post(
        f"{pilot.admin_path}/assessment-assignments/{pilot.assignment_id}/cancel",
        json={"operation_id": "cancel-first-specialist-assignment"},
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "revoked", cancelled.text
    assigned = pilot.administrator.post(pilot.admin_path + "/assessment-assignments", json={
        **pilot.assignment_payload, "operation_id": "assign-replacement-specialist",
    })
    assert assigned.status_code == 200, assigned.text
    replacement = assigned.json()["items"][0]
    assert replacement["status"] == "assigned" and replacement["assignment_id"] != pilot.assignment_id
    successor_marker = "Данные нового назначения в старый отчёт не входят."
    acquaintance = _confirm_specialist_profile(pilot.client, pilot.participant_id, answer_suffix=" " + successor_marker)
    new_operation = "prepare-replacement-specialist"
    requested = pilot.client.post("/users/assessment/cycles/prepare", json={
        "idempotency_key": new_operation, "selected_skills": ["K1", "K2", "K3", "K4"],
    })
    assert requested.status_code == 202, requested.text
    stopped = pilot.client.get(old_path)
    assert stopped.status_code == 409 and stopped.json()["detail"] == "W02_PREPARATION_ASSIGNMENT_SCOPE_MISMATCH"
    assert pilot.client.get(f"/users/assessment/cycles/preparation/{new_operation}").json()["status"] == "queued"
    with release_db() as connection:
        old = connection.execute("""SELECT status,error_code,error_message,attempts
            FROM product_cycle_preparation_operations WHERE operation_id=%s""", (old_operation,)).fetchone()
        assert old == {"status": "failed", "error_code": ASSIGNMENT_SCOPE_CHANGED,
                       "error_message": ASSIGNMENT_SCOPE_CHANGED, "attempts": int(old_job is not None)}
        pending = connection.execute("SELECT run_no,snapshot_sha256,state FROM internal_cycle_review_pending").fetchall()
        assert len(pending) == int(pilot.internal_run is not None)
        if pilot.internal_run:
            assert pending[0]["run_no"] == pilot.internal_run["run_no"] and pending[0]["snapshot_sha256"]
            assert pending[0]["state"]["reason"] == ASSIGNMENT_SCOPE_CHANGED
            if old_job:
                assert pending[0]["state"]["attempt_token"] == str(old_job["attempt_token"])

    if old_job:
        pilot.worker._process(old_job)
    new_job = pilot.worker._claim()
    assert new_job["operation_id"] == new_operation
    pilot.worker._process(new_job)
    completed = pilot.client.get(f"/users/assessment/cycles/preparation/{new_operation}")
    assert completed.status_code == 200 and completed.json()["status"] == "completed", completed.text
    visit = pilot.client.get(acquaintance).json()
    assert visit["assignment_id"] == replacement["assignment_id"]
    started = pilot.client.post("/users/assessment/cycles/start", json={
        "cycle_id": visit["prepared_plan"]["cycle_id"], "idempotency_key": "start-replacement-specialist",
    })
    assert started.status_code == 201 and started.json()["runtime"]["current_situation"]["status"] == "active", started.text

    assert publication.publish_pending(release_db) == int(pilot.internal_run is not None)
    assert publication.publish_pending(release_db) == 0
    with release_db() as connection:
        records = connection.execute("SELECT run_no FROM internal_cycle_review_files").fetchall()
        if not pilot.internal_run:
            assert records == []
            return
        run_no, actor = pilot.internal_run["run_no"], pilot.internal_run["actor"]
        assert records == [{"run_no": run_no}]
        status = publication.history(connection, actor, run_no)
        assert status["assignment_id"] == pilot.assignment_id and status["cycle_id"] is None
        state = status["state"]
        assert state["status"] == "stopped" and state["reason"] == ASSIGNMENT_SCOPE_CHANGED
        assert state["operation_id"] == old_operation and state["operation_attempt"] == int(old_job is not None)
        assert [version["version"] for version in status["versions"]] == [1]
        saved = publication.export(connection, actor, run_no, version=1)
        assert publication.rebuild(connection, actor, run_no, version=1)["html"] == saved["html"]
        file_snapshot = connection.execute("""SELECT c.body FROM internal_cycle_review_files f
            JOIN internal_cycle_review_content c ON c.run_no=f.run_no AND c.sha256=f.snapshot_sha256
            WHERE f.run_no=%s AND f.version=1""", (run_no,)).fetchone()
    snapshot = json.loads(store.unpack(file_snapshot["body"]))
    assert snapshot["state"]["reason"] == ASSIGNMENT_SCOPE_CHANGED and "late_source_read" not in snapshot["state"]
    assert snapshot["registration"]["assignment"]["id"] == pilot.assignment_id
    assert snapshot["report"] is None and snapshot["cycle"] is None
    assert [operation["operation_id"] for operation in snapshot["operations"]] == [old_operation]
    html = saved["html"].decode()
    assert ASSIGNMENT_SCOPE_CHANGED in html and state["explanation"] in html
    assert successor_marker not in html and new_operation not in html and visit["prepared_plan"]["cycle_id"] not in html

    if old_state == "queued" and (artifact_dir := os.getenv("P4K_INTERNAL_RUN_ACCEPTANCE_DIR")):
        folder = ROOT.parent / artifact_dir
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "replacement.html").write_bytes(saved["html"])
        (folder / "replacement.json").write_text(json.dumps({
            "run_no": run_no, "assignment_id": status["assignment_id"], "cycle_id": None,
            "state": state, "file_version": saved["version"], "template_version": saved["template_version"],
            "sha256": saved["html_sha256"], "fixture": "synthetic", "old_operation_status": old_state,
            "new_operation_id": new_operation, "new_assignment_id": replacement["assignment_id"],
            "replacement_started": True, "rebuilt_matches": True,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
