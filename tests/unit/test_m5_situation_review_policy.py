import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from Api import m5_functional_generation_service as generation
from Api import m5_situation_review_policy as policy
from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import CHECKSUM_KIND, SCHEMA_VERSION, checksum
from Api.llm.contracts import LlmGatewayError
from tests.unit.test_m5_review_clarification import AUTHORITY, ClarifyingGateway, fixed_spec02, pilot_cases


class ReviewGateway(ClarifyingGateway):
    def __init__(self, *, reject=(), incomplete=False, transport=None, repair=None):
        super().__init__(role=None)
        self.reject = reject
        self.incomplete = incomplete
        self.transport = transport
        self.repair = repair

    def chat_with_trace(self, messages, **kwargs):
        key = kwargs["routing_key"]
        if self.transport == "missing" and ":tester:01:" in key:
            raise LlmGatewayError("Synthetic timeout", sent={"messages": messages})
        if self.transport == "invalid" and ":tester:01:" in key:
            return SimpleNamespace(content="{", sent={"messages": messages}, provider={})
        if self.transport == "truncated" and ":tester:01:" in key:
            raise LlmGatewayError("Synthetic truncation", sent={"messages": messages},
                                  provider={"finish_reason": "length"}, response_content='{"checks":[')
        if self.repair == "missing" and ":generation:repair:" in key:
            raise LlmGatewayError("Synthetic timeout", sent={"messages": messages})
        response = super().chat_with_trace(messages, **kwargs)
        if self.repair == "changed" and ":generation:repair:" in key:
            candidate = json.loads(response.content)
            candidate["Название"] += " · уточнённая редакция"
            response.content = json.dumps(candidate, ensure_ascii=False)
        return response

    def review_response(self, routing, payload, checks):
        dispatch = payload["review_dispatch"]
        role = dispatch["reviewer"]
        if (role in self.reject or (self.incomplete and role == "tester")) and dispatch["round"] == 1:
            for row in checks:
                if row["check_id"] == AUTHORITY:
                    finding = {"code": "AUTHORITY_BLOCKER", "severity": "blocking", "paths": row["evidence_paths"],
                               "reason": "Синтетическое замечание о мандате участника."}
                    if not self.incomplete:
                        finding["requirement_ref"] = AUTHORITY
                    row.update(status="FAIL", reason=finding["reason"], findings=[finding])
        return super().review_response(routing, payload, checks)


@pytest.mark.parametrize(("gateway_args", "expected"), [
    ({}, "PASS"),
    ({"reject": ("tester",)}, "FAIL"),
    ({"reject": ("challenger",)}, "FAIL"),
    ({"reject": ("tester", "challenger")}, "FAIL"),
    ({"incomplete": True}, "INCOMPLETE"),
    ({"transport": "missing"}, "INCOMPLETE"),
    ({"transport": "invalid"}, "INCOMPLETE"),
    ({"transport": "truncated"}, "INCOMPLETE"),
    ({"reject": ("tester",), "repair": "missing"}, "FAIL"),
])
def test_modes_keep_the_same_role_results_and_standard_verdict(fixed_spec02, gateway_args, expected):
    standard = generation.prepare(fixed_spec02, ReviewGateway(**gateway_args))
    advisory = generation.prepare(fixed_spec02, ReviewGateway(**gateway_args), admission_rule=policy.rule("advisory"))
    assert standard["candidate_checksum"] == advisory["candidate_checksum"]
    for key in ("independent_checks", "review_statuses", "aggregation"):
        assert standard["tester"][key] == advisory["tester"][key]
    assert standard["admission_decision"]["standard"] == advisory["admission_decision"]["standard"]
    assert standard["tester"]["aggregation"]["status"] == expected
    assert standard["admitted_for_participant"] is (expected == "PASS")
    assert advisory["admission_decision"]["actual"] == {
        "admitted": True, "reason": "STANDARD_RULE_PASSED" if expected == "PASS" else "ADVISORY_REVIEW",
    }

    trace = json.loads(json.dumps(generation.build_persistence_trace(fixed_spec02, advisory)))
    functional_gate(trace, operation_id=fixed_spec02["operation_id"])
    calls = trace["tester"]["provider_operation"]["batches"][0]["calls"]
    if gateway_args.get("transport") == "missing":
        assert calls[0]["call_error"] == "PROVIDER_CALL_UNAVAILABLE"
        assert trace["tester"]["review_statuses"]["challenger"] == "PASS"
    if gateway_args.get("transport") == "invalid":
        assert [call["response_content"] for call in calls] == ["{", "{"]
    if gateway_args.get("transport") == "truncated":
        assert calls[0]["partial_response_content"] == '{"checks":['
        assert calls[0]["provider"]["finish_reason"] == "length"
    if gateway_args.get("incomplete"):
        raw = json.loads(calls[0]["response_content"])
        finding, = next(row["findings"] for row in raw["checks"] if row["check_id"] == AUTHORITY)
        assert "requirement_ref" not in finding
        assert trace["tester"]["aggregation"]["verification_errors"][0]["reviewer"] == "tester"


