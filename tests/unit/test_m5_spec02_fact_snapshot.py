import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from Api import m5_functional_generation_service as service, m5_spec02_facts as facts
from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import (
    M5_BATTERY_PILOT_REVIEW_PACKAGES, M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE,
    M5_SPEC02_FACT_RULES, ROOT,
)
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_profile import review
from Api.product_cycle_preparation_queue import ProductCyclePreparationQueue
from tests.unit.test_m5_battery_v06_profile_fit import DECISIONS, LIMITS, PROFILE, SPEC02, WORK, FitGateway, cases, evidence
from tests.unit.test_m5_pilot_review import PilotGateway
from tests.unit.test_m5_spec02_acceptance import ADVANTAGE, SCENARIO


pytestmark = pytest.mark.unit
RULES_PATH = ROOT / M5_SPEC02_FACT_RULES
RULES = json.loads(RULES_PATH.read_bytes())
SOURCE = {"path": M5_SPEC02_FACT_RULES, "sha256": service.checksum(RULES_PATH.read_bytes())}
CYCLE = "a236ba11-9600-4fc6-84d0-13ee08f97021"


def _choice(key):
    return facts.select(RULES, source=SOURCE, preparation_key=key, cycle_id=CYCLE)


@pytest.fixture(scope="module")
def choices():
    buckets = {"weakens": [], "strengthens": []}
    for index in range(24):
        bound = _choice(f"ordinary-command-{index}")
        buckets[bound["scheme"]].append(bound)
    return buckets


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
def test_facts_vary_by_operation_on_the_same_calendar_and_cross_the_threshold(choices, scheme):
    selected = choices[scheme]
    assert len({(bound["values"]["a_duration_plan"], bound["values"]["a_duration_measurement"])
                for bound in selected}) > 1
    for bound in selected:
        assert _choice(bound["preparation_key"]) == bound
        values = bound["values"]
        assert values["b_completeness"] in (90, 91)
        assert values["a_completeness"] - values["b_completeness"] in (1, 2, 3)
        assert values["b_duration_measurement"] in range(44, 47)
        assert (values["a_duration_measurement"] <= values["max_duration"]) == (scheme == "strengthens")
        assert (values["a_duration_plan"] <= values["max_duration"]) == (scheme == "weakens")
        assert (values["intake"], values["sample_a"], values["sample_b"]) == (500, 30, 30)


def test_reclaim_reads_the_facts_persisted_by_the_first_attempt(monkeypatch):
    cycle = {"cycle_id": CYCLE, "assignment_id": 1,
             "catalog_ref_json": {"id": "specialist-pilot", "version": "1.4.5", "package_version": "0.9-pilot.1"}}
    program = {"code": "specialist_pilot", "version": "2.1"}
    writes = []

    def execute(sql, params):
        assert "attempt_token=%s" in sql
        writes.append(json.loads(params[0]))
        assert service.checksum(params[0].encode()) == params[1]
        return SimpleNamespace(rowcount=1)

    connection = SimpleNamespace(execute=execute)
    job = {"id": 4, "attempt_token": "first"}
    request = {"preparation_key": "idempotent-command"}
    freeze = ProductCyclePreparationQueue._freeze_spec02_facts
    args = {"cycle": cycle, "rules_path": RULES_PATH, "program_ref": program, "case_version": "v0.9-pilot.1"}
    initial = freeze(connection, job, request, **args)
    [stored] = writes
    assert stored[facts.SNAPSHOT_KEY] == initial

    def unexpected(*args, **kwargs):
        pytest.fail("A reclaimed operation must reuse its stored facts.")

    monkeypatch.setattr(facts, "select", unexpected)
    assert freeze(connection, {**job, "attempt_token": "reclaimed"}, stored, **args) == initial
    assert len(writes) == 1


@pytest.fixture(scope="module")
def snapshot_inputs():
    case = deepcopy(cases()[SPEC02])
    case["version"] += "-pilot.1"
    case["passport"]["7 Version"] = case["version"]
    design = load_scenario(case, SCENARIO, pilot=True)
    gateway = FitGateway({SPEC02: {"work": evidence("regular_tasks", WORK),
                                  "decision": evidence("decision_situations", DECISIONS),
                                  "authority": evidence("constraints_and_interactions", LIMITS)}})
    fit = review(PROFILE, [design], gateway, operation_id="spec02-facts")[SPEC02]
    return case, fit


def _snapshot(inputs, bound):
    case, fit = inputs
    return service.build_passport_snapshot(
        case_version=case, profile=PROFILE, operation_id=bound["preparation_key"], synthetic=True,
        as_package=ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"],
        battery_scenario_package=SCENARIO, battery_profile_fit=fit, battery_pilot=True,
        participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        spec02_material_rules_path=RULES_PATH, spec02_fact_snapshot=bound,
        package_ref={"version": "0.9-pilot.1"},
    )


