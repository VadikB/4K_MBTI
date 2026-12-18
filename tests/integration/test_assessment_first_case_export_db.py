"""The historical no-LLM export receipt must outlive its owned PostgreSQL database."""
import json
import os
import subprocess
import sys

import pytest

from tests.legacy04_rehearsal import extract_legacy03, legacy03_tree

pytestmark = pytest.mark.integration


def test_incomplete_export_is_persisted_before_owned_database_cleanup(tmp_path, legacy03_tree):
    url = os.getenv('STAND_ADMIN_URL') or os.getenv('TEST_DATABASE_URL')
    assert url, 'Explicit localhost maintenance/test URL required for owned export regression'
    # Keep the PATH29 collector and the Cycle failure it exports on the same historical schema.
    extract_legacy03(legacy03_tree, 'main.py', 'pyproject.toml', 'tests', 'web', 'docs/architecture')
    directory = tmp_path / 'negative-export'
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'TMPDIR', 'SYSTEMROOT') if key in os.environ}
    subprocess.run([sys.executable, 'tests/assessment_first_case_export_regression.py',
        '--directory', str(directory)], cwd=legacy03_tree,
        env={**env, 'STAND_ADMIN_URL': url, 'PYTHONDONTWRITEBYTECODE': '1'}, check=True, timeout=180)
    assert json.loads((directory / 'regression-result.json').read_text(encoding='utf-8'))['result'] == 'PASS'
