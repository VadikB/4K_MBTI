"""Отремонтировать неподтверждённые negative-фикстуры до запуска blind tester.

Скрипт передаёт mutator только требуемое изменение и отзыв независимого verifier.
Нарушенный инвариант, ожидаемый вердикт и объяснение отклонения tester не получает.
Неподтверждённые попытки сохраняются отдельно и не заменяют основной артефакт.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import bundle_reference, matrix_input, matrix_output, write_json
from scripts.run_functional_negative_matrix_v2 import DEFAULT_OUTPUT, FINAL, NEGATIVES, OUTPUT, ROOT
from scripts.run_functional_personalization_matrix import read_json
from scripts.verify_functional_negative_mutations import verify


def artifact_path(directory: Path, negative_id: str) -> Path:
    return directory / "results" / f"{negative_id.lower().replace('.', '-')}.json"


def verification_feedback(existing: dict[str, Any] | None) -> str | None:
    if not existing:
        return None
    conclusion = (existing.get("mutation_verification") or {}).get("conclusion") or {}
    reason = conclusion.get("reason")
    return reason if isinstance(reason, str) and reason.strip() else None


def latest_verification_feedback(source: Path, negative_id: str, existing: dict[str, Any] | None) -> str | None:
    directory = source / "repair-attempts" / negative_id.lower().replace(".", "-")
    if directory.exists():
        for path in sorted(directory.glob("round-*.json"), reverse=True):
            attempt = read_json(path)
            if (attempt.get("mutation_verification") or {}).get("status") == "APPLIED":
                continue
            feedback = verification_feedback(attempt)
            if feedback:
                return feedback
    return verification_feedback(existing)


def latest_attempt(source: Path, negative_id: str) -> dict[str, Any] | None:
    directory = source / "repair-attempts" / negative_id.lower().replace(".", "-")
    paths = sorted(directory.glob("round-*.json"), reverse=True) if directory.exists() else []
    return read_json(paths[0]) if paths else None


def build_artifact(*, row: dict[str, Any], position: dict[str, Any], saved: dict[str, Any],
                   mutation: dict[str, Any], positive: dict[str, Any],
                   negative: dict[str, Any], mutation_verification: dict[str, Any]) -> dict[str, Any]:
    positive_admitted = positive["aggregation"]["admitted_for_participant"] is True
    negative_rejected = negative["aggregation"]["admitted_for_participant"] is False
    return {
        "schema_version": 1,
        "negative_id": row["NegativeID"],
        "case_id": row["CaseID"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_as": position["assessment_situation_ref"],
        "profile_ref": position["profile_ref"],
        "blind_boundary": {
            "tester_received_negative_id": False,
            "tester_received_violated_invariant": False,
            "tester_received_rejection_explanation": False,
            "tester_received_expected_result": False,
        },
        "requested_mutation": row["Ошибочная замена"],
        "expected_violated_invariant": row["Нарушенный инвариант"],
        "mutation": mutation,
        "mutation_verification": mutation_verification,
        "positive_control": positive,
        "negative_test": negative,
        "blind_tester_result": "PASS" if positive_admitted and negative_rejected else "FAIL",
        "result": "PASS" if positive_admitted and negative_rejected else "FAIL",
        "acceptance": {
            "positive_admitted": positive_admitted,
            "mutated_as_rejected": negative_rejected,
        },
    }
