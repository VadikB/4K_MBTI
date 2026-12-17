from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ComponentDescriptor:
    code: str
    version: int
    kind: str


class ComponentRegistry:
    def __init__(self) -> None:
        self._components: dict[tuple[str, int], ComponentDescriptor] = {}

    def register(self, descriptor: ComponentDescriptor) -> None:
        key = (descriptor.code, descriptor.version)
        if key in self._components:
            raise ValueError(f"Assessment component is already registered: {descriptor.code} v{descriptor.version}")
        self._components[key] = descriptor

    def resolve(self, code: str, version: int) -> ComponentDescriptor:
        try:
            return self._components[(code, version)]
        except KeyError as exc:
            raise ValueError(f"Unknown assessment component: {code} v{version}") from exc

    def contains(self, code: str, version: int) -> bool:
        return (code, version) in self._components


component_registry = ComponentRegistry()

for _code, _kind in (
    ("profile.prepare", "preparation"),
    ("cases.select", "preparation"),
    ("cases.personalize", "preparation"),
    ("interview.case_dialog", "interview"),
    ("evaluation.run_methodology_evaluators", "evaluation"),
    ("evaluation.communication", "competency_evaluator"),
    ("evaluation.teamwork", "competency_evaluator"),
    ("evaluation.creativity", "competency_evaluator"),
    ("evaluation.critical_thinking", "competency_evaluator"),
    ("evaluation.aggregate", "aggregation"),
    ("report.build", "report"),
):
    component_registry.register(ComponentDescriptor(code=_code, version=1, kind=_kind))

for _code in (
    "evaluation.communication",
    "evaluation.teamwork",
    "evaluation.creativity",
    "evaluation.critical_thinking",
):
    component_registry.register(ComponentDescriptor(code=_code, version=2, kind="indicator_evaluator"))


def validate_scenario_definition(definition: dict[str, Any]) -> None:
    stages = definition.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("Assessment scenario must contain at least one stage.")
    stage_ids = {str(stage.get("id") or "").strip() for stage in stages if isinstance(stage, dict)}
    if "" in stage_ids:
        raise ValueError("Every assessment scenario stage must have an id.")
    initial_stage = str(definition.get("initial_stage") or "").strip()
    if initial_stage not in stage_ids:
        raise ValueError("Assessment scenario initial_stage is not defined.")

    for stage in stages:
        code = str(stage.get("component") or "").strip()
        version = int(stage.get("component_version") or 0)
        component_registry.resolve(code, version)
        transition = str(stage.get("on_success") or "").strip()
        if transition and transition != "complete_session" and transition not in stage_ids:
            raise ValueError(f"Unknown success transition '{transition}' for stage '{stage['id']}'.")
