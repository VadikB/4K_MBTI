from dataclasses import replace

import pytest
from pydantic import ValidationError

from Api.assessment_configuration import LEGACY_METHODOLOGY_DEFINITION, definition_checksum
from Api.assessment_evaluation_repository import assessment_evaluation_result_repository
from Api.assessment_evaluator_contracts import CompetencyEvaluationInputBuilder
from Api.deepseek_client import deepseek_client
from Api.config import settings
from Api.snapshot_integrity import bind_execution_snapshot, snapshot_checksum


def snapshot() -> dict:
    agent_definitions = {}
    for competency in LEGACY_METHODOLOGY_DEFINITION["competencies"]:
        code = competency["code"]
        definition = {
            "schema_version": 1,
            "code": code,
            "version": 1,
            "competency_code": code,
            "instruction_markdown": f"Оцени компетенцию {code}.",
            "input_contract": {"code": "competency_evaluation_input", "version": 1},
            "output_contract": {"code": "competency_evaluation_output", "version": 1},
            "executor": {"code": competency["evaluator"], "version": competency["evaluator_version"]},
            "runtime": {"mode": "legacy_adapter"},
        }
        agent_definitions[code] = {
            "id": len(agent_definitions) + 1,
            "code": code,
            "name": code,
            "version": 1,
            "checksum": definition_checksum(definition),
            "definition": definition,
        }
    return bind_execution_snapshot({
        "schema_version": 1,
        "methodology": {
            "code": "competencies_4k",
            "version": 1,
            "definition": LEGACY_METHODOLOGY_DEFINITION,
        },
        "prompts": {"agent_definitions": agent_definitions},
    }, user_id=7)




def skill_material(*, session_case_id: int = 31) -> dict:
    return {
        "skill_id": 11,
        "competency_skill_id": 21,
        "skill_code": "active_listening",
        "skill_name": "Активное слушание",
        "competency_name": "Коммуникация",
        "rubric": {
            "L2": {
                "level_name": "Продвинутый",
                "knowledge_text": "Понимает ожидания сторон",
                "skill_text": "Задает уточняющие вопросы",
                "behavior_text": "Проверяет понимание",
            }
        },
        "cases": [
            {
                "session_case_id": session_case_id,
                "case_registry_id": 41,
                "user_text": "Сначала уточню ожидания.",
                "expected_artifact_code": "questions_summary",
                "expected_artifact": "Список вопросов",
                "answer_structure_hint": "Вопросы и резюме",
                "constraints_text": "",
                "clarifying_questions": "",
                "required_response_blocks": [
                    {"block_code": "questions", "block_name": "Уточняющие вопросы"}
                ],
                "methodical_red_flags": [],
                "skill_evidence": [
                    {
                        "related_response_block_code": "questions",
                        "evidence_description": "Уточняет ожидания",
                        "expected_signal": "задает вопросы",
                    }
                ],
                "is_refusal_case": False,
            }
        ],
    }


def universal_input():
    frozen_snapshot = snapshot()
    bundle = frozen_snapshot["prompts"]["agent_definitions"]["communication"]
    definition = bundle["definition"]
    definition["runtime"] = {
        "mode": "universal_llm",
        "model_profile": "assessment_strict",
        "temperature": 0,
        "max_attempts": 2,
        "timeout_seconds": 30,
        "max_output_tokens": 1200,
        "fallback": "fail",
    }
    bundle["checksum"] = definition_checksum(definition)

    class MaterialProvider:
        def load_evaluation_materials(self, **_kwargs):
            return {"profile": {}, "rules": []}, [skill_material()]

    return CompetencyEvaluationInputBuilder().build(
        snapshot=frozen_snapshot,
        session_id=42,
        user_id=7,
        competency=LEGACY_METHODOLOGY_DEFINITION["competencies"][0],
        connection=object(),
        agent=MaterialProvider(),
    )


