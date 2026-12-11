"""Завершить tester v2 для двух AS, чья генерация была успешно сохранена."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import bundle_reference, matrix_output, write_json
from scripts.run_functional_personalization_matrix import DEFAULT_OUTPUT, read_json

TARGETS = ("PROFILE.06.1", "PROFILE.09.1")
