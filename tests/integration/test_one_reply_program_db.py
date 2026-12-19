"""OR-03. Установка в любом порядке, запрет обычной публикации и проверка мандата."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from Api import assessment_programs as programs, m5_one_reply_catalog as bank, specialist_publication
from Api.assessment import assignment, storage
from Api.schema_bootstrap import schema_marker
from scripts import release_specialist_test, student_pilot_test_bundle
from tests.assessment_assignment_fixtures import confirm_profile, payload
from tests.integration.test_assessment_program_installation_db import _registry
from tests.one_reply_stand import ANSWERS, install, issue, mandate, or_db, organization
from tests.one_reply_support import user_context

pytestmark = pytest.mark.integration


def old(c, publisher):
    return release_specialist_test.publish(c, publisher=publisher, principal="synthetic-specialist")


def student(c, publisher):
    receipt = student_pilot_test_bundle.publish_test_release(c, student_pilot_test_bundle.load_test_release(),
        publisher=publisher, principal="synthetic-student")
    return {key: receipt[key] for key in ("program_id", "definition_checksum", "catalog_version")}


def evidence(name, value):
    if base := os.getenv("OR_EVIDENCE"):
        target = Path(base) / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def test_clean_concurrent_install_reverse_order_and_readback(or_db, monkeypatch, tmp_path):
    connect = or_db
    with connect() as c:
        initial = _registry(c)
        assert not initial[0] and not initial[-1]
        with monkeypatch.context() as settings:
            settings.delenv("AGENT4K_ISOLATED_STAND")
            with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
                install(c, connect.publisher)
            with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
                specialist_publication.import_passports(c, package_version=bank.PACKAGE_VERSION)
        with monkeypatch.context() as settings:
            settings.setenv("AGENT4K_STAND_MARKER", "stand-10.2:" + "0" * 48)
            with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
                install(c, connect.publisher)
        assert _registry(c) == initial

    def apply(_):
        with connect() as c:
            return install(c, connect.publisher)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(apply, range(2))
    assert first == second
    with connect() as c:
        assert len(_registry(c)[0]) == 1 and not _registry(c)[-1]
        versions = c.execute("""SELECT count(DISTINCT v.id) AS cases,count(*) AS targets,
                count(DISTINCT t.indicator_id) AS indicators FROM m5_case_versions v
            JOIN m5_case_targets t ON v.id=t.case_version_id WHERE v.package_id=%s AND v.status='WORKING'""",
            (first["package_db_id"],)).fetchone()
        assert versions == {"cases": 8, "targets": 40, "indicators": 29}
        program, = programs.list_assignable(c)
        definition = program["source_refs_json"]["assessment_execution"]
        assert definition["CURRENT"] is False and definition["source_status"] == "WORKING"
        for key in ("code", "version", "name", "mode", "assignment_ref"):
            assert not assignment.supports_program({**program, key: "changed"})
        for key in ("execution", "mechanism", "package"):
            spoof = deepcopy(program)
            spoof["source_refs_json"]["assessment_execution"].pop(key)
            assert not assignment.supports_program(spoof)
        with monkeypatch.context() as settings:
            settings.delenv("AGENT4K_SYNTHETIC_ONLY")
            assert not programs.allows_new_assignment(program) and not programs.list_assignable(c)
        from Api.m5_catalog_integrity import catalog_readback, publish_catalog
        case_ids = catalog_readback(c, first["catalog_db_id"])["manifest"]["case_version_ids"]
        for version, ids in (("1.4.7", case_ids), ("1.5.0", case_ids + [case_ids[0]])):
            with pytest.raises(ValueError, match="SPECIALIST_PUBLICATION_"):
                publish_catalog(c, catalog_id="specialist-pilot", catalog_version=version,
                                package_db_id=first["package_db_id"], case_version_ids=ids, usage_scope="assessment",
                                published_by=connect.publisher, decision_basis="synthetic", idempotency_key="bad",
                                dry_run=True)
        before = _registry(c)
        with monkeypatch.context() as settings:
            import shutil
            directory = tmp_path / "altered"
            shutil.copytree(bank.ROOT / bank.CATALOG_PATH, directory)
            bad = next((directory / "passports").glob("*.json"))
            bad.write_bytes(bad.read_bytes() + b" ")
            settings.setattr(bank, "CATALOG_PATH", str(directory))
            with pytest.raises(ValueError):
                install(c, connect.publisher)
        assert _registry(c) == before

    with connect() as c:
        before = _registry(c)
        with pytest.raises(ValueError, match="SPECIALIST_DIALOGUE_RETIRED"):
            old(c, connect.publisher)
        assert _registry(c) == before
        receipts = [first, student(c, connect.publisher)]
    connect.restart()
    connect.application_check()
    with connect() as c:
        c.execute("SET TRANSACTION READ ONLY")
        previous = _registry(c)
        assert not previous[-1]
        assert [f(c, connect.publisher) for f in (install, student)] == receipts
        assert {(p["code"], p["version"]) for p in programs.list_assignable(c)} == {
            ("specialist_pilot", "2.4"), ("student_pilot", "1.0")}
        assert _registry(c) == previous
        evidence("clean.json", {"receipts": receipts, "schema": schema_marker(c), "counts": versions})


def test_missing_mandate_then_confirm_before_freeze(or_db, monkeypatch):
    with or_db() as c:
        program = install(c, or_db.publisher)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "mandate-issue")
        incomplete = user_context()
        incomplete["decision_situations"]["confirmed_cases"].pop()
        with or_db() as c:
            mandate(c, s.participant, s.assignment, incomplete)
        url = confirm_profile(s.owner, s.participant, ANSWERS, resolve=False)
        failed = payload(s.owner.post(url + "/resolve-profile"), 409)
        assert failed["detail"]["code"] == "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"
        with or_db() as c:
            assert not c.execute("SELECT 1 FROM assessments WHERE plan_json IS NOT NULL").fetchone()
            assert not c.execute("SELECT 1 FROM assessment_work").fetchone()
            mandate(c, s.participant, s.assignment)
        assert payload(s.owner.post(url + "/resolve-profile"))["late_readiness"]["status"] == "ready_to_prepare"
        with or_db() as c:
            row = c.execute("SELECT * FROM assessments WHERE assignment_id=%s", (s.assignment,)).fetchone()
            assert len(row["plan_json"]["route"]) == 8
            assignment.freeze_confirmed(c, assignment_id=s.assignment, owner_user_id=s.participant,
                                        profile_id=row["profile_id"])
            with pytest.raises(ValueError, match="ASSESSMENT_FROZEN_PLAN_MISMATCH"):
                assignment.freeze_confirmed(c, assignment_id=s.assignment, owner_user_id=s.participant,
                                            profile_id=row["profile_id"] + 1)
            assert storage.assessment(c, row["assessment_id"])["plan_checksum"] == row["plan_checksum"]
