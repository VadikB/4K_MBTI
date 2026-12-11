"""BANK-01 readback and Cycle pinning in an isolated PostgreSQL schema."""
import json
from uuid import uuid4

import pytest

from Api.assessment_contexts import create_personalized_profile
from Api.cycle_execution_manifest import resolve_cycle_dependency
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import case_admission, publication_plan, resolve_configuration_catalog
from Api.m5_package import digest
from Api.m5_passport import load_m2
from Api.m5_passport_generation import M2, SOURCE_MANIFEST
from Api.m5_runtime_rules import resolve_runtime_rules
from Api.m5_storage import M5ImportConflict, import_package, prepare_assessment_situation
from scripts.build_m5_passport_bank import BATTERY_PACKAGE, BATTERY_RUNTIME
from scripts.plan_specialist_program_release import publish_diagnostic_battery


def install_battery(connection):
    return publish_diagnostic_battery(
        connection, published_by=99, organization_id=10,
        catalog_id="specialist-battery-diagnostic", catalog_version="0.7-qa",
        idempotency_key="bank-01-isolated", decision_basis="BANK-01 synthetic source readback",
    )


def pointer(original, ref):
    value = original
    for token in ref.split("/")[1:]:
        key = token.replace("~1", "/").replace("~0", "~")
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value