class FactsGateway(PilotGateway):
    def __init__(self, *, material_defect=None, review_basis=None):
        super().__init__()
        self.material_defect = material_defect
        self.review_basis = facts.PROOF_REFS if review_basis is None else review_basis

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing, _, payload = self.calls[-1]
        if ":generation:" in routing:
            candidate = json.loads(response.content)
            for material in candidate["Материалы"]:
                material["Текст"] = "\n\n".join(record["text"] for record in payload["spec02_records"]
                                                if record["material_id"] == material["MaterialID"])
                if material["MaterialID"] == "P00":
                    material["Текст"] = "Вы сравниваете способы проверки по рабочим журналам.\n\n" + material["Текст"]
                if self.material_defect == material["MaterialID"] and ":repair:" not in routing:
                    if self.material_defect == "M04":
                        material["Текст"] = material["Текст"].replace("01.07.2025–31.07.2025", "01.08.2025–31.08.2025")
                    else:
                        material["Текст"] = "Рекомендую A по прежнему сроку из M02."
            response.content = json.dumps(candidate, ensure_ascii=False)
        return response

    def review_response(self, routing, payload, checks):
        for row in checks:
            if row["check_id"] == ADVANTAGE:
                # Reviewer can use their own terminology and rely on the same record.
                row.update(reason="Плановая полнота входящего комплекта у A выше на той же группе заявок.",
                           i02_basis=deepcopy(self.review_basis))
        return super().review_response(routing, payload, checks)


def _i02(tested):
    return [next(row for row in checks if row["check_id"] == ADVANTAGE)
            for checks in tested["independent_checks"].values()]


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
def test_presentation_and_independent_reviews_use_one_prepared_fact_snapshot(choices, snapshot_inputs, scheme):
    bound = choices[scheme][0]
    snapshot = _snapshot(snapshot_inputs, bound)
    gateway = FactsGateway()
    prepared = service.prepare(snapshot, gateway)
    assert prepared["admitted_for_participant"] and prepared["repair"] is None
    for _, _, payload in gateway.calls:
        assert payload["spec02_records"] == snapshot["spec02_records"]
        if "review_dispatch" in payload:
            assert payload["candidate_as"] == prepared["candidate_as"]
    assert {row["status"] for row in _i02(prepared["tester"])} == {"PASS"}
    assert {row["candidate_checksum"] for row in _i02(prepared["tester"])} == {prepared["candidate_checksum"]}
    trace = service.build_persistence_trace(snapshot, prepared)
    assert trace["source_snapshot"][facts.SNAPSHOT_KEY] == bound
    functional_gate(trace, operation_id=bound["preparation_key"])
    assert facts.presentation_matches(prepared["candidate_as"], prepared["compiled_case"]["participant_presentation"])


@pytest.mark.parametrize("basis, field", [
    ({**facts.PROOF_REFS, "a_ref": "M03.history"}, "i02_basis.a_ref"),
    ({key: value for key, value in facts.PROOF_REFS.items() if key != "b_ref"}, "i02_basis.b_ref"),
])
def test_wrong_or_missing_source_ref_is_a_review_error(choices, snapshot_inputs, basis, field):
    snapshot = _snapshot(snapshot_inputs, choices["weakens"][0])
    prepared = service.prepare(snapshot, FactsGateway(review_basis=basis))
    assert not prepared["admitted_for_participant"] and prepared["repair"] is None
    for row in _i02(prepared["tester"]):
        assert row["status"] == "TECHNICAL_ERROR"
        assert row["protocol_errors"][0]["path"] == field


@pytest.mark.parametrize("material, code", [("M04", "INCOMPARABLE_ADVANTAGE"), ("M06", "SPEC02_RECORD_MISMATCH")])
def test_bad_public_record_gets_one_repair_with_the_same_facts(choices, snapshot_inputs, material, code):
    snapshot = _snapshot(snapshot_inputs, choices["strengthens"][0])
    gateway = FactsGateway(material_defect=material)
    prepared = service.prepare(snapshot, gateway)
    assert prepared["admitted_for_participant"] and prepared["repair"]["outcome"] == "PASS"
    [request] = [payload for route, _, payload in gateway.calls if ":generation:repair:" in route]
    assert request["fixed_material_ids"] == ["M03"]
    assert request["spec02_records"] == snapshot["spec02_records"]
    assert {row["code"] for row in request["deterministic_failures"]} == {code}
    assert all(failure["path"] == f"candidate_as/Материалы/{material}/Текст"
               for failure in request["deterministic_failures"])
    for row in _i02(prepared["repair"]["original_tester"]):
        assert row["status"] == "FAIL" and not row["protocol_errors"]
        assert {finding["code"] for finding in row["findings"]} == {code}
    before = next(row["Текст"] for row in request["rejected_candidate_as"]["Материалы"] if row["MaterialID"] == "M03")
    after = next(row["Текст"] for row in prepared["candidate_as"]["Материалы"] if row["MaterialID"] == "M03")
    assert before == after
