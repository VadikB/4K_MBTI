"""Повторно проверить отклонённые AS после снятия известного response envelope.

Исходные generation/tester-v2 артефакты не изменяются.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import bundle_reference, matrix_output, write_json
from scripts.run_functional_personalization_matrix import (
    DEFAULT_OUTPUT, SOURCE, deterministic_checks, digest,
    load_inputs, read_json,
)
