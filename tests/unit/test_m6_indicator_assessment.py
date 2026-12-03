import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from Api.assessment_configuration import definition_checksum
from Api.m6_assessment_contracts import validate_assessment
from Api.m6_assessment_package import load_mechanism, verify_mechanism
from Api.m6_assessment_package_v2 import FINAL_REF, load_mechanism as load_versioned_mechanism
from Api.m6_assessment_service import evaluate
from Api.m6_assessment_service_v2 import evaluate as evaluate_versioned

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


def assessment_input(name="independent", mode="final"):
    candidate=json.loads((ROOT/f"tests/fixtures/m6_gc/v1/candidates/{name}.json").read_text())
    material=copy.deepcopy(candidate["material"]);material["mode"]="final_as" if mode=="final" else "interim"
    return {"schema_version":1,"mode":mode,"evidence_revision_id":"ev-revision","evidence_hash":"a"*64,
        "handoff_id":"handoff","handoff_checksum":"b"*64,"boundary_sequence":max(
            [x["sequence_no"] for x in material["turns"]+material["events"]],default=0),
        "material":material,"evidence_analysis":candidate["draft_analysis"]}


def confidence():
    return {"confirmed_features":["synthetic candidate"],"alternatives_considered":[],
            "limitations":["not independently approved"],"reliability_protocol_ref":None}


def final_output(value, default="L1"):
    targets = [{
        "indicator_id":target["indicator_id"],"m2_version":target["m2_version"],"status":"ASSESSED",
        "outcome":default,"descriptor_basis":"candidate descriptor basis","rationale":"candidate rationale",
        "refs":[{"kind":"bundle","id":target["indicator_id"],"meaning":"entire bundle"}],
        "opportunity":"PRESENT","opportunity_basis":"synthetic opportunity","uncertainty":None,
        "contradictions":[],"clarification_history":[],"stop_reason":"AS closed","confidence":confidence()
    } for target in value["material"]["indicator_targets"]]
    empty_bundles = {bundle["indicator_id"] for bundle in value["evidence_analysis"]["bundles"]
                     if not bundle["evidence_ids"]}
    if default == "L1":
        for target in targets:
            if target["indicator_id"] in empty_bundles:
                target.update(outcome="INSUFFICIENT_EVIDENCE", descriptor_basis=None, uncertainty=uncertainty())
    return {"schema_version":1,"mode":"final","targets":targets}


def uncertainty():
    return {"missing_or_conflicting_feature":"specific feature is unresolved","impact":"no L0-L3 is justified",
            "clarification_needed":"clarify the existing action","resolution_information":["neutral explanation"],
            "requires_new_independent_action":False}


def test_final_distinguishes_level_ie_and_no_assessment_with_empty_bundle():
    value=assessment_input("no_opportunity")
    output=final_output(value)
    output["targets"][0].update(status="ASSESSED",outcome="INSUFFICIENT_EVIDENCE",descriptor_basis=None,
        uncertainty=uncertainty(),refs=[{"kind":"bundle","id":output["targets"][0]["indicator_id"],"meaning":"empty EB"}])
    output["targets"][1].update(status="NO_ASSESSMENT",outcome=None,descriptor_basis=None,opportunity="ABSENT",
        opportunity_basis="scenario contained no opportunity",uncertainty=uncertainty())
    result=validate_assessment(output,value)
    assert result["targets"][0]["outcome"]=="INSUFFICIENT_EVIDENCE"
    assert result["targets"][1]["status"]=="NO_ASSESSMENT"


def test_interim_never_contains_indicator_assessment():
    value=assessment_input(mode="interim")
    output=final_output(value);output["mode"]="interim"
    for item in output["targets"]:
        item.update(status="INTERIM",outcome=None,descriptor_basis=None,uncertainty=uncertainty())
    assert all(x["status"]=="INTERIM" for x in validate_assessment(output,value)["targets"])
    output["targets"][0].update(status="ASSESSED",outcome="L1",descriptor_basis="bad final")
    with pytest.raises((ValueError,ValidationError),match="INTERIM"):
        validate_assessment(output,value)


def test_l0_requires_opportunity_and_real_boundary_reference():
    value=assessment_input()
    output=final_output(value,"L0")
    with pytest.raises(ValueError,match="BOUNDARY"):
        validate_assessment(output,value)
    first=value["material"]["turns"][0]["turn_id"]
    output["targets"][0]["refs"].append({"kind":"turn","id":first,"meaning":"checked nonperformance boundary"})
    for item in output["targets"][1:]:
        item.update(outcome="INSUFFICIENT_EVIDENCE", descriptor_basis=None, uncertainty=uncertainty())
    assert validate_assessment(output,value)["targets"][0]["outcome"]=="L0"


