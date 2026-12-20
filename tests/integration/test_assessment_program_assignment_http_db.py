"""Independent A05 HTTP and transaction evidence in an isolated PostgreSQL DB."""
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, replace

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql

from Api import (
    assessment_assignment_sources,
    assessment_programs,
    auth_service,
    database,
    questionnaire_sources,
    routes,
    specialist_publication,
)
from Api import web_session_service as sessions
from Api.assessment import routes as assessment_routes
from Api.config import settings
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from scripts.student_pilot_test_bundle import load_test_release, publish_test_release
from tests.assessment_assignment_fixtures import (
    LOCAL_SUPERADMIN_EMAIL,
    ROOT,
    payload,
    release_db,
    seed_baseline,
)

pytestmark = pytest.mark.integration
TABLES = (
    "organization_assessment_assignments",
    "organization_assessment_source_bindings",
    "organization_assessment_pilot_bindings",
    "organization_assessment_assignment_operations",
    "organization_assessment_assignment_operation_results",
    "assessments",
    "assessment_situations",
    "assessment_personalized_profiles",
    "user_sessions",
    "assessment_work",
    "assessment_m6_pairs",
    "m5_cycles",
    "m5_cycle_sessions",
    "product_cycle_preparation_operations",
)


@dataclass
class AssignmentContext:
    app: FastAPI
    organization: int
    publisher: int
    administrator: int
    participants: tuple[int, int]
    program: dict
    role_id: int
    legacy_configuration_id: int
    legacy_role_id: int

    @property
    def path(self):
        return f"/users/admin/organizations/{self.organization}"

    @property
    def assign_path(self):
        return self.path + "/assessment-assignments"


@pytest.fixture
def assignment_context(request, release_db, monkeypatch):
    program_kind = getattr(request, "param", "specialist")
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    with release_db() as connection:
        publisher, participant, organization, _, _ = seed_baseline(connection)
        legacy_configuration = connection.execute(
            "SELECT id FROM assessment_configurations WHERE code='specialist_pilot_v1'"
        ).fetchone()["id"]
        legacy_role = connection.execute(
            "SELECT role_profile_version_id FROM assessment_personalized_profiles WHERE user_id=%s",
            (participant,),
        ).fetchone()["role_profile_version_id"]
        administrator = connection.execute(
            "INSERT INTO users(email) VALUES('a05-admin@example.test') RETURNING id"
        ).fetchone()["id"]
        second_participant = connection.execute(
            "INSERT INTO users(email) VALUES('a05-second@example.test') RETURNING id"
        ).fetchone()["id"]
        connection.execute(
            """INSERT INTO organization_memberships
            (organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE),(%s,%s,'member','admin_add',TRUE)""",
            (organization, administrator, organization, second_participant),
        )
        if program_kind in {"specialist", "educational"}:
            from tests.historical_specialist import before_retirement

            bank = load_catalog(ROOT / CATALOG_PATH)
            seeding = monkeypatch.context() if program_kind == "educational" else nullcontext(monkeypatch)
            with seeding as setup:
                before_retirement(setup)
                published = specialist_publication.publish(
                    connection,
                    publisher=publisher,
                    baseline_configuration_id=legacy_configuration,
                    role_id=legacy_role,
                    route=[{"id": case, "version": version} for case, version in bank["cases"]],
                    reason="Synthetic A05 HTTP acceptance",
                )
        else:
            published = publish_test_release(
                connection,
                load_test_release(),
                publisher=publisher,
                principal="synthetic-a05-http-acceptance",
            )
        definition = connection.execute(
            "SELECT * FROM assessment_program_definitions WHERE id=%s", (published["program_id"],)
        ).fetchone()
        if program_kind == "educational":
            definition = assessment_programs.publish_definition(
                connection, program={**definition, "version": "2.3-edu", "name": "Синтетическая учебная программа"},
                role_ids=[legacy_role], publisher_user_id=publisher,
            )
        role = connection.execute(
            """SELECT role_profile_version_id FROM assessment_program_allowed_roles
            WHERE program_definition_id=%s""",
            (definition["id"],),
        ).fetchall()
        assert len(role) == 1

    for module in (routes, sessions, auth_service, database):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(assessment_routes.router)
    return AssignmentContext(
        app, organization, publisher, administrator, (participant, second_participant),
        definition, role[0]["role_profile_version_id"], legacy_configuration, legacy_role,
    )


