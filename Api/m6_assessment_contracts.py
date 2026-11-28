from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Ref(Record):
    kind: Literal["turn", "event", "material", "evidence", "bundle"]
    id: str = Field(min_length=1)
    meaning: str = Field(min_length=1)


class ConfidenceBasis(Record):
    confirmed_features: list[str]
    alternatives_considered: list[str]
    limitations: list[str]
    reliability_protocol_ref: str | None = None


class Uncertainty(Record):
    missing_or_conflicting_feature: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    clarification_needed: str = Field(min_length=1)
    resolution_information: list[str]
    requires_new_independent_action: bool


class TargetAssessment(Record):
    indicator_id: str = Field(min_length=1)
    m2_version: str = Field(min_length=1)
    status: Literal["INTERIM", "ASSESSED", "NO_ASSESSMENT", "TECHNICAL_FAILURE"]
    outcome: Literal["L0", "L1", "L2", "L3", "INSUFFICIENT_EVIDENCE"] | None = None
    descriptor_basis: str | None = None
    rationale: str = Field(min_length=1)
    refs: list[Ref]
    opportunity: Literal["PRESENT", "ABSENT", "UNKNOWN"]
    opportunity_basis: str = Field(min_length=1)
    uncertainty: Uncertainty | None = None
    contradictions: list[str]
    clarification_history: list[str]
    stop_reason: str | None = None
    confidence: ConfidenceBasis

    @model_validator(mode="after")
    def validate_status(self):
        if self.status == "INTERIM":
            if self.outcome is not None:
                raise ValueError("M6_INTERIM_HAS_IA")
        elif self.status == "ASSESSED":
            if self.outcome is None:
                raise ValueError("M6_ASSESSMENT_OUTCOME_REQUIRED")
            if self.outcome == "L0" and self.opportunity != "PRESENT":
                raise ValueError("M6_L0_REQUIRES_OPPORTUNITY")
            if self.outcome == "INSUFFICIENT_EVIDENCE" and self.opportunity != "PRESENT":
                raise ValueError("M6_IE_REQUIRES_OPPORTUNITY")
        elif self.status == "NO_ASSESSMENT":
            if self.outcome is not None or self.opportunity != "ABSENT":
                raise ValueError("M6_NO_IA_REQUIRES_NO_OPPORTUNITY")
        elif self.outcome is not None:
            raise ValueError("M6_TECHNICAL_FAILURE_HAS_PERSON_RESULT")
        if self.outcome in {"L0", "L1", "L2", "L3"} and not self.descriptor_basis:
            raise ValueError("M6_DESCRIPTOR_BASIS_REQUIRED")
        return self


class AssessmentOutput(Record):
    schema_version: Literal[1]
    mode: Literal["interim", "final"]
    targets: list[TargetAssessment]


def _address_schema_issues(error: ValidationError, value: object, target_map: dict) -> None:
    targets = value.get("targets") if isinstance(value, dict) else None
    issues = []
    for item in error.errors(include_input=False, include_url=False):
        path = item["loc"]
        if item["type"] == "extra_forbidden":
            path = (*path[:-1], "<extra>")
        cause = item.get("ctx", {}).get("error")
        code = str(cause) if isinstance(cause, ValueError) else item["type"]
        issue = {"code": code, "path": ".".join(map(str, path)) or "$"}
        if (isinstance(targets, list) and len(path) >= 2 and path[0] == "targets"
                and isinstance(path[1], int) and path[1] < len(targets)):
            target = targets[path[1]]
            indicator = target.get("indicator_id") if isinstance(target, dict) else None
            if isinstance(indicator, str) and indicator in target_map:
                issue["indicator_id"] = indicator
        issues.append(issue)
    error.addressed_validation_issues = issues


