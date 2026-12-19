"""Exercise both operator publication paths from the approved shared sources."""

import json

import pytest

from Api import assessment_programs, specialist_publication
from Api.assessment_methodology_publication import publish_m2_qa_configuration
from Api.assessment_role_profiles import publish_base_roles
from Api.config import settings
from Api.m5_catalog_integrity import catalog_readback
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from scripts import release_specialist_test, student_pilot_test_bundle
from tests.assessment_assignment_fixtures import release_db


pytestmark = pytest.mark.integration
SPECIALIST = ("specialist_pilot", "2.3")
STUDENT = ("student_pilot", "1.0")


def _insert_user(connection, email):
    return connection.execute("INSERT INTO users(email) VALUES (%s) RETURNING id", (email,)).fetchone()["id"]


@pytest.fixture
def sources(release_db, monkeypatch):
    alternate_email = "alternate-publisher@example.test"
    monkeypatch.setattr(settings, "superadmin_emails_raw", alternate_email)
    with release_db() as connection:
        publisher = _insert_user(connection, LOCAL_SUPERADMIN_EMAIL)
        alternate = _insert_user(connection, alternate_email)
        ordinary_user = _insert_user(connection, "unprivileged@example.test")
        reason = "Isolated shared publication sources"
        publish_m2_qa_configuration(connection, published_by_user_id=publisher, decision_basis=reason)
        directory = release_specialist_test.ROOT / "assessment_definitions/role_profiles/competencies_4k/1.1"
        publish_base_roles(
            connection,
            package=json.loads((directory / "base_roles.json").read_bytes()),
            manifest=json.loads((directory / "manifest.json").read_bytes()),
            published_by_user_id=publisher,
            decision_basis=reason,
        )
    return publisher, alternate, ordinary_user


def _publish(connection, key, bundle, publisher, principal):
    if key == SPECIALIST:
        receipt = release_specialist_test.publish(connection, publisher=publisher, principal=principal)
        return receipt["program_id"], receipt["program_checksum"]
    receipt = student_pilot_test_bundle.publish_test_release(
        connection, bundle, publisher=publisher, principal=principal,
    )
    return receipt["program_id"], receipt["definition_checksum"]


def _registry(connection):
    programs = connection.execute("SELECT * FROM assessment_program_definitions ORDER BY id").fetchall()
    catalogs = connection.execute("SELECT * FROM m5_catalogs ORDER BY id").fetchall()
    packages = connection.execute("SELECT id, package_checksum FROM m5_packages ORDER BY id").fetchall()
    configurations = connection.execute("SELECT * FROM assessment_configurations ORDER BY id").fetchall()
    connected = connection.execute("SELECT id FROM organization_assessment_program_connections").fetchall()
    return programs, catalogs, packages, configurations, connected


@pytest.mark.parametrize("order", [(SPECIALIST, STUDENT), (STUDENT, SPECIALIST)], ids=["spec-first", "stud-first"])
def test_historical_install_and_read_same_version_in_either_order(release_db, sources, order, monkeypatch):
    from tests.historical_specialist import before_retirement

    before_retirement(monkeypatch)
    publisher, alternate, ordinary_user = sources
    bundle = student_pilot_test_bundle.load_test_release()
    with release_db() as connection:
        programs, catalogs, packages, _, connected = _registry(connection)
        assert programs == catalogs == packages == connected == []

    receipts = {}
    for key in order:
        with release_db() as connection:
            receipts[key] = _publish(connection, key, bundle, publisher, "initial-operator")
        with release_db() as connection:
            public = {(row["code"], row["version"]): row for row in assessment_programs.list_published(connection)}
            assert public.keys() == receipts.keys()
            assert (public[key]["id"], public[key]["definition_checksum"]) == receipts[key]
            catalog = catalog_readback(connection, public[key]["catalog_version_id"])
            assert catalog["manifest"]["usage_scope"] == "assessment"
            assert len(catalog["manifest"]["case_version_ids"]) == (9 if key == SPECIALIST else 5)

    with release_db() as connection:
        before = _registry(connection)
    for key in order:
        with release_db() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            assert _publish(connection, key, bundle, publisher, "initial-operator") == receipts[key]
            assert _publish(connection, key, bundle, alternate, "another-operator") == receipts[key]
        with release_db() as connection, pytest.raises(PermissionError, match="configuration.publish"):
            _publish(connection, key, bundle, ordinary_user, "unauthorized-operator")
    with release_db() as connection:
        assert _registry(connection) == before


@pytest.mark.parametrize("key", [SPECIALIST, STUDENT], ids=["spec-conflict", "stud-conflict"])
def test_historical_conflicting_definition_is_preserved(release_db, sources, key, monkeypatch):
    from tests.historical_specialist import before_retirement

    before_retirement(monkeypatch)
    publisher, alternate, _ = sources
    bundle = student_pilot_test_bundle.load_test_release()
    other = STUDENT if key == SPECIALIST else SPECIALIST
    with release_db() as connection:
        other_id, _ = _publish(connection, other, bundle, publisher, "fixture-operator")
        original = connection.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                      (other_id,)).fetchone()
        roles = connection.execute("""SELECT role_profile_version_id FROM assessment_program_allowed_roles
            WHERE program_definition_id=%s ORDER BY display_order""", (other_id,)).fetchall()
        conflict = {**original, "code": key[0], "version": key[1], "name": "Synthetic conflicting definition",
                    "assignment_ref": key[0].replace("_", "-")}
        assessment_programs.publish_definition(
            connection, program=conflict, role_ids=[row["role_profile_version_id"] for row in roles],
            publisher_user_id=publisher,
        )
    with release_db() as connection:
        before = _registry(connection)
        with pytest.raises(ValueError, match="CONFLICT|MISMATCH|INVALID|APPROVED_BINDING_REQUIRED"):
            _publish(connection, key, bundle, alternate, "conflict-operator")
        assert _registry(connection) == before


def test_historical_direct_specialist_preview_can_roll_back(release_db, sources, monkeypatch):
    from tests.historical_specialist import before_retirement

    before_retirement(monkeypatch)
    publisher, _, _ = sources
    contract = release_specialist_test.preview()
    with release_db() as connection:
        role = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
            JOIN assessment_role_profiles p ON p.id=v.role_profile_id WHERE p.code=%s AND v.checksum=%s""",
            (contract["role"]["code"], contract["role"]["checksum"])).fetchone()
        before = _registry(connection)
    with release_db() as connection:
        specialist_publication.publish(connection, publisher=publisher, role_id=role["id"],
                                       route=contract["route"], reason="Local operator preview")
        connection.rollback()
    with release_db() as connection:
        assert _registry(connection) == before
