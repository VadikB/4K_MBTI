from __future__ import annotations

import json

from Api.assessment_configuration import definition_checksum
from Api.m5_rule_engine import _gateway_for
from Api.m6_assessment_contracts import validate_assessment
from Api.m6_assessment_package import verify_mechanism
from Api.m6_assessment_package_v2 import FINAL_REF, SUPPORTED_REFS
from Api.m6_validation_retry import call_and_validate


def evaluate(value, mechanism, mechanism_hash, *, gateway=None):
    verify_mechanism(mechanism, mechanism_hash)
    ref = mechanism.get("ref")
    if ref not in SUPPORTED_REFS:
        raise ValueError("M6_ASSESSMENT_MECHANISM_UNSUPPORTED")
    final_mechanism = ref == FINAL_REF
    if final_mechanism and value["mode"] != "final":
        raise ValueError("M6_MODE_INVALID")
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if len(encoded.encode()) > mechanism["max_input_bytes"]:
        raise ValueError("M6_CONTEXT_LIMIT_EXCEEDED")
    resolved = _gateway_for(mechanism["operation"], gateway)
    if not resolved.enabled:
        raise ValueError("M6_GATEWAY_UNAVAILABLE")
    messages = [
        {"role": "system", "content": mechanism["prompt"] + "\nJSON Schema:\n" + json.dumps(mechanism["schema"], ensure_ascii=False)},
        {"role": "user", "content": encoded},
    ]
    return call_and_validate(
        gateway=resolved, messages=messages, operation=mechanism["operation"],
        routing_key="m6-assessment-v2:" + definition_checksum(value),
        validate=lambda output: validate_assessment(
            output, value, require_current_bases=True, addressed_feedback=final_mechanism,
        ),
        max_attempts=int(mechanism["validation_attempts"]),
        retry_instruction=mechanism["retry_instruction"] if final_mechanism else "",
    )
