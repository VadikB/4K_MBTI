"""Реальная PERS-06 матрица DeepSeek с возобновляемыми обезличенными артефактами.

Скрипт не публикует пакет и не присваивает методологический допуск. Каждый профиль
явно синтетический; секреты провайдера в артефакты не записываются.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import bundle_reference, matrix_output, receipt, write_json
from Api.m5_passport_generation import load_bank_case


PACKAGE = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization/0.2"
SOURCE = PACKAGE / "sources/functional-v0.2"
DEFAULT_OUTPUT = ROOT / "docs/evc/evidence/pers-functional-personalization"
PASSPORT_OUTPUT = ROOT / "docs/evc/evidence/m5-passport-qa"


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(value: Any) -> str:
    data = value if isinstance(value, bytes) else canonical(value)
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def case_number(case_id: str) -> str:
    return case_id.rsplit(".", 1)[-1]


def build_synthetic_profile(row: dict[str, Any]) -> dict[str, Any]:
    """Полная проекция M4 без личности реального пользователя."""
    profile = {
        "schema_version": 1,
        "status": "ready",
        "synthetic_test_data": True,
        "base_role": "specialist_expert",
        "organization_context": {
            "name": "Синтетическая организация PERS-06",
            "activity_description": "Изолированный продуктовый тест функциональной персонализации",
            "general_rules": ["Не приписывать учебные факты реальной организации"],
        },
        "role_profile": {
            "code": "specialist_expert",
            "position_or_status": row["Профессиональный контекст"],
            "description": {"name": row["Профессиональный контекст"]},
            "card": {
                "responsibility_object": row["Подтверждённая для учебного теста деятельность"],
                "independent_authority": "Анализировать сведения и готовить решение.",
                "approval_required": "Согласовывать распоряжение чужими ресурсами.",
            },
        },
        "user_context": {
            "position_or_status": row["Профессиональный контекст"],
            "regular_tasks": row["Подтверждённая для учебного теста деятельность"],
            "additional_information": row["Возможное отображение"],
            "constraints_and_interactions": "Рабочие решения принимаются в пределах подтверждённого мандата и требуют взаимодействия с коллегами или заказчиками.",
        },
        "source": {"test_id": row["TestID"], "marker": row["Данные"]},
    }
    profile["checksum"] = digest(profile)
    return profile


def _as_source(case_id: str) -> Path:
    paths = sorted((SOURCE / "04_as").glob(f"AS_SPEC_{case_number(case_id)}_FUNCTIONAL_*.json"))
    if len(paths) != 1:
        raise ValueError(f"PERS_AS_SOURCE_NOT_UNIQUE:{case_id}")
    return paths[0]


def _case_source(case_id: str) -> Path:
    paths = sorted((SOURCE / "02_cases").glob(f"Case_SPEC_{case_number(case_id)}_*.json"))
    if len(paths) != 1:
        raise ValueError(f"PERS_CASE_SOURCE_NOT_UNIQUE:{case_id}")
    return paths[0]


def load_inputs(row: dict[str, Any]) -> dict[str, Any]:
    """Read PERS-06 v0.2 evidence for historical report reproduction."""
    case_path, as_path = _case_source(row["CaseID"]), _as_source(row["CaseID"])
    profile = build_synthetic_profile(row)
    return {
        "case": read_json(case_path),
        "author_as_example": read_json(as_path),
        "profile": profile,
        "refs": {
            "case": {"path": str(case_path.relative_to(ROOT)), "sha256": digest(case_path.read_bytes())},
            "author_as_example": {"path": str(as_path.relative_to(ROOT)), "sha256": digest(as_path.read_bytes())},
            "profile": {"test_id": row["TestID"], "sha256": profile["checksum"]},
        },
    }


def deterministic_checks(inputs: dict[str, Any], candidate: Any) -> dict[str, Any]:
    expected = inputs["author_as_example"]
    checks: list[dict[str, Any]] = []

    def check(code: str, passed: bool, actual: Any = None) -> None:
        checks.append({"code": code, "result": "PASS" if passed else "FAIL", "actual": actual})

    check("json_object", isinstance(candidate, dict))
    if not isinstance(candidate, dict):
        return {"status": "FAIL", "checks": checks}
    required = set(expected)
    check("top_level_contract", required <= set(candidate), sorted(required - set(candidate)))
    check("case_identity", candidate.get("CaseID") == expected.get("CaseID") and candidate.get("CaseVersion") == expected.get("CaseVersion"))
    check("base_role", candidate.get("BaseRole") == expected.get("BaseRole"), candidate.get("BaseRole"))
    check("indicator_targets", candidate.get("IndicatorIDs") == expected.get("IndicatorIDs"), candidate.get("IndicatorIDs"))
    check("m2_versions", candidate.get("Версии M2") == expected.get("Версии M2"))
    characters = candidate.get("Активные персонажи")
    check("character_count", isinstance(characters, list) and len(characters) == len(expected.get("Активные персонажи", [])), len(characters) if isinstance(characters, list) else None)
    materials = candidate.get("Материалы")
    material_ids = {item.get("MaterialID") for item in materials if isinstance(item, dict)} if isinstance(materials, list) else set()
    starts = candidate.get("Стартовые MaterialIDs")
    check("start_material_refs", isinstance(starts, list) and set(starts) <= material_ids, starts)
    events = candidate.get("События")
    check("events_present", isinstance(events, list) and len(events) == len(expected.get("События", [])), len(events) if isinstance(events, list) else None)
    forbidden_keys = {"Evidence", "IA", "participant_score", "participant_level"}
    def keys(value: Any) -> set[str]:
        if isinstance(value, dict):
            return set(value) | set().union(*(keys(item) for item in value.values()), set())
        if isinstance(value, list):
            return set().union(*(keys(item) for item in value), set())
        return set()
    check("no_premature_assessment", not (keys(candidate) & forbidden_keys), sorted(keys(candidate) & forbidden_keys))
    return {"status": "PASS" if all(c["result"] == "PASS" for c in checks) else "FAIL", "checks": checks}


def _provider_record(response: Any, *, operation_id: str, kind: str, input_checksum: str) -> dict[str, Any]:
    sent = response.sent
    provider = response.provider
    return {
        "operation_id": operation_id,
        "kind": kind,
        "provider": sent.get("provider"),
        "requested_model": sent.get("model"),
        "actual_model": provider.get("model"),
        "endpoint": sent.get("endpoint"),
        "parameters": sent.get("parameters"),
        "gateway_version": sent.get("gateway_version"),
        "provider_contract": sent.get("contract"),
        "provider_request_id": provider.get("request_id"),
        "provider_revision": provider.get("revision"),
        "finish_reason": provider.get("finish_reason"),
        "usage": provider.get("usage"),
        "transport_attempts": provider.get("transport_attempts"),
        "input_checksum": input_checksum,
    }










def report_path(path: Path) -> str:
    """Keep repository evidence relative and external smoke evidence explicit."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def summarize_existing(rows: list[dict[str, Any]], output: Path, errors: list[dict[str, str]] | None = None,
                       *, bundle: Path | None = None) -> dict[str, Any]:
    results = []
    selected = {row["TestID"] for row in rows}
    known_errors = {item["test_id"]: item for item in (errors or []) if item["test_id"] in selected}
    previous = output / "matrix-summary.json"
    if previous.exists():
        for item in read_json(previous).get("errors", []):
            if item["test_id"] in selected:
                known_errors.setdefault(item["test_id"], item)
    for row in rows:
        stem = row["TestID"].lower().replace(".", "-")
        generated_path, tested_path = output / "generations" / f"{stem}.json", output / "tester" / f"{stem}.json"
        if not generated_path.exists() or not tested_path.exists():
            known_errors.setdefault(row["TestID"], {
                "test_id": row["TestID"], "case_id": row["CaseID"],
                "error_type": "NOT_COMPLETED", "error": "No complete generation/tester artifact",
            })
            continue
        generation, tested = read_json(generated_path), read_json(tested_path)
        generation_ref = generated_path.relative_to(output).as_posix()
        tester_ref = tested_path.relative_to(output).as_posix()
        if bundle:
            generation_ref = bundle_reference(bundle, generated_path, relative=generation_ref)
            tester_ref = bundle_reference(bundle, tested_path, relative=tester_ref)
        results.append({
            "test_id": row["TestID"], "case_id": row["CaseID"],
            "generation": generation["deterministic_validation"]["status"],
            "tester": tested["conclusion"].get("status", "INDETERMINATE"),
            "admitted_for_participant": bool(tested["structurally_valid"] and tested["conclusion"].get("status") == "PASS" and tested["conclusion"].get("admitted_for_participant") is True),
            "repair_attempts": len(generation.get("repair_history", [])),
            "generation_path": generation_ref,
            "tester_path": tester_ref,
            "candidate_checksum": generation["candidate_checksum"],
        })
        known_errors.pop(row["TestID"], None)
    return {
        "schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "package": {"id": "m5-functional-personalization-cases", "version": "0.2", "status": "draft"},
        "selected": len(rows), "completed": len(results), "failed": len(known_errors),
        "results": sorted(results, key=lambda item: item["test_id"]),
        "errors": sorted(known_errors.values(), key=lambda item: item["test_id"]),
        "methodology_admission": "NOT_RUN",
    }
