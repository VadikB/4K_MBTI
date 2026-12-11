"""Source-backed presentation fixtures only; no provider/DB/pilot admission."""
from copy import deepcopy
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'assessment_definitions/cases/competencies_4k/functional-personalization/0.5'
LEGACY_FIELDS = ('initial_situation', 'trigger', 'assessee_position',
                 'participants_and_positions', 'assessee_task', 'conditions_and_constraints')


def case_value(case_id):
    return deepcopy(next(case for case in json.loads((PACKAGE / 'case-package.json').read_text())['cases']
                         if case['case_id'] == case_id))
