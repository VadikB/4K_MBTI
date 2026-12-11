"""Run authorized ARCH-A06 PM-03 rows with real provider and external evidence."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("A06_REPO_ROOT", Path(__file__).resolve().parents[1])).resolve()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Api.m5_passport_generation import load_bank_case
from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_functional_personalization_matrix import build_synthetic_profile

MATRIX = ROOT / "tests/fixtures/arch_a06/acceptance-matrix-v1.json"
SAFE_ERROR = re.compile(r"^[A-Z0-9_.:-]{1,160}$")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def require_external_output(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if resolved == ROOT or ROOT in resolved.parents:
        raise ValueError("A06_OUTPUT_MUST_BE_OUTSIDE_REPOSITORY")
    return resolved


def safe_error_code(exc: Exception) -> str:
    value = str(exc).strip()
    return value if SAFE_ERROR.fullmatch(value) else "DETAILS_REDACTED"




def source_row(matrix: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    function = matrix["functions"][row["function"]]
    return {
        "TestID": row["id"],
        "CaseID": row["case_id"],
        "BaseRole": "specialist_expert",
        "Профессиональный контекст": function["label"],
        "Подтверждённая для учебного теста деятельность": function["activity"],
        "Возможное отображение": function["authority"],
        "Данные": "SYNTHETIC_TEST_PROFILE; ARCH-A06; не реальный пользователь",
    }




def select_rows(matrix: dict[str, Any], ids: list[str], run_all: bool) -> list[dict[str, Any]]:
    rows = matrix["rows"]
    if run_all and ids:
        raise ValueError("A06_SELECT_ALL_OR_ROWS")
    if run_all:
        return rows
    selected = ids or [rows[0]["id"]]
    unknown = sorted(set(selected) - {row["id"] for row in rows})
    if unknown:
        raise ValueError(f"A06_UNKNOWN_ROWS:{','.join(unknown)}")
    return [row for row in rows if row["id"] in set(selected)]
