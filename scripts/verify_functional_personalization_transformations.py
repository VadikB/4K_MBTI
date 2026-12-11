"""Доказать байтовую нейтральность envelope normalization и локализовать repair."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_evidence import matrix_output, write_json
from scripts.run_functional_personalization_matrix import DEFAULT_OUTPUT, digest, read_json


def changed_paths(before: Any, after: Any, prefix: str = "$") -> list[str]:
    if type(before) is not type(after):
        return [prefix]
    if isinstance(before, dict):
        paths = []
        for key in sorted(set(before) | set(after)):
            if key not in before or key not in after:
                paths.append(f"{prefix}.{key}")
            else:
                paths.extend(changed_paths(before[key], after[key], f"{prefix}.{key}"))
        return paths
    if isinstance(before, list):
        paths = []
        if len(before) != len(after):
            paths.append(prefix + ".length")
        for index, (left, right) in enumerate(zip(before, after)):
            paths.extend(changed_paths(left, right, f"{prefix}[{index}]"))
        return paths
    return [] if before == after else [prefix]
