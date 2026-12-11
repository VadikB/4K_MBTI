"""Load a fixed specialist AS through the production compiler in isolated QA."""

import json
import os
from pathlib import Path

import pytest

from Api.assessment_contexts import create_personalized_profile
from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, battery_scenario_ref
from Api.m5_catalog_integrity import publish_catalog
from Api.m5_runtime_rules import import_runtime_rule_version
from Api.m5_storage import import_package_directory, package_readback
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE, BATTERY_V07_RUNTIME, load_runtime_rule_package


@pytest.fixture(scope="session")
def specialist_review_inputs():
    kit = os.getenv("P4K12B_REVIEW_KIT")
    if not kit:
        pytest.skip("P4K12B_REVIEW_KIT must point to the unpacked independent review inputs")
    return json.loads((Path(kit) / "inputs.json").read_bytes())["inputs"]