def sign_in(client, user_id):
    client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user_id))


def connect_program(root, context, program_id, operation_id):
    value = payload(root.put(
        context.path + "/assessment-program",
        json={"program_definition_id": program_id, "operation_id": operation_id},
    ))["connection"]
    assert value["program_definition_id"] == program_id
    return value


def confirm_questionnaire(admin, context):
    ref = context.program["assignment_ref"]
    if ref == "student-pilot":
        form = ROOT / "assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv"
        answers = questionnaire_sources.parse_csv(form.read_text(encoding="utf-8"))["answers"]
        answers["C01"].update(
            name="Синтетический университет",
            organization_type="Университет",
            activity_description="Проверка синтетического назначения",
        )
        answers.pop("C02b", None)
        submission = {"channel": "product_form", "answers": answers}
        confirmation = {}
    else:
        form = ROOT / "assessment_definitions/questionnaires/corporate/0.1/example.synthetic.csv"
        submission = {
            "channel": "csv",
            "source_author": "Синтетическая организация",
            "csv_text": form.read_text(encoding="utf-8"),
        }
        confirmation = {"recipients": ["participant"]}
    draft = payload(admin.post(context.path + "/questionnaire/preview", json={
        "assignment_ref": ref, "idempotency_key": "a05-synthetic-questionnaire", **submission,
    }), 201)
    payload(admin.post(context.path + f"/questionnaire/{draft['id']}/confirm", json=confirmation))
    return draft["id"]


def table_snapshot(connect):
    with connect() as connection:
        snapshot = {}
        for table in TABLES:
            present = connection.execute("SELECT to_regclass(%s) IS NOT NULL AS present", (table,)).fetchone()
            snapshot[table] = (
                connection.execute(sql.SQL("SELECT count(*) AS count FROM {}")
                                   .format(sql.Identifier(table))).fetchone()["count"]
                if present["present"] else None
            )
        return snapshot


def assignment_pins(connect, organization, operation_id):
    with connect() as connection:
        return connection.execute(
            """SELECT q.id AS assignment_id,q.recipient_user_id,a.assessment_id,a.status,
               a.program_definition_id,a.program_checksum,a.catalog_version_id,
               a.plan_checksum,b.questionnaire_revision_id
               FROM organization_assessment_assignments q
               JOIN assessments a ON a.assignment_id=q.id
               JOIN organization_assessment_source_bindings b ON b.assignment_id=q.id
               WHERE q.organization_id=%s AND q.operation_id=%s ORDER BY q.recipient_user_id""",
            (organization, operation_id),
        ).fetchall()


def receipt(admin, context, request):
    operation = request["operation_id"]
    selection = {
        key: request[key]
        for key in ("program_definition_id", "role_profile_version_id", "assessment_configuration_id")
        if key in request
    }
    return admin.get(
        context.assign_path + f"/operations/{operation}",
        params={
            "assignment_ref": request["assignment_ref"],
            "user_ids": ",".join(str(item) for item in request["user_ids"]),
            **selection,
        },
    )


def publish_same_ref_alternate(connect, context):
    initial = context.program
    with connect() as connection:
        alternate = assessment_programs.publish_definition(
            connection,
            program={**initial, "version": "2.3.900", "name": "Synthetic alternate A05"},
            role_ids=[context.role_id],
            publisher_user_id=context.publisher,
        )
    assert (alternate["code"], alternate["assignment_ref"]) == (
        initial["code"], initial["assignment_ref"]
    )
    assert alternate["assessment_configuration_id"] == initial["assessment_configuration_id"]
    assert alternate["id"] != initial["id"]
    assert alternate["version"] != initial["version"]
    assert alternate["definition_checksum"] != initial["definition_checksum"]
    return alternate


