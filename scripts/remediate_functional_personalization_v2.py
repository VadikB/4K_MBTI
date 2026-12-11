"""Локально исправить подтверждённые blocker-дефекты и повторить tester v2."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import matrix_output, write_json
from scripts.run_functional_personalization_matrix import (
    DEFAULT_OUTPUT, SOURCE, _case_source, deterministic_checks, digest,
    load_inputs, read_json,
)
