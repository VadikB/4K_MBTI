from __future__ import annotations

import json

from Api.assessment_configuration import definition_checksum
from Api.llm.frozen_transport import _gateway_for
from Api.m6_assessment_contracts import validate_assessment
from Api.m6_assessment_package import verify_mechanism
from Api.m6_assessment_package_v2 import FINAL_REF, SUPPORTED_REFS
from Api.m6_validation_retry import call_and_validate


def _l0_retry_feedback(value: dict, issues: list[dict]) -> str:
    indicators = [issue["indicator_id"] for issue in issues if issue["code"] == "M6_L0_BOUNDARY_REQUIRED"]
    if not indicators:
        return ""
    analysis = value["evidence_analysis"]
    participant_turn_ids = {turn["turn_id"] for turn in value["material"]["turns"]
                            if turn["speaker_type"] == "assessee"}
    fragment_turns = {fragment["id"]: fragment["turn_id"] for fragment in analysis["fragments"]
                      if fragment["turn_id"] in participant_turn_ids}
    source_turns = {
        indicator: sorted({
            fragment_turns[fragment_id]
            for evidence in analysis["evidence"] if evidence["indicator_id"] == indicator
            for fragment_id in evidence["fragment_ids"] if fragment_id in fragment_turns
        })
        for indicator in indicators
    }
    return (
        "\nПовтори проверку L0 для указанных в ошибке индикаторов. "
        "Проверь по исходным данным, была ли реальная возможность самостоятельного действия "
        "и доказано ли невыполнение по точному дескриптору L0 на проверенном участке. "
        "Если L0 подтверждён, в refs добавь реальный turn из material.turns (id равен turn_id) "
        "или event из material.events (id равен event_id), по которому это установлено. "
        "В meaning укажи, что именно подтверждает ссылка. Сама по себе ссылка на bundle, evidence, "
        "материал или формальное завершение ситуации основания L0 не даёт. "
        "Ходы участника из уже связанного Evidence перечислены для повторной проверки. "
        + json.dumps(source_turns, ensure_ascii=False, separators=(",", ":"))
        + ". Отсутствие этих ходов в списке не определяет исход. "
        "Если L0 не подтверждён, заново обоснуй исход по исходным правилам. При реально возникшей "
        "возможности, когда уровень нельзя установить, используй INSUFFICIENT_EVIDENCE с конкретной "
        "uncertainty. Если возможность не возникла и других оснований нет, укажи NO_ASSESSMENT "
        "с opportunity=ABSENT, outcome=null и причиной в uncertainty. "
        "Сохрани остальные обоснованные решения и их ссылки. Не подставляй произвольные ссылки и уровни."
    )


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
        retry_feedback=(lambda issues: _l0_retry_feedback(value, issues)) if final_mechanism else None,
    )
