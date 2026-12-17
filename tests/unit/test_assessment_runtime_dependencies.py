"""Текущая оценка проходит весь путь без таблиц исполнения Cycle/Session."""

import ast
import re
from pathlib import Path

import pytest


ASSESSMENT = Path(__file__).resolve().parents[2] / 'Api' / 'assessment'
RETIRED_TABLES = {
    'user_sessions', 'session_cases', 'session_case_messages', 'session_case_results',
    'session_skill_assessments', 'assessment_stage_runs', 'assessment_preparation_jobs',
    'm5_cycles', 'm5_assessment_situations', 'm5_dialogue_turns', 'm5_turn_operations',
    'm7_route_assignments', 'm7_clarification_decisions', 'm7_clarification_responses',
    'm10_pipeline_runs', 'm10_report_claims', 'product_cycle_preparation_operations',
    'internal_cycle_review_runs', 'assessment_answer_drafts',
}
RETIRED_SQL = re.compile(r'\b(' + '|'.join(sorted(RETIRED_TABLES)) + r')\b')
RETIRED_IMPORTS = {
    'assessment_answer_status', 'assessment_drafts', 'assessment_processing_status',
    'history', 'legacy_analysis', 'legacy_m6', 'legacy_scenario_history', 'legacy_situation_history',
    'm6_cycle_aggregation_repository', 'm7_clarification_repository', 'm7_completion_repository',
    'm7_planning_repository', 'preparation_history', 'processing_history', 'cycle_review_capture',
}


@pytest.mark.parametrize('module', [
    'addressing', 'assignment', 'as_review', 'compiled_dialogue', 'incidents', 'm6',
    'aggregation', 'passport', 'presentation', 'recovery', 'report', 'results',
    'runtime', 'storage', 'total', 'validation', 'worker',
])
def test_assessment_has_no_direct_legacy_execution_dependencies(module):
    path = ASSESSMENT / f'{module}.py'
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not RETIRED_SQL.search(node.value), (path, node.lineno)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports = {alias.name.rsplit('.', 1)[-1] for alias in node.names}
            if isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.rsplit('.', 1)[-1])
            assert not RETIRED_IMPORTS.intersection(imports), (path, node.lineno)


def test_detached_report_is_bound_to_current_results_and_work_lease():
    path = ASSESSMENT.parent / 'm8_results.py'
    functions = ast.parse(path.read_text()).body
    detached = next(node for node in functions if isinstance(node, ast.FunctionDef)
                    and node.name == 'create_report_detached')
    required_keywords = {name.arg for name, default in zip(detached.args.kwonlyargs, detached.args.kw_defaults)
                         if default is None}
    assert {'expected_assessment_id', 'claim_work_id', 'claim_work_token'} <= required_keywords
    for node in ast.walk(detached):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not RETIRED_SQL.search(node.value), (path, node.lineno)