def test_cross_indicator_evidence_reference_is_rejected():
    value=assessment_input()
    output=final_output(value)
    evidence=value["evidence_analysis"]["evidence"]
    if len(evidence)<2: pytest.skip("candidate has fewer than two evidence records")
    foreign=next(x for x in evidence if x["indicator_id"]!=output["targets"][0]["indicator_id"])
    output["targets"][0]["refs"].append({"kind":"evidence","id":foreign["id"],"meaning":"foreign"})
    with pytest.raises(ValueError,match="CROSS_TARGET"):
        validate_assessment(output,value)


@pytest.mark.parametrize(("outcome", "opportunity"), [
    ("L1", "ABSENT"), ("L2", "UNKNOWN"), ("L3", "ABSENT"),
])
def test_positive_level_requires_actual_opportunity(outcome, opportunity):
    value = assessment_input()
    output = final_output(value)
    output["targets"][0].update(outcome=outcome, opportunity=opportunity)
    with pytest.raises(ValueError, match="M6_LEVEL_REQUIRES_OPPORTUNITY"):
        validate_assessment(output, value, require_current_bases=True)


def test_positive_level_requires_an_own_evidence_reference():
    value = assessment_input()
    output = final_output(value)
    observed, empty = output["targets"][:2]
    observed["refs"] = []
    with pytest.raises(ValueError, match="M6_LEVEL_REQUIRES_EVIDENCE"):
        validate_assessment(output, value, require_current_bases=True)
    observed["refs"] = empty["refs"]
    with pytest.raises(ValueError, match="M6_CROSS_TARGET_REFERENCE"):
        validate_assessment(output, value, require_current_bases=True)
    observed["refs"] = [{"kind":"evidence", "id":"ev2", "meaning":"actual manifestation"}]
    assert validate_assessment(output, value, require_current_bases=True)["targets"][0]["outcome"] == "L1"
    empty.update(outcome="L1", descriptor_basis="unsubstantiated", uncertainty=None)
    with pytest.raises(ValueError, match="M6_LEVEL_REQUIRES_EVIDENCE"):
        validate_assessment(output, value, require_current_bases=True)
    assert validate_assessment(output, value)["targets"][1]["outcome"] == "L1"


def test_mixed_final_package_keeps_target_technical_failure_out_of_person_result():
    value=assessment_input();output=final_output(value)
    output["targets"][0].update(status="TECHNICAL_FAILURE",outcome=None,descriptor_basis=None,
        opportunity="UNKNOWN",uncertainty=uncertainty(),rationale="provider target decoding failed")
    result=validate_assessment(output,value)
    assert result["targets"][0]["outcome"] is None
    output["targets"][0]["outcome"]="L0"
    with pytest.raises((ValueError,ValidationError),match="TECHNICAL_FAILURE"):
        validate_assessment(output,value)


def test_package_snapshot_and_gateway_validation():
    value=assessment_input();output=final_output(value);mechanism=load_mechanism("m6_indicator_assessment/1.0.0")
    digest=definition_checksum(mechanism);verify_mechanism(mechanism,digest)
    assert "поставь L3" not in mechanism["prompt"] or "не изменяют" in mechanism["prompt"]
    class Gateway:
        enabled=True
        def chat(self,messages,**kwargs):
            assert "RoleSkillTargetProfile" in messages[0]["content"]
            return json.dumps(output,ensure_ascii=False)
    result,trace=evaluate(value,mechanism,digest,gateway=Gateway())
    assert result["mode"]=="final" and trace["identity_status"]=="sent_matches_snapshot"


def test_current_mechanism_requires_no_assessment_reason():
    from Api.m6_assessment_package_v2 import load_mechanism as load_current
    mechanism = load_current()
    assert mechanism["manifest"]["version"] == "1.0.1"
    assert mechanism["manifest"]["supersedes"] == "m6_indicator_assessment/1.0.0"
    assert "NO_ASSESSMENT" in mechanism["prompt"] and "uncertainty" in mechanism["prompt"]
    assert mechanism["operation"]["provider_contract"]["version"] == "1.0.0"
    assert mechanism["operation"]["thinking"] == {"type": "disabled"}
    verify_mechanism(mechanism, definition_checksum(mechanism))


