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