def reject_stale_assignment(client, context, request, release_db):
    before = table_snapshot(release_db)
    assert payload(client.post(context.assign_path, json=request), 409)["detail"] == "PROGRAM_SOURCE_SELECTION_STALE"
    payload(receipt(client, context, request), 404)
    assert assignment_pins(release_db, context.organization, request["operation_id"]) == []
    assert table_snapshot(release_db) == before


@pytest.mark.parametrize("assignment_context", ["educational"], indirect=True)
def test_educational_and_early_written_specialist_reject_stale_forms_without_final_release(
    release_db, assignment_context, monkeypatch,
):
    from Api import m5_one_reply_catalog
    from Api.assessment import one_reply
    from scripts.release_specialist_test import preview

    context = assignment_context
    educational = context.program

    def simulated_stand(connection):
        assert connection.info.dbname.startswith("specialist_release_pytest_")
        assert connection.info.server_version // 10000 == 16 and connection.info.port != 55432
        return "synthetic_only"

    monkeypatch.setattr(one_reply, "admission", lambda: "synthetic_only")
    monkeypatch.setattr(one_reply, "require_environment", simulated_stand)
    contract = preview(package_version=m5_one_reply_catalog.PACKAGE_VERSION)
    with release_db() as connection:
        third_participant = connection.execute(
            "INSERT INTO users(email) VALUES('a05-third@example.test') RETURNING id",
        ).fetchone()["id"]
        connection.execute(
            """INSERT INTO organization_memberships
            (organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'member','admin_add',TRUE)""",
            (context.organization, third_participant),
        )

    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, educational["id"], "choose-edu-before-written")
        confirm_questionnaire(admin, context)
        old_accepted = {"assignment_ref": educational["assignment_ref"], "role_profile_version_id": context.role_id,
                        "user_ids": [context.participants[0]], "operation_id": "edu-before-written"}
        old_receipt = payload(admin.post(context.assign_path, json=old_accepted))
        assert old_receipt["items"][0]["status"] == "assigned"
        with release_db() as connection:
            early = specialist_publication.publish(
                connection, publisher=context.publisher, role_id=context.role_id, route=contract["route"],
                reason="Synthetic early Specialist coexistence", package_version=m5_one_reply_catalog.PACKAGE_VERSION,
            )
            assert early["program_version"] == m5_one_reply_catalog.PROGRAM_VERSION
            assert not connection.execute(
                "SELECT 1 FROM assessment_program_definitions WHERE code=%s AND version=%s",
                (m5_one_reply_catalog.PROGRAM_CODE, m5_one_reply_catalog.RELEASE_PROGRAM_VERSION),
            ).fetchone()

        current = connect_program(root, context, early["program_id"], "choose-early")
        no_early_id = {"assignment_ref": current["assignment_ref"], "role_profile_version_id": context.role_id,
                       "user_ids": [context.participants[1]], "operation_id": "stale-early-no-id"}
        connect_program(root, context, educational["id"], "choose-educational")
        reject_stale_assignment(admin, context, no_early_id, release_db)
        reject_stale_assignment(admin, context, {**no_early_id, "program_definition_id": early["program_id"]}, release_db)
        edu_request = {**no_early_id, "program_definition_id": educational["id"]}
        edu_receipt = payload(admin.post(context.assign_path, json=edu_request))
        assert edu_receipt["items"][0]["status"] == "assigned"
        edu_pin, = assignment_pins(release_db, context.organization, edu_request["operation_id"])
        assert edu_pin["program_definition_id"] == educational["id"]

        connect_program(root, context, early["program_id"], "choose-early-again")
        no_edu_id = {**no_early_id, "user_ids": [third_participant], "operation_id": "stale-edu-no-id"}
        reject_stale_assignment(admin, context, no_edu_id, release_db)
        reject_stale_assignment(admin, context, {**no_edu_id, "program_definition_id": educational["id"]}, release_db)
        early_request = {**no_edu_id, "program_definition_id": early["program_id"]}
        assert payload(admin.post(context.assign_path, json=early_request))["items"][0]["status"] == "assigned"
        early_pin, = assignment_pins(release_db, context.organization, early_request["operation_id"])
        assert early_pin["program_definition_id"] == early["program_id"]
        assert payload(admin.post(context.assign_path, json=old_accepted)) == old_receipt
        assert payload(receipt(admin, context, old_accepted)) == old_receipt
        assert payload(admin.post(context.assign_path, json=edu_request)) == edu_receipt
        assert payload(receipt(admin, context, edu_request)) == edu_receipt
        assert assignment_pins(release_db, context.organization, edu_request["operation_id"]) == [edu_pin]