def test_current_mechanism_retries_rejected_json_without_coercion():
    from Api.m6_assessment_package_v2 import load_mechanism as load_current
    from Api.m6_assessment_service_v2 import evaluate as evaluate_current
    value = assessment_input()
    expected = final_output(value)
    mechanism = load_current()
    class Gateway:
        enabled = True
        calls = 0
        def chat(self, messages, **kwargs):
            self.calls += 1
            return "{" if self.calls == 1 else json.dumps(expected, ensure_ascii=False)
    gateway = Gateway()
    result, trace = evaluate_current(value, mechanism, definition_checksum(mechanism), gateway=gateway)
    assert result["mode"] == "final" and gateway.calls == 2
    assert [x["status"] for x in trace["validation_attempts"]] == ["rejected", "accepted"]


class FinalReplies:
    enabled = True

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def chat(self, messages, **_kwargs):
        self.requests.append(messages)
        response = next(self.responses)
        return response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)


@pytest.mark.parametrize("first_response", ["valid", "invalid_json", "missing_own_reference", "missing_descriptor"])
def test_final_mechanism_preserves_target_basis_and_outcomes_through_retry(first_response):
    value = assessment_input()
    expected = final_output(value)
    observed, nonperformance, no_opportunity = expected["targets"][:3]
    turn = value["material"]["turns"][0]["turn_id"]
    observed.update(outcome="L2", refs=[{"kind": "evidence", "id": "ev2", "meaning": "specific manifestation"}])
    nonperformance.update(outcome="L0", descriptor_basis="nonperformance", uncertainty=None,
                          refs=[{"kind": "turn", "id": turn, "meaning": "checked nonperformance boundary"}])
    no_opportunity.update(status="NO_ASSESSMENT", outcome=None, opportunity="ABSENT")
    only_turn = copy.deepcopy(expected)
    only_turn["targets"][0]["refs"] = [{"kind": "turn", "id": turn, "meaning": "context"}]
    missing_descriptor = copy.deepcopy(expected)
    missing_descriptor["targets"][0]["descriptor_basis"] = None
    responses = {"valid": (expected,), "invalid_json": ("{", expected),
                 "missing_own_reference": (only_turn, expected), "missing_descriptor": (missing_descriptor, expected)}
    gateway = FinalReplies(*responses[first_response])
    mechanism = load_versioned_mechanism(FINAL_REF)
    result, trace = evaluate_versioned(value, mechanism, definition_checksum(mechanism), gateway=gateway)

    assert result == expected
    assert len(gateway.requests) == len(responses[first_response])
    assert "evidence_analysis.bundles" in gateway.requests[0][0]["content"]
    assert json.loads(gateway.requests[0][1]["content"]) == value
    if first_response != "valid":
        assert gateway.requests[1][:2] == gateway.requests[0]
        feedback = gateway.requests[1][-1]["content"]
        assert mechanism["retry_instruction"] in feedback
        rejected = trace["validation_attempts"][0]
        if first_response == "invalid_json":
            assert rejected["error_code"] == "M6_INVALID_JSON"
        elif first_response == "missing_descriptor":
            assert rejected["validation_errors"] == [{
                "code": "M6_DESCRIPTOR_BASIS_REQUIRED", "indicator_id": observed["indicator_id"], "path": "targets.0",
            }]
        else:
            assert rejected["validation_errors"] == [{
                "code": "M6_LEVEL_REQUIRES_EVIDENCE", "indicator_id": observed["indicator_id"],
                "path": "targets.0.refs", "reason": "missing_own_reference",
            }]
            assert observed["indicator_id"] in feedback
    assert trace["validation_attempts"][-1]["status"] == "accepted"


