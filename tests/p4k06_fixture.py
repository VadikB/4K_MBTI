"""Synthetic provider inputs for replaying the four pre-review failures of task №06."""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from Api import m5_battery_contract, m5_battery_profile, m5_functional_generation_service as generation
from Api import m5_profile_references, m5_specialist_policy
from Api.cycle_execution_manifest import (
    BATTERY_V07_SCENARIO_PACKAGE, M5_BATTERY_PILOT_REVIEW_PACKAGES, M5_PARTICIPANT_GROUNDING_PACKAGE,
    M5_REVIEW_RESPONSE_PACKAGE, ROOT,
)
from Api.m5_case_runtime import checksum
from Api.m5_runtime_rules import load_runtime_rule_package
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE, BATTERY_V07_RUNTIME, build_release_artifacts
from tests.integration.test_m5_battery_scenario_db import synthetic_as
from tests.integration.test_m5_battery_v04_db import MATERIALS, SPEC08_LINK
from tests.spec02_v010_fixture import PACKETS, PROFILES, WorkTaskGateway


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


class MatrixGateway(WorkTaskGateway):
    def __init__(self, number, *answers):
        super().__init__("hr")
        self.number = number
        self.answers = list(answers)
        self.generation_calls = []

    def chat(self, messages, **options):
        if self.number != 9:
            return super().chat(messages, **options)
        payload = json.loads(messages[-1]["content"])
        case, = payload["cases"]
        if options["routing_key"].startswith("m5-specialist-profile-evidence:"):
            profile = {row["field"]: row for row in payload["profile"]}
            fields = {"work": "regular_tasks", "authority": "constraints_and_interactions"}
            findings = {}
            for key, rule in payload["cases"][case].items():
                source = profile[fields[key]]
                proof = {"field": source["field"], "path": source["path"], "quote": source["text"]}
                findings[key] = {**dict.fromkeys(rule["components"], [proof]), "contradiction": []}
        else:
            assert options["routing_key"].startswith("m5-specialist-profile-verification:")
            findings = {"same_example": True, "criteria": {
                key: {name: list(range(len(found))) if "fragment_selection" in payload else bool(found)
                      for name, found in groups.items()}
                for key, groups in payload["evidence"][case].items()
            }}
        return json.dumps({"cases": {case: findings}}, ensure_ascii=False)

    def chat_with_trace(self, messages, **options):
        routing = options["routing_key"]
        if ":generation:" not in routing:
            return super().chat_with_trace(messages, **options)
        payload = json.loads(next(row["content"] for row in reversed(messages) if row["role"] == "user"))
        self.generation_calls.append((routing, deepcopy(messages), payload))
        if not hasattr(self, "raw_candidate"):
            self.raw_candidate = self._candidate(payload)
        answer = self.answers.pop(0)
        raw = answer(deepcopy(self.raw_candidate))
        response = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        return SimpleNamespace(content=response, sent={"messages": deepcopy(messages)}, provider={"finish_reason": "stop"})

    def _candidate(self, payload):
        candidate = synthetic_as(payload)
        candidate["AssessmentSituationID"] = str(uuid5(NAMESPACE_URL, f"p4k06:{self.number}"))
        for material in candidate["Материалы"]:
            key = material["MaterialID"]
            if self.number == 2:
                material["Текст"] = PACKETS["hr"][key]
            elif self.number in {8, 9}:
                text = MATERIALS[self.number][key]
                if key == "P00":
                    basis = FACT_08 if self.number == 8 else f"{MARKER}\n\n{FACT_09}"
                    text = f"{basis}\n\n{text}"
                if self.number == 8 and key == "M02":
                    text = text.replace("[Актуальный профильный фрагмент]\n", "[Актуальный профильный фрагмент]\nВерсия: 4\n")
                    text += f" Адресная ссылка доступна получателю на чтение.\n{SPEC08_LINK}"
                material["Текст"] = text
            elif key == "P00":
                material["Текст"] = SECOND_PERSON_01
        return candidate


def snapshot(number, gateway, *, version):
    profile = profile_for(number)
    package = json.loads((BATTERY_V07_PACKAGE / "case-package.json").read_bytes())
    runtime = load_runtime_rule_package(BATTERY_V07_RUNTIME, package["cases"],
                                        expected_case_package_version=package["version"])
    for row in package["cases"]:
        row["status"] = "FROZEN"
    bank, _ = build_release_artifacts(package, runtime, usage_scope="assessment", package_dir=BATTERY_V07_PACKAGE)
    case = next(row for row in package["cases"] if row["case_id"] == f"CASE.SPEC.{number:02d}")
    scenario = ROOT / BATTERY_V07_SCENARIO_PACKAGE
    design = m5_battery_contract.load_scenario(case, scenario, pilot=True)
    policy = m5_specialist_policy.load(m5_specialist_policy.binding_ref(PROGRAM, CATALOG, version=version))
    scope = m5_profile_references.preparation_scope(606, PREPARATION, {"id": "assessment_personalized_profiles:606",
        "version": "1", "checksum": checksum(profile)}) if number in {2, 9} and "work_task_protocol" in policy else None
    fit = (m5_battery_profile.review(profile, [design], gateway, operation_id=PREPARATION, policy=policy,
            evidence_scope=scope)[case["case_id"]] if "profile_fit" in design else None)
    return generation.build_passport_snapshot(case_version=case, profile=profile, operation_id=PREPARATION,
        synthetic=True, as_package=ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES["9.0.0"],
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        battery_scenario_package=scenario, battery_pilot=True, battery_profile_fit=fit, specialist_policy=policy,
        evidence_scope=scope, package_ref={"id": bank["id"], "version": bank["version"]})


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
