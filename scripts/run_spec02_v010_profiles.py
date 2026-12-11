"""Verify synthetic HR and sales SPEC.02 v0.10 packages with the real provider."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

from tests.spec02_v010_profiles import PROFILES

CASE_ID = "CASE.SPEC.02"
PROVIDER_KEYS = ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_2", "DEEPSEEK_API_KEY_3",
                 "DEEPSEEK_MAX_CONCURRENCY")


def _failure(exc: Exception) -> dict:
    code = str(exc).split(":", 1)[0].strip()
    return {"type": type(exc).__name__, **({"code": code} if re.fullmatch(r"[A-Z0-9_]{3,100}", code) else {})}


def _review_summary(report: dict) -> dict:
    return {
        "status": report["aggregation"]["status"],
        "reviews": {
            role: {
                "status_counts": dict(Counter(row["status"] for row in rows)),
                "issues": [
                    {key: row[key] for key in ("check_id", "status", "reason", "findings", "source_ref", "protocol_errors")
                     if key in row}
                    for row in rows if row["status"] != "PASS"
                ],
            }
            for role, rows in report.get("independent_checks", {}).items()
        },
    }


def _load_release():
    from Api.m5_battery_contract import load_scenario
    from Api.m5_case_runtime import checksum
    from Api.m5_runtime_rules import load_runtime_rule_package
    from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE, BATTERY_V07_RUNTIME, build_release_artifacts
    from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, ROOT

    package = json.loads((BATTERY_V07_PACKAGE / "case-package.json").read_bytes())
    rules = load_runtime_rule_package(BATTERY_V07_RUNTIME, package["cases"],
                                      expected_case_package_version=package["version"])
    for row in package["cases"]:
        row["status"] = "FROZEN"
    bank, _ = build_release_artifacts(package, rules, usage_scope="assessment", package_dir=BATTERY_V07_PACKAGE)
    case = next(row for row in package["cases"] if row["case_id"] == CASE_ID)
    scenario = ROOT / BATTERY_V07_SCENARIO_PACKAGE
    return case, {"id": bank["id"], "version": bank["version"]}, scenario, load_scenario(case, scenario, pilot=True), checksum(case)