@pytest.mark.parametrize("assignment_context", ["educational"], indirect=True)
def test_educational_and_written_specialist_keep_exact_assignment_choices(
    release_db, assignment_context, monkeypatch,
):
    from Api.assessment import one_reply
    from scripts.release_specialist_test import publish_test_one_reply

    context = assignment_context
    educational = context.program

    def simulated_test(connection):
        assert connection.info.dbname.startswith("specialist_release_pytest_")
        assert connection.info.server_version // 10000 == 16 and connection.info.port != 55432
        return "shared_test"

    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with release_db() as connection:
        written = publish_test_one_reply(
            connection, publisher=context.publisher, principal="synthetic-edition-choice",
        )
    assert educational["id"] != written["program_id"]
    assert educational["assessment_configuration_id"] != written["configuration_id"]
    assert educational["catalog_version_id"] != written["catalog_db_id"]

    command = {"assignment_ref": educational["assignment_ref"]}
    edu_request = {**command, "program_definition_id": educational["id"],
                   "user_ids": [context.participants[0]], "operation_id": "edu-exact"}
    written_request = {**command, "program_definition_id": written["program_id"],
                       "user_ids": [context.participants[1]], "operation_id": "written-exact"}
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        options = payload(root.get("/users/admin/assessment-programs"))["items"]
        assert {educational["id"], written["program_id"]} <= {item["id"] for item in options}
        connect_program(root, context, educational["id"], "choose-edu")
        confirm_questionnaire(admin, context)

        edu_receipt = payload(admin.post(context.assign_path, json=edu_request))
        assert edu_receipt["items"][0]["status"] == "assigned"
        edu_pin, = assignment_pins(release_db, context.organization, "edu-exact")
        assert (edu_pin["program_definition_id"], edu_pin["catalog_version_id"], edu_pin["program_checksum"]) == (
            educational["id"], educational["catalog_version_id"], educational["definition_checksum"],
        )
        connect_program(root, context, written["program_id"], "choose-written")
        stale = {**written_request, "program_definition_id": educational["id"], "operation_id": "stale-edu"}
        reject_stale_assignment(admin, context, stale, release_db)
        no_program_id = {key: value for key, value in written_request.items() if key != "program_definition_id"}
        reject_stale_assignment(admin, context, no_program_id, release_db)
        assert payload(admin.post(context.assign_path, json=edu_request)) == edu_receipt
        assert payload(receipt(admin, context, edu_request)) == edu_receipt

        assert payload(admin.post(context.assign_path, json=written_request))["items"][0]["status"] == "assigned"
        written_pin, = assignment_pins(release_db, context.organization, "written-exact")
        assert (written_pin["program_definition_id"], written_pin["catalog_version_id"], written_pin["program_checksum"]) == (
            written["program_id"], written["catalog_db_id"], written["program_checksum"],
        )
        connect_program(root, context, educational["id"], "choose-edu-again")
        before = table_snapshot(release_db)
        old_format = {**command, "user_ids": [context.participants[1]], "operation_id": "no-program-choice"}
        assert payload(admin.post(context.assign_path, json=old_format), 409)["detail"] == "PROGRAM_SOURCE_SELECTION_STALE"
        stale = {**written_request, "operation_id": "stale-written"}
        assert payload(admin.post(context.assign_path, json=stale), 409)["detail"] == "PROGRAM_SOURCE_SELECTION_STALE"
        assert table_snapshot(release_db) == before
        assert assignment_pins(release_db, context.organization, "edu-exact") == [edu_pin]
        assert assignment_pins(release_db, context.organization, "written-exact") == [written_pin]


