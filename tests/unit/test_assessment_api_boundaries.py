from __future__ import annotations

import ast
from pathlib import Path

from Api.agent import InterviewerAgent
from Api.deepseek_client import DeepSeekClient


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_interviewer_construction_has_no_database_side_effect(monkeypatch) -> None:
    def fail_if_called():
        raise AssertionError("InterviewerAgent construction must not initialize database schema")

    monkeypatch.setattr(InterviewerAgent, "_ensure_session_schema", fail_if_called)
    InterviewerAgent()


def test_application_services_do_not_call_private_deepseek_api() -> None:
    violations: list[str] = []
    for relative_path in (
        "Api/assessment/worker.py",
        "Api/agent.py",
        "Api/communication_agent.py",
    ):
        tree = ast.parse((PROJECT_ROOT / relative_path).read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "deepseek_client"
                and node.attr.startswith("_")
            ):
                violations.append(f"{relative_path}:{node.lineno}:{node.attr}")

    assert violations == []






def test_public_profile_domain_api_remains_available(monkeypatch):
    client=DeepSeekClient()
    monkeypatch.setattr(client,'_detect_domain_family',lambda **kwargs:'it_support')
    assert client.detect_domain_family(position='Support',duties=None,company_industry='IT')=='it_support'