def validate_assessment(value: dict, assessment_input: dict, *, require_current_bases: bool = False,
                        addressed_feedback: bool = False) -> dict:
    material = assessment_input["material"]
    target_map = {x["indicator_id"]: x for x in material["indicator_targets"]}
    try:
        output = AssessmentOutput.model_validate(value)
    except ValidationError as exc:
        if addressed_feedback:
            _address_schema_issues(exc, value, target_map)
        raise
    if output.mode != assessment_input["mode"]:
        raise ValueError("M6_MODE_INVALID")
    criteria = {x["id"]: x for x in material["criteria"]}
    returned_ids = {x.indicator_id for x in output.targets}
    if len(output.targets) != len(target_map) or returned_ids != set(target_map):
        error = ValueError("TARGET_SET_MISMATCH")
        missing = sorted(set(target_map) - returned_ids)
        if addressed_feedback and missing:
            error.validation_issues = [
                {"code": "TARGET_SET_MISMATCH", "path": "targets", "indicator_id": indicator, "reason": "missing_target"}
                for indicator in missing
            ]
        raise error
    analysis = assessment_input["evidence_analysis"]
    ids = {
        "turn": {x["turn_id"] for x in material["turns"]},
        "event": {x["event_id"] for x in material["events"]},
        "material": {x["material_id"] for x in material["materials"]},
        "evidence": {x["id"] for x in analysis["evidence"]},
        "bundle": {x["indicator_id"] for x in analysis["bundles"]},
    }
    bundle_map = {x["indicator_id"]: x for x in analysis["bundles"]}
    issues = []

    def reject(code: str, index: int, item: TargetAssessment, field: str, **details):
        if not addressed_feedback:
            raise ValueError(code)
        issues.append({"code": code, "path": f"targets.{index}.{field}", "indicator_id": item.indicator_id, **details})

    for index, item in enumerate(output.targets):
        target = target_map[item.indicator_id]
        if item.m2_version != target["m2_version"] or item.indicator_id not in criteria:
            reject("TARGET_SET_MISMATCH", index, item, "m2_version")
        if assessment_input["mode"] == "interim" and item.status != "INTERIM":
            reject("M6_INTERIM_HAS_IA", index, item, "status")
        if assessment_input["mode"] == "final" and item.status == "INTERIM":
            reject("M6_FINAL_INCOMPLETE", index, item, "status")
        for ref_index, ref in enumerate(item.refs):
            if ref.id not in ids[ref.kind]:
                reject("M6_ASSESSMENT_REFERENCE", index, item, f"refs.{ref_index}.id", kind=ref.kind)
        bundle = bundle_map[item.indicator_id]
        own_evidence = set(bundle["evidence_ids"])
        for ref_index, ref in enumerate(item.refs):
            if ref.id not in ids[ref.kind]:
                continue
            if ((ref.kind == "evidence" and ref.id not in own_evidence)
                    or (require_current_bases and ref.kind == "bundle" and ref.id != item.indicator_id)):
                reject("M6_CROSS_TARGET_REFERENCE", index, item, f"refs.{ref_index}.id", kind=ref.kind)
        if require_current_bases:
            if item.outcome in {"L1", "L2", "L3"}:
                if item.opportunity != "PRESENT":
                    reject("M6_LEVEL_REQUIRES_OPPORTUNITY", index, item, "opportunity")
                if not own_evidence or not any(ref.kind in {"bundle", "evidence"} for ref in item.refs):
                    reason = "missing_own_reference" if own_evidence else "empty_own_bundle"
                    reject("M6_LEVEL_REQUIRES_EVIDENCE", index, item, "refs", reason=reason)
        if item.outcome == "INSUFFICIENT_EVIDENCE" and item.uncertainty is None:
            reject("M6_IE_UNCERTAINTY_REQUIRED", index, item, "uncertainty")
        if item.status == "NO_ASSESSMENT" and item.uncertainty is None:
            reject("M6_NO_IA_REASON_REQUIRED", index, item, "uncertainty")
        if item.status == "TECHNICAL_FAILURE" and item.uncertainty is None:
            reject("M6_TECHNICAL_FAILURE_REASON_REQUIRED", index, item, "uncertainty")
        if item.outcome == "L0" and not any(ref.kind in {"turn", "event"} for ref in item.refs):
            reject("M6_L0_BOUNDARY_REQUIRED", index, item, "refs")
    if issues:
        error = ValueError(issues[0]["code"])
        error.validation_issues = issues
        raise error
    return output.model_dump()


class CreateAssessmentRequest(Record):
    evidence_revision_id: str = Field(min_length=1)
    mechanism_ref: Literal["m6_indicator_assessment/1.0.0"]
    idempotency_key: str = Field(min_length=1, max_length=200)
    synthetic_material_confirmed: Literal[True]