@pytest.mark.parametrize("assignment_context", ["specialist", "student"], indirect=True)
def test_disconnected_program_skips_valid_historical_pilot_and_commits_nothing(
    release_db, assignment_context, monkeypatch,
):
    context = assignment_context
    ref = context.program["assignment_ref"]
    calls = Counter()
    ordinary_resolver = assessment_programs.resolve
    pilot_resolver = assessment_assignment_sources.resolve_pilot_binding

    def observe_resolve(connection, **selection):
        calls["ordinary"] += 1
        assert selection["organization_id"] == context.organization
        assert selection["assignment_ref"] == ref
        return ordinary_resolver(connection, **selection)

    def observe_old(connection, **selection):
        calls["pilot"] += 1
        return pilot_resolver(connection, **selection)

    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, context.program["id"], "a05-initial-connect")
        revision = confirm_questionnaire(admin, context)
        with release_db() as connection:
            assert questionnaire_sources.assignment_readiness(
                connection, organization_id=context.organization, assignment_ref=ref
            )["questionnaire_revision_id"] == revision
            connection.execute(
                """INSERT INTO organization_assessment_pilot_bindings
                (organization_id,assignment_ref,binding_version,assessment_configuration_id,
                 role_profile_version_id,configured_by_user_id)
                VALUES(%s,%s,'synthetic-old/1',%s,%s,%s)""",
                (context.organization, ref, context.legacy_configuration_id, context.legacy_role_id,
                 context.publisher),
            )
            assert pilot_resolver(
                connection, organization_id=context.organization, assignment_ref=ref
            )["assessment_configuration_id"] == context.legacy_configuration_id
            connection.execute(
                """UPDATE organization_assessment_program_connections
                SET is_current=FALSE,superseded_at=clock_timestamp()
                WHERE organization_id=%s AND is_current=TRUE""",
                (context.organization,),
            )

        monkeypatch.setattr(assessment_programs, "resolve", observe_resolve)
        monkeypatch.setattr(assessment_assignment_sources, "resolve_pilot_binding", observe_old)
        before = table_snapshot(release_db)
        command = {
            "user_ids": list(context.participants),
            "assignment_ref": ref,
            "operation_id": "a05-no-connected-" + ref,
        }
        outcomes = []
        for _ in range(2):
            http = admin.post(context.assign_path, json=command)
            saved = receipt(admin, context, command)
            outcomes.append((http.status_code, http.json().get("detail"), saved.status_code))
        after = table_snapshot(release_db)
        observed = {
            "outcomes": outcomes,
            "calls": dict(calls),
            "count_changes": {
                table: (count, after[table])
                for table, count in before.items()
                if count != after[table]
            },
        }
        assert observed == {
            "outcomes": [(409, "PROGRAM_NOT_CONNECTED", 404)] * 2,
            "calls": {"ordinary": 2},
            "count_changes": {},
        }


