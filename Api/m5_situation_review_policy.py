"""Versioned decision at the PM-03 hand-off to PM-04."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Literal

ReviewMode = Literal["standard", "advisory"]
RULE_KEY = "situation_review"
RULE_VERSION = "1"
DECISION_SCHEMA_VERSION = 2
REVIEW_CALL_UNAVAILABLE = "PROVIDER_CALL_UNAVAILABLE"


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


def unavailable_calls(tester: dict, repair: dict | None = None) -> Iterator[dict]:
    """Find provider failures in server receipts across the original and selected reviews."""
    rounds = (repair["original_tester"], tester) if repair else (tester,)
    for tested in rounds:
        for key in ("provider_operation", "challenger_operation"):
            for batch in tested[key].get("batches", ()):
                yield from (call for call in batch["calls"] if call.get("call_error") == REVIEW_CALL_UNAVAILABLE)
    if repair:
        yield from (call for call in repair["repair_generation_operation"].get("calls", ())
                    if call.get("call_error") == REVIEW_CALL_UNAVAILABLE)


def decision(frozen_rule: dict, tested: dict, *, candidate: dict | None, candidate_checksum: str,
             compilation_error: dict | None = None, review_dispatch_failed: bool = False,
             provider_call_unavailable: bool = False) -> dict:
    server_failures = [
        {"stage": "validation", "code": item.get("code") or item.get("check")}
        for item in (*tested["deterministic_failures"], *tested["deterministic_protocol_errors"])
    ]
    if review_dispatch_failed:
        server_failures.append({"stage": "review_dispatch", "code": "REVIEW_DISPATCH_MISMATCH"})
    if compilation_error:
        server_failures.append(compilation_error)
    standard = {
        "review_status": tested["status"],
        "admitted": tested["admitted_for_participant"] and not server_failures and not provider_call_unavailable,
    }
    if provider_call_unavailable:
        standard["reason"] = REVIEW_CALL_UNAVAILABLE
    if server_failures:
        actual = {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
    elif standard["admitted"]:
        actual = {"admitted": True, "reason": "STANDARD_RULE_PASSED"}
    elif frozen_rule["mode"] == "advisory":
        actual = {"admitted": True, "reason": "ADVISORY_REVIEW"}
    else:
        actual = {"admitted": False, "reason": standard.get("reason", "STANDARD_REVIEW_BLOCKED")}
    return {
        "schema_version": DECISION_SCHEMA_VERSION,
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
