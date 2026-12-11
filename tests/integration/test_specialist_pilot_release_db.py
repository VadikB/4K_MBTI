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

from Api import assessment_contexts, assessment_programs, cycle_execution_manifest, database, pilot_plan_binding
from Api.assessment_methodology_publication import publish_m2_qa_configuration
from Api.assessment_role_profiles import publish_base_roles
from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.m5_catalog_integrity import case_admission, publish_catalog, resolve_configuration_catalog, resolve_profile_base_role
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


def assert_running_cycle_unchanged(before: dict, after: dict) -> None:
    # read_cycle derives these counters from the live collection clock.
    assert after["consumed_seconds"] >= before["consumed_seconds"]
    assert after["remaining_seconds"] <= before["remaining_seconds"]
    clock_fields = {"consumed_seconds", "remaining_seconds"}
    assert {key: value for key, value in after.items() if key not in clock_fields} == {
        key: value for key, value in before.items() if key not in clock_fields
    }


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


def _role_repair_gateway():
    return GroundingGateway(defects=(("P00", FUNCTION_SUBSTITUTION),))