def test_connected_definition_pin_rollback_and_replay(release_db, assignment_context, monkeypatch):
    context = assignment_context
    first, second = context.participants
    initial = context.program
    ref = initial["assignment_ref"]
    calls = []
    ordinary_resolver = assessment_programs.resolve

    def observe_resolve(connection, **selection):
        binding = ordinary_resolver(connection, **selection)
        calls.append((binding["program_definition_id"], binding["definition_checksum"]))
        return binding

    alternate = publish_same_ref_alternate(release_db, context)

    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, initial["id"], "a05-pin-original")
        revision = confirm_questionnaire(admin, context)
        monkeypatch.setattr(assessment_programs, "resolve", observe_resolve)
        command = {
            "user_ids": [first, second],
            "assignment_ref": ref,
            "operation_id": "a05-transactional-bulk",
        }
        before = table_snapshot(release_db)
        with release_db() as connection:
            connection.execute("""
                CREATE FUNCTION a05_reject_second_assessment() RETURNS trigger AS $$
                BEGIN
                    IF NEW.owner_user_id = TG_ARGV[0]::bigint THEN
                        IF NOT EXISTS (SELECT 1 FROM assessments WHERE owner_user_id=TG_ARGV[1]::bigint)
                        THEN RAISE EXCEPTION 'A05_FIRST_ASSESSMENT_WAS_NOT_ATTEMPTED'; END IF;
                        RAISE EXCEPTION 'A05_INJECTED_SECOND_ASSESSMENT_FAILURE';
                    END IF;
                    RETURN NEW;
                END $$ LANGUAGE plpgsql
            """)
            connection.execute(sql.SQL("""
                CREATE TRIGGER a05_reject_second_assessment BEFORE INSERT ON assessments
                FOR EACH ROW EXECUTE FUNCTION a05_reject_second_assessment({}, {})
            """).format(sql.Literal(str(second)), sql.Literal(str(first))))

        with pytest.raises(psycopg.errors.RaiseException, match="A05_INJECTED_SECOND_ASSESSMENT_FAILURE"):
            admin.post(context.assign_path, json=command)
        assert calls == [(initial["id"], initial["definition_checksum"])]
        assert table_snapshot(release_db) == before
        payload(receipt(admin, context, command), 404)

        with release_db() as connection:
            connection.execute("DROP TRIGGER a05_reject_second_assessment ON assessments")
            connection.execute("DROP FUNCTION a05_reject_second_assessment()")

        successful = payload(admin.post(context.assign_path, json=command))
        assert [item["status"] for item in successful["items"]] == ["assigned", "assigned"]
        expected = [(initial["id"], initial["definition_checksum"])] * 2
        assert calls == expected
        rows = assignment_pins(release_db, context.organization, command["operation_id"])
        assert [item["recipient_user_id"] for item in rows] == [first, second]
        assert [item["assignment_id"] for item in rows] == [
            item["assignment_id"] for item in successful["items"]
        ]
        for item in rows:
            assert item["program_definition_id"] == initial["id"]
            assert item["program_checksum"] == initial["definition_checksum"]
            assert item["catalog_version_id"] == initial["catalog_version_id"]
            assert item["questionnaire_revision_id"] == revision
            assert item["status"] == "awaiting_profile"
            assert item["plan_checksum"] is None

        connect_program(root, context, alternate["id"], "a05-pin-redirected")
        with release_db() as connection:
            current = assessment_programs.current_connection(connection, organization_id=context.organization)
        assert current["program_definition_id"] == alternate["id"]
        assert current["definition_checksum"] == alternate["definition_checksum"]
        after_success = table_snapshot(release_db)
        replay = {**command, "user_ids": [second, first, second]}
        assert payload(admin.post(context.assign_path, json=replay)) == successful
        assert payload(receipt(admin, context, replay)) == successful
        conflict = {**command, "user_ids": [second]}
        assert payload(admin.post(context.assign_path, json=conflict), 409)["detail"] == (
            "ASSIGNMENT_OPERATION_SCOPE_MISMATCH"
        )
        assert calls == expected
        assert table_snapshot(release_db) == after_success
        assert assignment_pins(release_db, context.organization, command["operation_id"]) == rows


