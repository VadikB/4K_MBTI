"""Изолированная проверка четырёх перекрёстных ссылок L01 на фактической схеме."""

from collections import Counter
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from Api import m8_report_access
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_recovery_db import scenario, s02_open_first  # noqa: F401
from tests.integration.test_completed_assessment_cabinets_db import published_report  # noqa: F401

pytestmark = pytest.mark.integration
INVENTORY = Path(__file__).resolve().parents[2] / "docs/evc/tasks/p4k-legacy-03/inventory.sql"


def _insert_legacy_crosslinks(connection, scenario, saved, report):
    cycle_id, result_id, revision_id, report_id = (uuid4() for _ in range(4))
    profile_id = connection.execute("SELECT profile_id FROM assessments WHERE assessment_id=%s", (
        scenario.identity,
    )).fetchone()["profile_id"]
    cycle = connection.execute("""INSERT INTO m5_cycles
        (cycle_id, owner_user_id, organization_id, assignment_id, personalized_profile_id,
         profile_ref_json, selected_role_ref_json, target_set_json, target_set_checksum, time_budget_seconds,
         calendar_window_seconds, parameter_sources_json, usage_scope, status, created_by, started_at,
         collection_closed_at)
        VALUES (%s,%s,%s,%s,%s,'{}','{}','[]','synthetic',7200,259200,'{}','assessment','calculated',%s,NOW(),NOW())
        RETURNING id""", (cycle_id, scenario.participant, scenario.organization, scenario.assignment,
                           profile_id, scenario.operator)).fetchone()["id"]
    calculation_id, c46_revision_id = uuid4(), uuid4()
    empty_checksum = checksum({})
    connection.execute("""INSERT INTO m6_cycle_calculations
        (id, cycle_db_id, revision_no, request_key, request_hash, composition_checksum, input_json, input_hash,
         result_json, result_hash, c56_json, c56_hash, created_by)
        VALUES (%s,%s,1,'legacy-calculation',%s,%s,'{}',%s,'{}',%s,'{}',%s,%s)""",
        (calculation_id, cycle, empty_checksum, empty_checksum, empty_checksum, empty_checksum, empty_checksum,
         scenario.operator))
    connection.execute("""INSERT INTO m7_c46_revisions
        (id, cycle_db_id, revision_no, status, composition_checksum, payload_json, payload_checksum)
        VALUES (%s,%s,1,'reconciled',%s,'{}',%s)""", (c46_revision_id, cycle, empty_checksum, empty_checksum))
    connection.execute("INSERT INTO m8_results(id,cycle_db_id) VALUES (%s,%s)", (result_id, cycle))
    connection.execute("""INSERT INTO m8_result_revisions
        (id, results_id, revision_no, calculation_id, c46_revision_id, composition_checksum,
         payload_json, payload_checksum, reason, created_by)
        VALUES (%s,%s,1,%s,%s,%s,'{}',%s,'synthetic',%s)""",
        (revision_id, result_id, calculation_id, c46_revision_id, empty_checksum, empty_checksum, scenario.operator))
    c67 = {"cycle_id": str(cycle_id), "report_id": str(report_id), "report_revision_no": 1,
           "results_id": str(result_id), "results_revision_id": str(revision_id), "results_revision_no": 1,
           "audience": "assessee", "template_version": "m8-basic-report/1.5.0"}
    connection.execute("""INSERT INTO m8_reports
        (id, result_revision_id, revision_no, audience, template_version, c67_json, c67_checksum,
         status, request_key, request_hash, created_by)
        VALUES (%s,%s,1,'assessee',%s,%s,%s,'ready','legacy-report',%s,%s)""",
        (report_id, revision_id, c67["template_version"], Jsonb(c67), checksum(c67), empty_checksum, scenario.operator))

    connection.execute("""INSERT INTO m8_result_keys(cycle_db_id,request_key,request_hash,result_revision_id)
        VALUES (%s,'cross-result',%s,%s)""", (cycle, empty_checksum, saved["revision_id"]))
    connection.execute("INSERT INTO m8_published_reports(cycle_db_id,report_id) VALUES (%s,%s)", (cycle, report["id"]))
    candidate_id = uuid4()
    connection.execute("""INSERT INTO m8_report_correction_candidates
        (id, cycle_db_id, expected_report_id, result_revision_id, kind, incident_ref, participant_reason,
         c67_json, c67_checksum, created_by)
        VALUES (%s,%s,%s,%s,'explanation','synthetic','Синтетическая причина','{}',%s,%s)""",
        (candidate_id, cycle, report["id"], revision_id, empty_checksum, scenario.operator))
    connection.execute("""INSERT INTO m8_report_corrections
        (id,candidate_id,cycle_db_id,previous_report_id,report_id,request_key,request_hash,created_by)
        VALUES (%s,%s,%s,%s,%s,'cross-correction',%s,%s)""",
        (uuid4(), candidate_id, cycle, report_id, report["id"], empty_checksum, scenario.operator))
    for identity in (report_id, report["id"]):
        m8_report_access.record_access(connection, report_id=identity, user_id=scenario.participant, channel="api")
    return report_id


def _snapshot(connect):
    with connect() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        rows = connection.execute(INVENTORY.read_text(encoding="utf-8")).fetchall()
    return {(row["relation"], row["row_key"]): row for row in rows}


def test_m8_inventory_and_report_reads_preserve_four_shared_sets(scenario, published_report):
    saved, report = published_report
    with scenario.connect() as connection:
        legacy_report = _insert_legacy_crosslinks(connection, scenario, saved, report)
    before = _snapshot(scenario.connect)
    counts = Counter((row["relation"], row["ownership"]) for row in before.values())
    for relation in ("m8_results", "m8_result_revisions", "m8_reports", "m8_report_access_events"):
        assert [counts[(relation, ownership)] for ownership in ("KEEP", "LEGACY", "UNKNOWN")] == [1, 1, 0]
    diagnostics = Counter(row["diagnostic"] for row in before.values() if row["ownership"] == "UNKNOWN")
    assert diagnostics == {
        "legacy_result_key_cross_source": 1,
        "legacy_publish_pointer_cross_source": 1,
        "legacy_correction_candidate_cross_source": 1,
        "legacy_correction_report_cross_source": 1,
    }

    owned = f"/users/assessment/m8/reports/{report['id']}"
    for suffix in ("comparison", "comparison.pdf"):
        denied = scenario.owner.get(f"{owned}/{suffix}", params={"previous_report_id": str(legacy_report)})
        assert denied.status_code == 404
        assert denied.json()["detail"] == "M8_REPORT_NOT_FOUND"
    customer = payload(scenario.admin.get(f"/users/admin/m8-access/reports/{report['id']}"))
    assert (customer["id"], customer["assessment_id"], customer["results_revision_id"]) == (
        report["id"], scenario.identity, saved["revision_id"],
    )
    assert customer["correction"] is None
    assert scenario.admin.get(f"/users/admin/m8-access/reports/{legacy_report}").status_code == 403

    after = _snapshot(scenario.connect)
    assert {key: after[key] for key in before} == before
    additional = [row for key, row in after.items() if key not in before]
    assert [(row["relation"], row["ownership"]) for row in additional] == [("m8_report_access_events", "KEEP")]