def universal_output_payload(*, source_case_id: int = 31) -> dict:
    return {
        "contract_version": 1,
        "competency_code": "communication",
        "component_code": "evaluation.communication",
        "component_version": 1,
        "status": "evaluated",
        "assessments": [
            {
                "skill_id": 11,
                "competency_skill_id": 21,
                "skill_code": "active_listening",
                "skill_name": "Активное слушание",
                "competency_name": "Коммуникация",
                "level_code": "L1",
                "level_name": "Базовый",
                "rubric_match_scores": {"L1": 1, "L2": 0, "L3": 0},
                "structural_elements": {"has_questions": True},
                "red_flags": [],
                "found_evidence": [{"reference": "case:31", "observation": "Уточняет ожидания"}],
                "detected_required_blocks": ["questions"],
                "missing_required_blocks": [],
                "block_coverage_percent": 100,
                "rationale": "Есть базовое проявление навыка.",
                "evidence_excerpt": "Сначала уточню ожидания.",
                "source_session_case_ids": [source_case_id],
            }
        ],
        "case_analyses": [],
    }


@pytest.mark.unit
def test_input_builder_uses_frozen_methodology_identity() -> None:
    competency = LEGACY_METHODOLOGY_DEFINITION["competencies"][0]

    result = CompetencyEvaluationInputBuilder().build(
        snapshot=snapshot(),
        session_id=42,
        user_id=7,
        competency=competency,
    )

    assert result.contract_version == 1
    assert result.methodology_code == "competencies_4k"
    assert result.methodology_version == 1
    assert result.competency_code == "communication"
    assert result.component_code == "evaluation.communication"
    assert result.component_version == 1
    assert result.agent_definition.code == "communication"
    assert result.agent_definition.instruction_markdown == "Оцени компетенцию communication."


@pytest.mark.unit
def test_input_builder_rejects_tampered_frozen_agent_definition() -> None:
    invalid_snapshot = snapshot()
    invalid_snapshot["prompts"]["agent_definitions"]["communication"]["definition"][
        "instruction_markdown"
    ] = "Подменённая инструкция"

    with pytest.raises(ValueError, match="checksum mismatch"):
        CompetencyEvaluationInputBuilder().build(
            snapshot=invalid_snapshot,
            session_id=42,
            user_id=7,
            competency=LEGACY_METHODOLOGY_DEFINITION["competencies"][0],
        )


















@pytest.mark.unit
def test_input_builder_rejects_unversioned_methodology_snapshot() -> None:
    invalid_snapshot = snapshot()
    invalid_snapshot["methodology"]["version"] = 0

    with pytest.raises(ValidationError):
        CompetencyEvaluationInputBuilder().build(
            snapshot=invalid_snapshot,
            session_id=42,
            user_id=7,
            competency=LEGACY_METHODOLOGY_DEFINITION["competencies"][0],
        )


@pytest.mark.unit
def test_input_builder_loads_and_validates_self_contained_material() -> None:
    class Agent:
        def load_evaluation_materials(self, **_kwargs):
            return {"profile": {}, "rules": []}, [skill_material()]

    result = CompetencyEvaluationInputBuilder().build(
        snapshot=snapshot(),
        session_id=42,
        user_id=7,
        competency=LEGACY_METHODOLOGY_DEFINITION["competencies"][0],
        connection=object(),
        agent=Agent(),
    )

    assert result.skills[0].skill_code == "active_listening"
    assert result.skills[0].rubric["L2"].level_name == "Продвинутый"
    assert result.skills[0].cases[0].user_text == "Сначала уточню ожидания."


@pytest.mark.unit
def test_input_builder_rejects_invalid_nested_evidence() -> None:
    class Agent:
        def load_evaluation_materials(self, **_kwargs):
            return {"profile": {}, "rules": []}, [skill_material(session_case_id=0)]

    with pytest.raises(ValidationError):
        CompetencyEvaluationInputBuilder().build(
            snapshot=snapshot(),
            session_id=42,
            user_id=7,
            competency=LEGACY_METHODOLOGY_DEFINITION["competencies"][0],
            connection=object(),
            agent=Agent(),
        )