def test_explicit_program_id_prevents_stale_same_ref_choice_and_pins_receipt(
    release_db, assignment_context,
):
    context = assignment_context
    initial = context.program
    alternate = publish_same_ref_alternate(release_db, context)
    command = {
        "assignment_ref": initial["assignment_ref"],
        "user_ids": [context.participants[0]],
        "operation_id": "a05-explicit-program-choice",
        "program_definition_id": initial["id"],
        "assessment_configuration_id": initial["assessment_configuration_id"],
        "role_profile_version_id": context.role_id,
    }

    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, initial["id"], "a05-explicit-initial")
        confirm_questionnaire(admin, context)
        connect_program(root, context, alternate["id"], "a05-explicit-alternate")
        before = table_snapshot(release_db)
        assert payload(admin.post(context.assign_path, json=command), 409)["detail"] == (
            "PROGRAM_SOURCE_SELECTION_STALE"
        )
        payload(receipt(admin, context, command), 404)
        assert table_snapshot(release_db) == before

        corrected = {**command, "program_definition_id": alternate["id"]}
        accepted = payload(admin.post(context.assign_path, json=corrected))
        rows = assignment_pins(release_db, context.organization, command["operation_id"])
        assert len(rows) == 1
        assert rows[0]["program_definition_id"] == alternate["id"]
        assert rows[0]["program_checksum"] == alternate["definition_checksum"]

        connect_program(root, context, initial["id"], "a05-explicit-switch-back")
        committed = table_snapshot(release_db)
        assert payload(admin.post(context.assign_path, json=corrected)) == accepted
        assert payload(receipt(admin, context, corrected)) == accepted
        for rejected in (admin.post(context.assign_path, json=command), receipt(admin, context, command)):
            assert payload(rejected, 409)["detail"] == "ASSIGNMENT_OPERATION_SCOPE_MISMATCH"
        assert table_snapshot(release_db) == committed
        assert assignment_pins(release_db, context.organization, command["operation_id"]) == rows


@pytest.mark.parametrize('unsupported_schema', [False, True], ids=['no-execution', 'unknown-schema'])
def test_unsupported_program_cannot_connect_or_issue_assessment(release_db, assignment_context, unsupported_schema):
    context = assignment_context
    refs = {key: value for key, value in context.program['source_refs_json'].items()
            if key not in {'assessment_execution', 'pilot_plan_admission'}}
    if unsupported_schema:
        refs['assessment_execution'] = {**context.program['source_refs_json']['assessment_execution'], 'schema_version': 2}
    with release_db() as connection:
        legacy = assessment_programs.publish_definition(
            connection,
            program={**context.program, 'code': 'r1_historical_program', 'version': '1.0',
                     'assignment_ref': 'r1-historical', 'name': 'Синтетическая прежняя программа',
                     'source_refs_json': refs},
            role_ids=[context.role_id], publisher_user_id=context.publisher,
        )
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connection_url = context.path + '/assessment-program'
        connect = root.put(connection_url, json={'program_definition_id': legacy['id'],
                                                 'operation_id': 'r1-unsupported-connect'})
        assert payload(connect, 409)['detail'] == 'PROGRAM_NOT_AVAILABLE'
        with release_db() as connection:
            assert connection.execute("SELECT 1 FROM organization_assessment_program_connections").fetchone() is None
            assert legacy['id'] not in {row['id'] for row in assessment_programs.list_assignable(connection)}
            # Existing installations may already have this connection.
            connection.execute("""INSERT INTO organization_assessment_program_connections
                (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint)
                VALUES(%s,%s,%s,'r1-historical-fixture','synthetic')""",
                (context.organization, legacy['id'], context.publisher))
        confirm_questionnaire(admin, replace(context, program=legacy))
        before = table_snapshot(release_db)
        issued = admin.post(context.assign_path, json={
            'user_ids': list(context.participants), 'program_definition_id': legacy['id'],
            'assignment_ref': legacy['assignment_ref'], 'operation_id': 'r1-unsupported-issue',
        })
        after = table_snapshot(release_db)
        assert after == before
        assert payload(issued, 409)['detail'] == 'PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS'
        assert payload(admin.get(context.path + '/assessment-source-options')) == {'configurations': [], 'roles': []}


