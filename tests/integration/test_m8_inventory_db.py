"""Изолированная проверка происхождения общих M8 строк на фактической схеме."""

from collections import Counter
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from Api import m8_report_access
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.assessment_report_fixture import ensure_mixed_m8_fixture, insert_legacy_crosslinks
from tests.integration.test_assessment_recovery_db import scenario, s02_open_first  # noqa: F401
from tests.integration.test_completed_assessment_cabinets_db import published_report  # noqa: F401

pytestmark = pytest.mark.integration
INVENTORY = Path(__file__).resolve().parents[2] / "docs/evc/tasks/p4k-legacy-03/inventory.sql"


def _snapshot(connect):
    with connect() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        rows = connection.execute(INVENTORY.read_text(encoding="utf-8")).fetchall()
    return {(row["relation"], row["row_key"]): row for row in rows}


def test_m8_inventory_and_report_reads_preserve_four_shared_sets(scenario, published_report):
    saved, report = published_report
    with scenario.connect() as connection:
        legacy_report = insert_legacy_crosslinks(connection, scenario, saved, report)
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


def test_inventory_marks_conflicting_frozen_results_and_premature_report_unknown(scenario, published_report):
    saved, report = published_report
    with scenario.connect() as connection:
        ensure_mixed_m8_fixture(connection)
    before = _snapshot(scenario.connect)
    conflicts = {}
    with scenario.connect() as connection:
        published = connection.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (report["id"],)).fetchone()["c67_json"]
        fields = ("profile_ref", "profile_ref_extra", "role_ref", "plan", "composition_checksum", "collection_snapshot", "processing")
        for revision_no, field in enumerate(fields, start=2):
            altered = deepcopy(saved["results"])
            if field == "composition_checksum":
                altered[field] = checksum({"synthetic": "другой состав"})
            elif field == "processing":
                altered[field]["status"] = "pending"
            elif field in ("profile_ref", "profile_ref_extra"):
                if field == "profile_ref":
                    altered["profile_ref"]["checksum"] = checksum({"synthetic": "другой профиль"})
                else:
                    altered["profile_ref"]["synthetic_conflict"] = field
                altered["personalized_profile_snapshot"]["ref"] = altered["profile_ref"]
            else:
                altered[field]["synthetic_conflict"] = field
            revision_id = str(uuid4())
            altered["result_ref"]["id"] = revision_id
            connection.execute("""INSERT INTO m8_result_revisions
                (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
                VALUES (%s,%s,%s,%s,%s,%s,'synthetic conflict',%s)""",
                (revision_id, saved["id"], revision_no, altered["composition_checksum"], Jsonb(altered),
                 checksum(altered), scenario.participant))
            candidate = {**deepcopy(published), "profile_ref": altered["profile_ref"], "role_ref": altered["role_ref"],
                         "results_revision_id": revision_id, "results_revision_no": revision_no}
            candidate["provenance"].update(result_ref=altered["result_ref"],
                                            composition_checksum=altered["composition_checksum"])
            conflicts[("m8_result_revisions", revision_id)] = field
            candidate_id = _insert_inventory_report(connection, report, candidate, revision_no=1)
            conflicts[("m8_reports", candidate_id)] = field

        pending = {**published, "processing": {**published["processing"], "status": "pending"}}
        pending_id = _insert_inventory_report(connection, report, pending, revision_no=2)
        conflicts[("m8_reports", pending_id)] = "pending C67"
        m8_report_access.record_access(connection, report_id=pending_id, user_id=scenario.participant, channel="api")
        event = connection.execute("SELECT id FROM m8_report_access_events WHERE report_id=%s", (pending_id,)).fetchone()
        conflicts[("m8_report_access_events", str(event["id"]))] = "pending C67 access"

    after = _snapshot(scenario.connect)
    assert {key: after[key] for key in before} == before
    wrong_class = {
        (key[0], field): after[key]["ownership"]
        for key, field in conflicts.items()
        if after[key]["ownership"] != "UNKNOWN"
    }
    assert wrong_class == {}


def _insert_inventory_report(connection, report, candidate, *, revision_no):
    report_id = str(uuid4())
    candidate.update(report_id=report_id, report_revision_no=revision_no)
    digest = checksum(candidate)
    connection.execute("""INSERT INTO m8_reports
        (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,
         request_key,request_hash,created_by)
        SELECT %s,%s,%s,audience,template_version,%s,%s,'ready',%s,%s,created_by
        FROM m8_reports WHERE id=%s""", (report_id, candidate["results_revision_id"], revision_no, Jsonb(candidate),
                                       digest, report_id, digest, report["id"]))
    return report_id
