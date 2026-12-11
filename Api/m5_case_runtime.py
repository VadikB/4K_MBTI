"""Техническая сборка и допуск M5 v2 без выбора последовательности M7."""

from __future__ import annotations

import hashlib

import json

import re

from copy import deepcopy

from typing import Any

from uuid import UUID

from Api.assessment_case_contracts import (
    AdmissionDecisionV2,
    AssessmentSituationV2,
    C34ExecutionEnvelope,
    CaseVersionV2,
    CaseVersionV3,
    CaseVersionV4,
    PreparedCaseV4,
    QAEvidenceV2,
    VersionRef,
    validate_case_version,
)

def canonical_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()

def checksum(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()

def evaluate_admission(case: CaseVersionV2, evidence: list[QAEvidenceV2], policy: dict) -> AdmissionDecisionV2:
    reasons: list[str] = []
    if case.status not in policy["allowed_case_statuses"]:
        reasons.append(f"case_status:{case.status}")
    if case.unresolved_decisions:
        reasons.extend(f"unresolved:{x}" for x in case.unresolved_decisions)
    by_scope = {x.scope: x for x in evidence}
    for scope in policy["required_evidence_scopes"]:
        item = by_scope.get(scope)
        if item is None:
            reasons.append(f"missing_evidence:{scope}")
        elif item.result != "PASS":
            reasons.append(f"evidence_{item.result.lower()}:{scope}")
    return AdmissionDecisionV2(
        admitted=not reasons,
        code="ADMITTED" if not reasons else (
            "CASE_NOT_ADMITTED" if any(x.startswith(("case_status", "unresolved", "missing_evidence:case_", "evidence_not_run:case_", "evidence_fail:case_")) for x in reasons)
            else "AS_NOT_ADMITTED"
        ),
        reasons=reasons,
    )
