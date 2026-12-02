"""Atomic first publication and preservation of a started Specialist Cycle."""
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from Api import assessment_programs, database
from Api.m5_cycle_runtime import read_cycle, transition_session
from Api.schema_bootstrap import bootstrap_base
from scripts.release_student_pilot import release
from tests.integration.test_specialist_pilot_release_db import opened_specialist_pilot, seed_baseline  # noqa: F401


@pytest.fixture
def release_db(test_database_url, monkeypatch):
    name = f"student_battery_pytest_{uuid4().hex}"
    with psycopg.connect(test_database_url, autocommit=True) as admin:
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


@pytest.mark.integration
def test_first_student_release_rolls_back_and_replays_with_same_versions(release_db, monkeypatch):
    with release_db() as connection:
        publisher, _, _, _, specialist_cycle_id = seed_baseline(connection)
        specialist = read_cycle(connection, specialist_cycle_id)
        session_id = str(specialist["sessions"][-1]["session_id"])
        transition_session(connection, session_id=session_id, action="pause", reason="test_student_release")

    def reject_program(*args, **kwargs):
        raise ValueError("controlled_late_failure")

    with release_db() as connection:
        with monkeypatch.context() as fault:
            fault.setattr(assessment_programs, "publish_definition", reject_program)
            with pytest.raises(ValueError, match="controlled_late_failure"):
                release(connection, publisher=publisher, principal="synthetic:atomicity")
        assert connection.execute("""SELECT id FROM m5_packages
            WHERE package_version='0.2-student-pilot.1'""").fetchone() is None
        assert connection.execute("""SELECT id FROM m5_case_versions
            WHERE base_role='student'""").fetchone() is None
        assert connection.execute("""SELECT id FROM m5_catalogs
            WHERE catalog_id='student-pilot'""").fetchone() is None
        assert connection.execute("""SELECT id FROM m5_runtime_rule_versions
            WHERE artifact_version='1.11.1'""").fetchone() is None
        assert connection.execute("""SELECT id FROM assessment_configurations
            WHERE code='student_pilot_v1'""").fetchone() is None
        first = release(connection, publisher=publisher, principal="synthetic:atomicity")
    with release_db() as connection:
        assert release(connection, publisher=publisher, principal="synthetic:atomicity") == first
        assert len(first["case_ids"]) == 5
        assert first["role_ref"]["code"] == "student"
        rows = connection.execute("SELECT version FROM assessment_program_definitions WHERE code='student_pilot'").fetchall()
        assert rows == [{"version": "1.0"}]
        transition_session(connection, session_id=session_id, action="resume", reason="test_student_release")
        resumed = read_cycle(connection, specialist_cycle_id)
        assert resumed["status"] == "active"
        for key in ("catalog_ref_json", "selected_role_ref_json", "execution_manifest_json", "execution_manifest_checksum"):
            assert resumed[key] == specialist[key]


@pytest.mark.integration
def test_started_specialist_card_resumes_after_first_student_release(release_db, opened_specialist_pilot):
    pilot = opened_specialist_pilot
    with release_db() as connection:
        specialist = read_cycle(connection, pilot.cycle_id)
        assert pilot.program_version == "2.0"
        assert specialist["catalog_ref_json"]["version"] == "1.4.4"
        case = connection.execute("""SELECT snapshot_json->'case_ref'->>'id' AS case_id
            FROM m5_assessment_situations WHERE assessment_situation_id=%s""",
            (pilot.first["assessment_situation_id"],)).fetchone()
        assert case["case_id"] == "CASE.SPEC.02"
        release(connection, publisher=pilot.publisher, principal="synthetic:parallel-programs")
    runtime = pilot.client.get(f"/users/assessment/cycles/{pilot.cycle_id}/runtime")
    assert runtime.status_code == 200, runtime.text
    assert runtime.json()["current_situation"] == pilot.first
    with release_db() as connection:
        resumed = read_cycle(connection, pilot.cycle_id)
        assert resumed["started_at"] == pilot.started_at
        assert resumed["execution_manifest_checksum"] == specialist["execution_manifest_checksum"]
        assert resumed["catalog_ref_json"] == specialist["catalog_ref_json"]


