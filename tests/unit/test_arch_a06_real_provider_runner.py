import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.passport_as_fixture import synthetic_as
from Api.llm.contracts import LlmGatewayError

from scripts.run_arch_a06_real_provider_matrix import MATRIX, require_external_output, safe_error_code, select_rows


class ControlledGateway:
    enabled = True

    def chat_with_trace(self, messages, **kwargs):
        payload = json.loads(next(item["content"] for item in reversed(messages) if item["role"] == "user"))
        if ":generation:" in kwargs["routing_key"]:
            content = json.dumps(synthetic_as(payload), ensure_ascii=False)
        else:
            required = ((payload.get("applicability_plan") or {}).get("required_checks")
                        or payload["protected_checks"])
            content = json.dumps({"candidate_checksum": payload.get("candidate_checksum"), "checks": [{
                "check_id": item["check_id"], "status": "PASS", "reason": "controlled",
                "findings": [], "adversarial_review": {
                    "candidate_conflicts": [], "resolution": "controlled",
                },
            } for item in required]}, ensure_ascii=False)
        return SimpleNamespace(
            content=content,
            sent={"provider": "controlled", "parameters": kwargs},
            provider={"finish_reason": "stop", "request_id": kwargs["routing_key"]},
        )


def test_output_must_be_outside_repository():
    with pytest.raises(ValueError, match="A06_OUTPUT_MUST_BE_OUTSIDE_REPOSITORY"):
        require_external_output(Path(__file__).resolve().parents[2] / "evidence")


def test_default_selection_is_one_row_and_all_is_explicit():
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))
    assert [row["id"] for row in select_rows(matrix, [], False)] == ["A06.C01.SALES"]
    assert len(select_rows(matrix, [], True)) == 27


def test_provider_error_details_are_not_persisted():
    assert safe_error_code(ValueError("M6_CONTEXT_REFERENCE")) == "M6_CONTEXT_REFERENCE"
    assert safe_error_code(RuntimeError("provider body: synthetic content")) == "DETAILS_REDACTED"
