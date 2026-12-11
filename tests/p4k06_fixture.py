"""Synthetic provider inputs for replaying the four pre-review failures of task №06."""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from Api import m5_battery_contract
from Api import m5_profile_references, m5_specialist_policy
from Api.cycle_execution_manifest import (
    BATTERY_V07_SCENARIO_PACKAGE, M5_BATTERY_PILOT_REVIEW_PACKAGES, M5_PARTICIPANT_GROUNDING_PACKAGE,
    M5_REVIEW_RESPONSE_PACKAGE, ROOT,
)
from Api.m5_case_runtime import checksum
from Api.m5_runtime_rules import load_runtime_rule_package
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE, BATTERY_V07_RUNTIME, build_release_artifacts
from tests.spec02_v010_fixture import PACKETS, PROFILES


PREPARATION = "p4k06-matrix"
NUMBERS = (1, 2, 8, 9)
PROGRAM = {"code": "specialist_pilot", "version": "2.2"}
CATALOG = {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"}
FACT_01 = "расходы по двум журналам"
FIRST_PERSON_01 = "Сверяю расходы по двум журналам перед передачей отчёта."
SECOND_PERSON_01 = "Сверьте расходы по двум журналам перед передачей отчёта."
FACT_08 = "Сводка заказов берётся из рабочего журнала."
FACT_09 = "Проверяю расчёты по заявкам."
POSITION = "Специалист по коммерческим расчётам"
MARKER = "{{participant_position}}"
GROUNDED_09 = f"Должность — {POSITION}\n\n{FACT_09}"


def profile_for(number):
    if number == 2:
        return deepcopy(PROFILES["hr"])
    regular = {1: FIRST_PERSON_01, 8: [FACT_08, "Проверяю журнал возвратов."], 9: FACT_09}[number]
    return {"user_context": {
        "position_or_status": POSITION, "regular_tasks": regular,
        "decision_situations": "По проверенному рабочему расчёту даю руководителю рекомендацию о будущем коллеге.",
        "constraints_and_interactions": "Могу изучать пробный расчёт и рекомендовать коллегу. Решение принимает руководитель.",
    }}






def supplement(number, *, source_key="kind", source_quote=None, material_quote=None, path=None):
    quote = {1: FACT_01, 8: FACT_08, 9: FACT_09}[number]
    field = "/user_context/regular_tasks" + ("/0" if number == 8 else "")
    return {"key": "working_fact", "label": "Основание рабочей задачи", "material_id": "P00",
            "quote": material_quote or quote, "source": {source_key: "participant_answer", "path": path or field,
            "quote": source_quote or quote}}


def package_reply(candidate, *supplements):
    return {"candidate_as": candidate, "supplements": list(supplements)}


RECONSTRUCTIONS = {
    (1, "source_type"): lambda candidate: package_reply(candidate, supplement(
        1, source_key="type", source_quote=FIRST_PERSON_01, material_quote=SECOND_PERSON_01)),
    (1, "first_person_source"): lambda candidate: package_reply(candidate, supplement(
        1, source_quote=FIRST_PERSON_01, material_quote=SECOND_PERSON_01)),
    (2, "bare_as"): lambda candidate: candidate,
    (8, "source_type"): lambda candidate: package_reply(candidate, supplement(8, source_key="type")),
    (9, "bare_as"): lambda candidate: candidate,
    (9, "marker_only"): lambda candidate: package_reply(candidate, supplement(9, material_quote=MARKER)),
    (9, "marker_with_fact"): lambda candidate: package_reply(candidate, supplement(9, material_quote=f"{MARKER}\n\n{FACT_09}")),
    (9, "source_type"): lambda candidate: package_reply(candidate, supplement(9, material_quote=GROUNDED_09,
                                                                                source_key="type")),
}


def correct_reply(number):
    if number == 2:
        return package_reply
    quote = {1: SECOND_PERSON_01, 9: GROUNDED_09}.get(number)
    row = supplement(number, material_quote=quote)
    return lambda candidate: package_reply(candidate, row)