@pytest.mark.integration
def test_common_test_student_release_is_authorized_atomic_and_idempotent(release_db, opened_specialist_pilot, monkeypatch):
    from Api import pilot_plan_binding, questionnaire_sources
    from scripts import student_pilot_test_bundle
    from scripts.student_pilot_test_bundle import load_test_release, preview_test_release, publish_test_release

    pilot = opened_specialist_pilot
    bundle = load_test_release()
    preview = preview_test_release(bundle)
    timing = {"time_budget_seconds": 3600, "calendar_window_seconds": 259200}
    assert preview["cycle_timing"] == timing
    principal = "owned-test-release-fixture"

    def bindings(connection):
        return {
            "assignments": connection.execute("SELECT * FROM organization_assessment_assignments ORDER BY id").fetchall(),
            "sources": connection.execute(
                "SELECT * FROM organization_assessment_source_bindings ORDER BY id"
            ).fetchall(),
            "connections": connection.execute(
                "SELECT * FROM organization_assessment_program_connections ORDER BY id"
            ).fetchall(),
            "cycles": connection.execute("SELECT * FROM m5_cycles ORDER BY id").fetchall(),
            "defaults": connection.execute(
                "SELECT * FROM assessment_configurations WHERE is_default ORDER BY id"
            ).fetchall(),
        }

    def student_rows(connection):
        return connection.execute("""SELECT
            (SELECT count(*) FROM m5_packages WHERE package_version='0.2-student-pilot.1') AS packages,
            (SELECT count(*) FROM m5_case_versions WHERE base_role='student') AS cases,
            (SELECT count(*) FROM m5_runtime_rule_versions WHERE artifact_version='1.11.1') AS rules,
            (SELECT count(*) FROM m5_catalogs WHERE catalog_id='student-pilot') AS catalogs,
            (SELECT count(*) FROM assessment_configurations WHERE code='student_pilot_v1') AS configurations,
            (SELECT count(*) FROM assessment_program_definitions WHERE code='student_pilot') AS programs""").fetchone()

    with release_db() as connection:
        before = bindings(connection)
        assert any(row["id"] == pilot.assignment_id for row in before["assignments"])
        assert any(row["assignment_id"] == pilot.assignment_id for row in before["sources"])
        assert any(row["id"] == pilot.cycle_db_id and row["assignment_id"] == pilot.assignment_id
                   for row in before["cycles"])
        counts = student_rows(connection)
        assert counts == {key: 0 for key in counts}
        with release_db() as read_only, read_only.transaction():
            read_only.execute("SET TRANSACTION READ ONLY")
            with pytest.raises(PermissionError, match="configuration.publish"):
                publish_test_release(read_only, bundle, publisher=pilot.participant_id, principal=principal)
        assert student_rows(connection) == counts
        assert bindings(connection) == before

        def unexpected_writer(*_args, **_kwargs):
            pytest.fail("A conflicting published version must be rejected before the writer")

        with connection.transaction(force_rollback=True):
            isolated = release(connection, publisher=pilot.publisher, principal="synthetic:conflicting-release")
            assert isolated["program_version"] == "1.0"
            conflicting_counts = student_rows(connection)
            with monkeypatch.context() as guard:
                guard.setattr(student_pilot_test_bundle, "publish_locked_bundle", unexpected_writer)
                with pytest.raises(ValueError, match="STUDENT_RELEASE_PROGRAM_MISMATCH"):
                    publish_test_release(connection, bundle, publisher=pilot.publisher, principal=principal)
            assert student_rows(connection) == conflicting_counts
            unchanged = connection.execute(
                "SELECT definition_checksum FROM assessment_program_definitions WHERE id=%s", (isolated["program_id"],),
            ).fetchone()
            assert unchanged["definition_checksum"] == isolated["definition_checksum"]
            assert bindings(connection) == before
        assert student_rows(connection) == counts

    with release_db() as connection:
        first = publish_test_release(connection, bundle, publisher=pilot.publisher, principal=principal)
        assert first["result"] == "published"
        assert first["publisher"] == {"user_id": pilot.publisher, "principal": principal}
        assert first["program_version"] == "1.0" and first["role_ref"]["code"] == "student"
        assert first["case_order"] == [f"CASE.STUD.{number:02d}" for number in range(1, 6)]
        assert len(set(first["case_ids"])) == 5
        assert first["cycle_timing"] == timing
        assert student_rows(connection) == {"packages": 1, "cases": 5, "rules": 1, "catalogs": 1,
                                            "configurations": 1, "programs": 1}
        selectable, = [row for row in assessment_programs.list_published(connection) if row["code"] == "student_pilot"]
        assert (selectable["id"], selectable["version"], selectable["assignment_ref"]) == (
            first["program_id"], "1.0", "student-pilot",
        )
        assert [(role["version_id"], role["code"]) for role in selectable["roles"]] == [
            (first["role_ref"]["id"], "student"),
        ]
        saved = connection.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                   (first["program_id"],)).fetchone()
        assert saved["published_by_user_id"] == pilot.publisher
        assert saved["definition_checksum"] == first["definition_checksum"]
        assert (saved["assessment_configuration_id"], saved["catalog_version_id"]) == (
            first["configuration_id"], first["catalog_db_id"],
        )
        plan = pilot_plan_binding.validate_published_program(connection, saved)
        pilot_plan_binding.validate_case_sources(connection, plan, first["catalog_db_id"])
        assert saved["source_refs_json"]["pilot_plan_admission"] == plan
        assert saved["source_refs_json"]["participant_context_questionnaire"] == (
            questionnaire_sources.student_participant_context_ref()
        )
        assert plan["snapshot_checksum"] == first["snapshot_checksum"]
        assert plan["publisher_release"]["principal"] == principal
        assert plan["publisher_release"]["publisher_user_id"] == pilot.publisher
        design = plan["review"]["payload"]
        assert design["timing_basis"] == timing
        assert design["catalog_ref"] == {"catalog_id": "student-pilot", "catalog_version": "1.0",
                                         "manifest_checksum": first["catalog_manifest_checksum"]}
        assert [row["case_id"] for row in design["proposed_primary_route"]] == first["case_order"]
        assert plan["participant_notice"] == (
            "Вас ждут пять учебных ситуаций. На оценку отведено 60 минут активного времени. "
            "Окно прохождения — 72 часа. В отчёт войдут результаты, для которых в ходе оценки получено достаточно данных"
        )
        assert bindings(connection) == before

    with release_db() as connection:
        repeat = publish_test_release(connection, bundle, publisher=pilot.publisher, principal=principal)
        assert repeat == {**first, "result": "existing"}
        assert student_rows(connection) == {"packages": 1, "cases": 5, "rules": 1, "catalogs": 1,
                                            "configurations": 1, "programs": 1}
        assert bindings(connection) == before
    runtime = pilot.client.get(f"/users/assessment/cycles/{pilot.cycle_id}/runtime")
    assert runtime.status_code == 200, runtime.text
    assert runtime.json()["current_situation"] == pilot.first
