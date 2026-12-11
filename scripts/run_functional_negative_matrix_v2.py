"""Исполнить 27 negative-проверок на полных AS через общий PM-03 tester.

Mutator получает только требуемое дефектное изменение. Проверяемый tester не
получает NegativeID, нарушенный инвариант, объяснение или ожидаемый результат.
Исходная AS проходит тот же tester как положительный контроль. Скрипт не
публикует Case/AS и сохраняет историческую negative-матрицу без изменений.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import bundle_reference, matrix_input, matrix_output, write_json
from scripts.run_functional_personalization_matrix import DEFAULT_OUTPUT, SOURCE, digest, read_json

OUTPUT = DEFAULT_OUTPUT / "negative-v2-executed"
NEGATIVES = SOURCE / "08_qa/Negative_examples_v0.2.json"
FINAL = DEFAULT_OUTPUT / "protocol-v2-final-summary.json"
IMMUTABLE_VALIDATION_SECTIONS = (
    "IndicatorIDs", "IndicatorObservability", "Соответствие инвариантам",
    "Критические запреты", "Версии M2", "BaseRole", "CaseID", "CaseVersion",
)


def _source_root(position: dict[str, Any]) -> Path:
    case_source = ROOT / position["case_ref"]["source_path"]
    return case_source.parents[1]


def _provider_record(response: Any, *, operation_id: str, input_checksum: str) -> dict[str, Any]:
    return {
        "operation_id": operation_id,
        "kind": "negative_as_mutation",
        "input_checksum": input_checksum,
        "sent": response.sent,
        "provider": response.provider,
    }