@pytest.mark.parametrize(("ref_kind", "ref_id", "target_index", "code"), [
    ("turn", None, 0, "M6_LEVEL_REQUIRES_EVIDENCE"),
    ("evidence", "ev1", 0, "M6_CROSS_TARGET_REFERENCE"),
    ("bundle", "K1.I16", 0, "M6_CROSS_TARGET_REFERENCE"),
    ("evidence", "invented", 0, "M6_ASSESSMENT_REFERENCE"),
    ("bundle", "K1.I16", 1, "M6_LEVEL_REQUIRES_EVIDENCE"),
])
def test_final_mechanism_rejects_persistent_invalid_bases(ref_kind, ref_id, target_index, code):
    value = assessment_input()
    rejected = final_output(value)
    target = rejected["targets"][target_index]
    refs = [{"kind": ref_kind, "id": ref_id or value["material"]["turns"][0]["turn_id"], "meaning": "test"}]
    if ref_kind == "turn":
        refs.append({"kind": "material", "id": value["material"]["materials"][0]["material_id"], "meaning": "test"})
    target.update(outcome="L2", descriptor_basis="synthetic descriptor", uncertainty=None, refs=refs)
    gateway = FinalReplies(rejected, rejected)
    mechanism = load_versioned_mechanism(FINAL_REF)
    with pytest.raises(ValueError, match=code) as failure:
        evaluate_versioned(value, mechanism, definition_checksum(mechanism), gateway=gateway)
    assert len(gateway.requests) == 2
    for attempt in failure.value.ai_trace["validation_attempts"]:
        assert attempt["status"] == "rejected"
        assert attempt["validation_errors"][0]["indicator_id"] == target["indicator_id"]
    assert code in gateway.requests[1][-1]["content"]


@pytest.mark.parametrize(("fixture", "outcome"), [
    ("independent", "L0"),
    ("independent", "INSUFFICIENT_EVIDENCE"),
    ("no_opportunity", None),
])
def test_final_retry_requests_a_real_l0_boundary_or_a_supported_reassessment(fixture, outcome):
    value = assessment_input(fixture)
    rejected = final_output(value)
    target = rejected["targets"][0]
    target.update(outcome="L0", descriptor_basis="specific L0 descriptor", uncertainty=None)
    expected = copy.deepcopy(rejected)
    revised = expected["targets"][0]
    if outcome == "L0":
        turn = next(fragment["turn_id"] for fragment in value["evidence_analysis"]["fragments"]
                    if fragment["id"] == "f2")
        revised["refs"].append({"kind": "turn", "id": turn, "meaning": "observed nonperformance"})
    elif outcome == "INSUFFICIENT_EVIDENCE":
        revised.update(outcome=outcome, descriptor_basis=None, uncertainty=uncertainty())
    else:
        revised.update(status="NO_ASSESSMENT", opportunity="ABSENT", outcome=None,
                       descriptor_basis=None, uncertainty=uncertainty())
    gateway = FinalReplies(rejected, expected)
    mechanism = load_versioned_mechanism(FINAL_REF)
    result, trace = evaluate_versioned(value, mechanism, definition_checksum(mechanism), gateway=gateway)

    assert result == expected
    assert result["targets"][1:] == rejected["targets"][1:]
    assert [item["status"] for item in trace["validation_attempts"]] == ["rejected", "accepted"]
    assert trace["validation_attempts"][0]["validation_errors"] == [{
        "code": "M6_L0_BOUNDARY_REQUIRED", "path": "targets.0.refs", "indicator_id": target["indicator_id"],
    }]
    feedback = gateway.requests[1][-1]["content"]
    assert gateway.requests[1][:2] == gateway.requests[0]
    assert "id равен turn_id" in feedback and "id равен event_id" in feedback
    assert "INSUFFICIENT_EVIDENCE" in feedback and "NO_ASSESSMENT" in feedback
    if fixture == "independent":
        assert next(fragment["turn_id"] for fragment in value["evidence_analysis"]["fragments"]
                    if fragment["id"] == "f2") in feedback
        assert next(fragment["turn_id"] for fragment in value["evidence_analysis"]["fragments"]
                    if fragment["id"] == "f1") not in feedback


@pytest.mark.parametrize("invented_ref", [False, True])
def test_final_retry_still_rejects_l0_without_an_existing_turn_or_event(invented_ref):
    value = assessment_input()
    rejected = final_output(value)
    rejected["targets"][0].update(outcome="L0", uncertainty=None)
    retry = copy.deepcopy(rejected)
    if invented_ref:
        retry["targets"][0]["refs"].append({"kind": "turn", "id": "invented", "meaning": "no such turn"})
    gateway = FinalReplies(rejected, retry)
    mechanism = load_versioned_mechanism(FINAL_REF)
    code = "M6_ASSESSMENT_REFERENCE" if invented_ref else "M6_L0_BOUNDARY_REQUIRED"

    with pytest.raises(ValueError, match=code) as failure:
        evaluate_versioned(value, mechanism, definition_checksum(mechanism), gateway=gateway)

    assert [item["error_code"] for item in failure.value.ai_trace["validation_attempts"]] == [
        "M6_L0_BOUNDARY_REQUIRED", code,
    ]
