"""Versioned decision at the PM-03 hand-off to PM-04."""
from __future__ import annotations

from typing import Literal

ReviewMode = Literal["standard", "advisory"]
RULE_KEY = "situation_review"
RULE_VERSION = "1"


def rule(mode: ReviewMode = "standard") -> dict:
    if mode not in ("standard", "advisory"):
        raise ValueError("M5_SITUATION_REVIEW_MODE_INVALID")
    return {"mode": mode, "version": RULE_VERSION}


def cycle_rule(cycle: dict) -> dict:
    from Api.cycle_execution_manifest import validate_manifest

    manifest = cycle.get("execution_manifest_json") or {}
    refs = manifest.get("runtime_refs", {})
    if RULE_KEY not in refs:
        return rule()
    validate_manifest(manifest, cycle.get("execution_manifest_checksum"))
    frozen = refs[RULE_KEY]
    if not isinstance(frozen, dict) or frozen != rule(frozen.get("mode")):
        raise ValueError("M5_SITUATION_REVIEW_RULE_INVALID")
    return frozen


def decision(frozen_rule: dict, tested: dict, *, candidate: dict | None, candidate_checksum: str,
             compilation_error: dict | None = None) -> dict:
    server_failures = [
        {"stage": "validation", "code": item.get("code") or item.get("check")}
        for item in (*tested["deterministic_failures"], *tested["deterministic_protocol_errors"])
    ]
    if any(error.get("code") == "REVIEW_DISPATCH_MISMATCH" for error in tested["verification_errors"]):
        server_failures.append({"stage": "review_dispatch", "code": "REVIEW_DISPATCH_MISMATCH"})
    if compilation_error:
        server_failures.append(compilation_error)
    standard = {"review_status": tested["status"],
                "admitted": tested["admitted_for_participant"] and not server_failures}
    if server_failures:
        actual = {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
    elif standard["admitted"]:
        actual = {"admitted": True, "reason": "STANDARD_RULE_PASSED"}
    elif frozen_rule["mode"] == "advisory":
        actual = {"admitted": True, "reason": "ADVISORY_REVIEW"}
    else:
        actual = {"admitted": False, "reason": "STANDARD_REVIEW_BLOCKED"}
    return {
        "rule": frozen_rule,
        "checked_version": {"checksum": candidate_checksum,
                            "version": candidate.get("Version") if isinstance(candidate, dict) else None},
        "standard": standard,
        "server_failures": server_failures,
        "actual": actual,
    }


def review_round(repair: dict | None) -> int:
    if repair and repair.get("outcome") not in {
        "UNCHANGED_CANDIDATE", "INVALID_REPAIR_RESPONSE", "REPAIR_CALL_UNAVAILABLE",
    }:
        return 2
    return 1
