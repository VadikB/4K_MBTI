"""Текущая оценка проходит весь путь без таблиц исполнения Cycle/Session."""

import ast
import re
from pathlib import Path

from Api.assessment.legacy_cleanup import M8_RETIRED_TABLES, RETIRED_TABLES, UNCLASSIFIED_TABLES


ROOT = Path(__file__).resolve().parents[2]
REMOVED_RELATIONS = RETIRED_TABLES | M8_RETIRED_TABLES | UNCLASSIFIED_TABLES
RETIRED_SQL = re.compile(r'\b(' + '|'.join(sorted(map(re.escape, REMOVED_RELATIONS))) + r')\b', re.IGNORECASE)
MIXED_SQL = re.compile(r'\b(assessment_stage_runs|assessment_preparation_jobs|internal_cycle_review_runs)\b')
ASSESSMENT_EXECUTION_MODULES = {
    'addressing', 'assignment', 'as_review', 'compiled_dialogue', 'incidents', 'm6',
    'aggregation', 'passport', 'presentation', 'recovery', 'report', 'results',
    'runtime', 'storage', 'total', 'validation', 'worker',
}
MIGRATION_FILES = {
    'Api/assessment/legacy_cleanup.py',
    'Api/assessment/legacy_cleanup_ac8.py',
    'Api/assessment/legacy_cleanup_catalog.py',
    'Api/assessment/legacy_cleanup_m8.py',
    'Api/assessment/legacy_cleanup_target.py',
}


def test_current_api_and_bootstrap_have_no_dependencies_on_removed_tables():
    references = []
    paths = [ROOT / 'main.py', *(ROOT / 'Api').rglob('*.py')]
    for path in sorted(paths):
        relative = path.relative_to(ROOT).as_posix()
        if relative in MIGRATION_FILES:
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=relative)
        api_fields = set()
        if relative == 'Api/platform_checks.py':
            # The live receipt has this JSON key. It is not a relation reference.
            api_fields = {node.slice for node in ast.walk(tree) if isinstance(node, ast.Subscript)
                          and isinstance(node.value, ast.Name) and node.value.id == 'data'
                          and isinstance(node.slice, ast.Constant) and node.slice.value == 'assessment_answers'}
        execution = path.parent == ROOT / 'Api/assessment' and path.stem in ASSESSMENT_EXECUTION_MODULES
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in api_fields:
                references.extend((relative, node.lineno, relation) for relation in RETIRED_SQL.findall(node.value))
                if execution:
                    references.extend((relative, node.lineno, relation) for relation in MIXED_SQL.findall(node.value))
    for path in sorted((ROOT / 'database/bootstrap/v2').rglob('*.sql')):
        for line_no, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            references.extend((path.relative_to(ROOT).as_posix(), line_no, relation)
                              for relation in RETIRED_SQL.findall(line))
    assert not references


def test_detached_report_is_bound_to_current_results_and_work_lease():
    path = ROOT / 'Api/m8_results.py'
    functions = ast.parse(path.read_text()).body
    detached = next(node for node in functions if isinstance(node, ast.FunctionDef)
                    and node.name == 'create_report_detached')
    required_keywords = {name.arg for name, default in zip(detached.args.kwonlyargs, detached.args.kw_defaults)
                         if default is None}
    assert {'expected_assessment_id', 'claim_work_id', 'claim_work_token'} <= required_keywords
    for node in ast.walk(detached):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not RETIRED_SQL.search(node.value), (path, node.lineno)
            assert not MIXED_SQL.search(node.value), (path, node.lineno)
