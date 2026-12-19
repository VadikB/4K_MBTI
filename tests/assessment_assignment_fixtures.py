"""Synthetic publication/assignment inputs, independent of any Case executor."""
import json
from copy import deepcopy
from pathlib import Path
from contextlib import contextmanager
from uuid import uuid4
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from Api import assessment_contexts, assessment_programs, database
from Api.assessment_methodology_publication import publish_m2_qa_configuration
from Api.assessment_role_profiles import publish_base_roles
from Api.m5_catalog_integrity import publish_catalog
from Api.m5_case_runtime import checksum
from Api.m5_storage import import_package
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from Api.schema_bootstrap import bootstrap_base
from scripts.plan_specialist_program_release import PACKAGE_DIR, build_admitted_materials
from scripts.release_specialist_pilot import RELEASE_DIR, ROOT, load_release, release_configuration


def payload(response, expected=200):
    assert response.status_code == expected, response.text
    return response.json()


def synthetic_catalog_execution(connection, catalog_id, *, role_code):
    from Api.m5_catalog_integrity import catalog_readback

    catalog = catalog_readback(connection, catalog_id)
    route = connection.execute("""SELECT case_id AS id,case_version AS version,content_checksum AS checksum
        FROM m5_case_versions WHERE id=ANY(%s) AND base_role=%s ORDER BY case_id,case_version""",
        (catalog['manifest']['case_version_ids'], role_code)).fetchall()
    assert catalog['status'] == 'published' and route
    return {'schema_version': 1, 'catalog_checksum': catalog['manifest_checksum'],
            'route': [dict(case) for case in route],
            'timing': {'time_budget_seconds': 3600, 'calendar_window_seconds': 259200}}


def publish_cabinet_program_successor(scenario):
    with scenario.connect() as connection:
        initial = connection.execute("""SELECT p.* FROM assessments a
            JOIN assessment_program_definitions p ON p.id=a.program_definition_id
            WHERE a.assessment_id=%s""", (scenario.identity,)).fetchone()
        roles = connection.execute("""SELECT role_profile_version_id FROM assessment_program_allowed_roles
            WHERE program_definition_id=%s ORDER BY display_order""", (initial["id"],)).fetchall()
        version = initial["version"] + ".903"
        sources = deepcopy(initial["source_refs_json"])
        if snapshot := sources.get("pilot_plan_admission"):
            # The synthetic successor needs its own review checksum and version.
            review = snapshot["review"]
            review["payload"]["release_program"]["version"] = version
            review["proposal_payload_checksum"] = checksum(review["payload"])
            snapshot.pop("snapshot_checksum")
            snapshot["snapshot_checksum"] = checksum(snapshot)
        alternate = assessment_programs.publish_definition(
            connection, program={**initial, "version": version, "source_refs_json": sources},
            role_ids=[role["role_profile_version_id"] for role in roles], publisher_user_id=scenario.operator,
        )
    return initial, alternate


@contextmanager
def isolated_release_db(test_database_url, monkeypatch):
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


@pytest.fixture
def release_db(test_database_url, monkeypatch):
    with isolated_release_db(test_database_url, monkeypatch) as connect:
        yield connect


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
    return publisher, participant, org, program, None


def create_assignment(administrator, organization, participant, *, activity_description=None,
                      situation_review_mode=None, program_definition_id=None):
    admin_path = f"/users/admin/organizations/{organization}"
    form_path = ROOT / "assessment_definitions/questionnaires/corporate/0.1/example.synthetic.csv"
    csv_text = form_path.read_text(encoding="utf-8")
    if activity_description:
        column = "C01,activity_description,"
        csv_text = "\n".join(column + activity_description if row.startswith(column) else row
                             for row in csv_text.splitlines())
    form = payload(administrator.post(admin_path + "/questionnaire/preview", json={
        "assignment_ref": "specialist-pilot", "source_author": "Синтетическая организация",
        "idempotency_key": "spec02-v010-form", "channel": "csv",
        "csv_text": csv_text,
    }), 201)
    payload(administrator.post(admin_path + f"/questionnaire/{form['id']}/confirm", json={"recipients": ["participant"]}))
    result = payload(administrator.post(admin_path + "/assessment-assignments", json={
        "user_ids": [participant], "assignment_ref": "specialist-pilot", "operation_id": "spec02-v010-assignment",
        **({"program_definition_id": program_definition_id} if program_definition_id is not None else {}),
        **({"situation_review_mode": situation_review_mode} if situation_review_mode else {}),
    }))
    return result["items"][0]["assignment_id"]


def confirm_profile(client, participant, answers, *, resolve=True):
    acquaintance = f"/users/{participant}/acquaintance"
    initial = payload(client.get(acquaintance))
    payload(client.post(acquaintance + "/consent", json={
        "version": initial["readiness"]["briefing"]["consent_version"],
    }))
    payload(client.put(acquaintance + "/answers", json={"confirm": True, "answers": answers}))
    if resolve:
        resolved = payload(client.post(acquaintance + "/resolve-profile"))
        assert resolved["late_readiness"]["status"] == "ready_to_prepare"
    return acquaintance