def test_repair_keeps_the_original_finding_and_links_both_checked_versions(fixed_spec02):
    result = generation.prepare(fixed_spec02, ReviewGateway(reject=("tester",), repair="changed"),
                                admission_rule=policy.rule("advisory"))
    repair = result["repair"]
    assert repair["original_candidate_checksum"] == generation.checksum(repair["original_candidate_as"])
    assert repair["original_candidate_checksum"] != result["candidate_checksum"]
    assert repair["original_tester"]["aggregation"]["blocking_failures"][0]["reviewer"] == "tester"
    assert repair["original_deterministic_validation"]["status"] == result["deterministic_validation"]["status"] == "PASS"
    assert result["tester"]["aggregation"]["status"] == "PASS"
    assert result["admission_decision"]["checked_version"]["checksum"] == result["candidate_checksum"]
    trace = generation.build_persistence_trace(fixed_spec02, result)
    functional_gate(trace, operation_id=fixed_spec02["operation_id"])


@pytest.mark.parametrize("error", [ValueError, RuntimeError])
def test_compilation_failure_and_reviewer_refusal_both_remain_blocking(fixed_spec02, monkeypatch, error):
    def cannot_compile(*args, **kwargs):
        raise error("SYNTHETIC_COMPILATION_ERROR")

    monkeypatch.setattr("Api.m5_battery_contract.compile_candidate", cannot_compile)
    result = generation.prepare(fixed_spec02, ReviewGateway(reject=("challenger",)),
                                admission_rule=policy.rule("advisory"))
    assert result["repair"]["outcome"] == "UNCHANGED_CANDIDATE"
    assert result["tester"]["aggregation"]["blocking_failures"][0]["reviewer"] == "challenger"
    assert result["admission_decision"]["server_failures"] == [{
        "stage": "compilation", "code": "M5_FUNCTIONAL_COMPILATION_FAILED", "error": "SYNTHETIC_COMPILATION_ERROR",
    }]
    assert result["admission_decision"]["actual"] == {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
    assert result["compiled_case"] is None


def test_readiness_does_not_accept_an_advisory_decision_under_an_unmarked_cycle(fixed_spec02):
    result = generation.prepare(fixed_spec02, ReviewGateway(reject=("tester",)),
                                admission_rule=policy.rule("advisory"))
    trace = generation.build_persistence_trace(fixed_spec02, result, cycle_id="original-cycle")
    with pytest.raises(ValueError, match="AS_NOT_ADMITTED"):
        functional_gate(trace, cycle={"cycle_id": "original-cycle"})
    manifest = {"schema_version": SCHEMA_VERSION, "canonicalization": CHECKSUM_KIND,
                "runtime_refs": {policy.RULE_KEY: policy.rule("advisory")}}
    with pytest.raises(ValueError, match="AS_SCOPE_MISMATCH"):
        functional_gate(trace, cycle={"cycle_id": "another-cycle", "execution_manifest_json": manifest,
                                      "execution_manifest_checksum": checksum(manifest)})
    corrupt = deepcopy(trace)
    corrupt["tester"]["independent_checks"]["tester"][0]["reason"] = "Подменённый результат"
    with pytest.raises(ValueError, match="REVIEW_RESULTS_MISMATCH"):
        functional_gate(corrupt)


def test_readiness_can_replay_an_advisory_receipt_from_before_the_transport_reason(fixed_spec02):
    result = generation.prepare(fixed_spec02, ReviewGateway(transport="missing"),
                                admission_rule=policy.rule("advisory"))
    trace = generation.build_persistence_trace(fixed_spec02, result)
    trace["admission_decision"].pop("schema_version")
    trace["admission_decision"]["standard"].pop("reason")
    functional_gate(trace, operation_id=fixed_spec02["operation_id"])