def test_active_legacy_assignment_with_same_ref_cannot_be_rebound(release_db, assignment_context):
    context = assignment_context
    first, second = context.participants
    ref = context.program['assignment_ref']
    with TestClient(context.app) as admin, TestClient(context.app) as root, TestClient(context.app) as owner:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        sign_in(owner, first)
        connect_program(root, context, context.program['id'], 'r1-current-connection')
        revision = confirm_questionnaire(admin, context)
        with release_db() as connection:
            historical = connection.execute("""INSERT INTO organization_assessment_assignments
                (organization_id,recipient_user_id,assignment_ref,created_by_user_id,questionnaire_revision_id,
                 status,operation_id,request_fingerprint)
                VALUES(%s,%s,%s,%s,%s,'active','legacy-active','synthetic') RETURNING id""",
                (context.organization, first, ref, context.publisher, revision)).fetchone()['id']
            binding = connection.execute("""INSERT INTO organization_assessment_source_bindings
                (assignment_id,questionnaire_revision_id,assessment_configuration_id,role_profile_version_id,
                 assigned_by_user_id,operation_id)
                VALUES(%s,%s,%s,%s,%s,'legacy-binding') RETURNING *""",
                (historical, revision, context.program['assessment_configuration_id'], context.role_id,
                 context.publisher)).fetchone()
        organizations = payload(admin.get('/users/admin/organizations'))['items']
        organization = next(item for item in organizations if item['id'] == context.organization)
        member = next(item for item in organization['members'] if item['user_id'] == first)
        [entry] = member['assessment_history']
        assert entry['assignment_id'] == historical and entry['execution_available'] is False
        assert ref not in member['assessment_stages'] and not member['assessment_prepared']
        path = f'/users/assessment/assignments/{historical}'
        assert owner.get(path + '/assessment').status_code == 404
        assert owner.post(path + '/prepare').status_code == 404
        profile_count = table_snapshot(release_db)['assessment_personalized_profiles']
        profile = owner.post(f'/users/{first}/acquaintance/resolve-profile')
        assert payload(profile, 409)['detail'] == 'W02_ACQUAINTANCE_NOT_READY'
        assert table_snapshot(release_db)['assessment_personalized_profiles'] == profile_count
        journey = payload(owner.get(f'/users/{first}/journey-state'))
        assert journey['acquaintance']['readiness']['reason'] == 'assessment_execution_unavailable'

        command = {'user_ids': [first, second], 'assignment_ref': ref,
                   'program_definition_id': context.program['id'], 'operation_id': 'r1-existing-and-new'}
        result = payload(admin.post(context.assign_path, json=command))
        assert [(item['status'], item['reason_code']) for item in result['items']] == [
            ('not_assigned', 'ASSIGNMENT_EXECUTION_UNAVAILABLE'), ('assigned', None),
        ]
        [current] = assignment_pins(release_db, context.organization, command['operation_id'])
        assert current['recipient_user_id'] == second
        assert payload(admin.post(context.assign_path, json=command)) == result
        with release_db() as connection:
            assert connection.execute('SELECT 1 FROM assessments WHERE assignment_id=%s', (historical,)).fetchone() is None
            assert connection.execute('SELECT * FROM organization_assessment_source_bindings WHERE assignment_id=%s',
                                      (historical,)).fetchall() == [binding]


def test_future_program_can_use_versioned_assessment_execution_contract(release_db, assignment_context):
    context = assignment_context
    with release_db() as connection:
        future = assessment_programs.publish_definition(
            connection, program={**context.program, 'code': 'r1_future_program', 'version': '1.0'},
            role_ids=[context.role_id], publisher_user_id=context.publisher,
        )
        assert future['id'] in {row['id'] for row in assessment_programs.list_assignable(connection)}
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connection = connect_program(root, context, future['id'], 'r1-future-connection')
        assert connection['runtime_kind'] == 'assessment'
        confirm_questionnaire(admin, context)
        command = {'user_ids': [context.participants[0]], 'assignment_ref': future['assignment_ref'],
                   'program_definition_id': future['id'], 'operation_id': 'r1-future-assignment'}
        [issued] = payload(admin.post(context.assign_path, json=command))['items']
        [row] = assignment_pins(release_db, context.organization, command['operation_id'])
        assert issued['status'] == 'assigned' and row['assignment_id'] == issued['assignment_id']
        assert row['program_definition_id'] == future['id'] and row['program_checksum'] == future['definition_checksum']
