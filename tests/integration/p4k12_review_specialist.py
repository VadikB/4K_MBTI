"""Load a fixed specialist AS through the production compiler in isolated QA."""

import json
import os
from pathlib import Path

import pytest

from Api.assessment_contexts import create_personalized_profile
from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, battery_scenario_ref
from Api.m5_catalog_integrity import publish_catalog
from Api.m5_cycle_runtime import create_cycle_session_for_case
from Api.m5_runtime_rules import import_runtime_rule_version
from Api.m5_storage import import_package_directory, package_readback
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE, BATTERY_V07_RUNTIME, load_runtime_rule_package
from tests.integration.test_m10_product_path_db import product_db  # noqa: F401
from tests.integration.test_m5_battery_scenario_db import prepare_and_start, specialist  # noqa: F401
from tests.integration.test_m5_battery_v06_scenarios_db import ControlledV06Gateway


@pytest.fixture(scope="session")
def specialist_review_inputs():
    kit = os.getenv("P4K12B_REVIEW_KIT")
    if not kit:
        pytest.skip("P4K12B_REVIEW_KIT must point to the unpacked independent review inputs")
    return json.loads((Path(kit) / "inputs.json").read_bytes())["inputs"]


class FixedCandidateGateway(ControlledV06Gateway):
    """The controlled provider returns the archived candidate verbatim."""

    def __init__(self, candidate):
        super().__init__()
        self.candidate = candidate

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            response.content = json.dumps(self.candidate, ensure_ascii=False)
        return response


@pytest.fixture
def review_specialist(product_db, specialist):
    scenario_ref = battery_scenario_ref(BATTERY_V07_SCENARIO_PACKAGE)
    with product_db() as connection:
        imported = import_package_directory(connection, BATTERY_V07_PACKAGE)
        package_id = imported["package_db_id"]
        loaded = package_readback(connection, package_id)
        bank = loaded["package"]["package_json"]
        runtime = load_runtime_rule_package(BATTERY_V07_RUNTIME, bank["cases"],
                                            expected_case_package_version=bank["version"])
        bound = import_runtime_rule_version(connection, runtime, loaded["package"]["runtime_rules_json"],
                                            package_db_id=package_id)
        catalog = publish_catalog(
            connection, catalog_id="p4k12-review-specialist", catalog_version="0.10-qa-review",
            package_db_id=package_id, case_version_ids=[row["id"] for row in loaded["cases"]],
            usage_scope="qa", published_by=99, organization_id=10, decision_basis="SYNTHETIC SCENARIO RECHECK",
            idempotency_key="p4k12-spec-review", runtime_rule_version_id=bound["id"], scenario_ref=scenario_ref,
        )
        connection.execute("""INSERT INTO assessment_configurations
            (id,methodology_version_id,status,code,name,catalog_version_id)
            VALUES (4,1,'published','p4k12-review-qa','SYNTHETIC P4K12 QA',%s)""", (catalog["catalog_db_id"],))
        context = connection.execute("""SELECT organization_context_version_id, user_context_version_id,
            role_profile_version_id FROM assessment_personalized_profiles WHERE id=%s""", (specialist[0],)).fetchone()
        profile = create_personalized_profile(connection, user_id=99, assessment_configuration_id=4, **context)
        connection.commit()

    cases = {case["case_id"]: case for case in bank["cases"]}

    def open_case(case_name, fixed_source):
        case = cases[f"CASE.{case_name}"]
        assert case["passport_source"]["sha256"] == fixed_source["passport_sha256"]
        assert scenario_ref == fixed_source["scenario"]
        with product_db() as connection:
            cycle, session = create_cycle_session_for_case(
                connection, personalized_profile_id=profile["id"], case_id=case["case_id"], case_version=case["version"],
                created_by=99, usage_scope="qa", diagnostic=True, scenario_tests=True,
            )
            connection.commit()
        as_id, saved = prepare_and_start(product_db, cycle, session, FixedCandidateGateway(fixed_source["candidate"]))
        design = saved["execution_payload"]["runtime_rules"]["battery_scenario"]
        assert design["ref"] == scenario_ref
        assert design["start_ids"] == fixed_source["start_ids"]
        assert design["concrete_materials"] == {row["MaterialID"]: row for row in fixed_source["candidate"]["Материалы"]}
        saved["review_source"] = {
            "bank": bank["version"], "catalog": "0.10-qa-review", "case_id": case["case_id"],
            "case_version": case["version"], "passport_sha256": case["passport_source"]["sha256"],
            "scenario": design["ref"], "start_ids": design["start_ids"],
        }
        return as_id, saved

    return open_case
