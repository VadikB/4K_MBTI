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
from tests.unit.test_m5_battery_v06_profile_fit import DECISIONS, LIMITS, PROFILE, SPEC02, FitGateway, cases, evidence
from tests.unit.test_m5_pilot_review import PilotGateway
from tests.unit.test_m5_spec02_acceptance import ADVANTAGE, SCENARIO


pytestmark = pytest.mark.unit
RULES_PATH = ROOT / M5_SPEC02_FACT_RULES
RULES = json.loads(RULES_PATH.read_bytes())
SOURCE = {"path": M5_SPEC02_FACT_RULES, "sha256": service.checksum(RULES_PATH.read_bytes())}
CYCLE = "a236ba11-9600-4fc6-84d0-13ee08f97021"
WORK = "В корпоративных продажах сопоставляю способы проверки заявок по рабочим журналам."
WORK_REF = "profile/user_context/regular_tasks"
CORPORATE_CONTEXT = "В корпоративных продажах вы сопоставляете способы проверки заявок по рабочим журналам."
B2B_CONTEXT = CORPORATE_CONTEXT.replace("корпоративных продажах", "B2B-продажах")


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
    profile = {"user_context": {**PROFILE["user_context"], "regular_tasks": WORK}}
    fit = review(profile, [design], gateway, operation_id="spec02-facts")[SPEC02]
    return case, fit, profile


def _snapshot(inputs, bound):
    case, fit, profile = inputs
    return service.build_passport_snapshot(
        case_version=case, profile=profile, operation_id=bound["preparation_key"], synthetic=True,
        as_package=ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"],
        battery_scenario_package=SCENARIO, battery_profile_fit=fit, battery_pilot=True,
        participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        spec02_material_rules_path=RULES_PATH, spec02_fact_snapshot=bound,
        package_ref={"version": "0.9-pilot.1"},
    )


class FactsGateway(PilotGateway):
    def __init__(self, *, material_defect=None, review_basis=None, context=CORPORATE_CONTEXT,
                 p00_addition=None, p00_proof=None, repaired_context=None, repaired_p00_addition=None):
        super().__init__()
        self.material_defect = material_defect
        self.review_basis = facts.PROOF_REFS if review_basis is None else review_basis
        self.context = context
        self.p00_addition = p00_addition
        self.p00_proof = p00_proof or {}
        self.repaired_context = repaired_context
        self.repaired_p00_addition = repaired_p00_addition

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing, _, payload = self.calls[-1]
        if ":generation:" in routing:
            repairing = ":repair:" in routing
            candidate = json.loads(response.content)
            for material in candidate["Материалы"]:
                material["Текст"] = "\n\n".join(record["text"] for record in payload["spec02_records"]
                                                if record["material_id"] == material["MaterialID"])
                if material["MaterialID"] == "P00":
                    context = self.repaired_context if repairing and self.repaired_context is not None else self.context
                    material["Текст"] = context + "\n\n" + material["Текст"]
                    addition = self.repaired_p00_addition if repairing else self.p00_addition
                    if addition:
                        material["Текст"] += "\n\n" + addition
                if self.material_defect == material["MaterialID"] and not repairing:
                    if self.material_defect == "M04":
                        material["Текст"] = material["Текст"].replace("01.07.2025–31.07.2025", "01.08.2025–31.08.2025")
                    else:
                        material["Текст"] = "Рекомендую A по прежнему сроку из M02."
            response.content = json.dumps(candidate, ensure_ascii=False)
        return response

    def review_response(self, routing, payload, checks):
        for row in checks:
            if row["check_id"] == facts.P00_CHECK:
                assert "p00_basis" in payload["required_output"]
                p00 = service._material_text(payload["candidate_as"], "P00")
                row["p00_basis"] = {
                    "context_quote": p00.split("\n\n")[1],
                    "profile_evidence": [{"profile_ref": WORK_REF, "profile_quote": WORK}],
                    **deepcopy(self.p00_proof),
                }
            if row["check_id"] == ADVANTAGE:
                # Reviewer can use their own terminology and rely on the same record.
                row.update(reason="Плановая полнота входящего комплекта у A выше на той же группе заявок.",
                           i02_basis=deepcopy(self.review_basis))
        return super().review_response(routing, payload, checks)


def _i02(tested):
    return [next(row for row in checks if row["check_id"] == ADVANTAGE)
            for checks in tested["independent_checks"].values()]


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
@pytest.mark.parametrize("context,addition,admit", [
    (CORPORATE_CONTEXT, None, True),
    (B2B_CONTEXT, None, True),
    (B2B_CONTEXT, "Ответьте заказчику в течение 3 рабочих дней.", False),
    (CORPORATE_CONTEXT, "Ответьте заказчику в течение трёх рабочих дней.", False),
])
def test_p00_profile_phrase_and_deadline_controls(choices, snapshot_inputs, scheme, context, addition, admit):
    snapshot = _snapshot(snapshot_inputs, choices[scheme][0])
    gateway = FactsGateway(context=context, p00_addition=addition)
    original = service.generate(snapshot, gateway)
    tested = service.test_candidate(snapshot, original, gateway)
    assert tested["aggregation"]["admitted_for_participant"] is admit
    assert {row["status"] for row in _i02(tested)} == {"PASS"}
    if not admit:
        [finding] = tested["aggregation"]["deterministic_failures"]
        assert finding["code"] == facts.P00_UNSOURCED
        assert finding["path"] == "candidate_as/Материалы/P00/Текст"
        assert finding["actual"] == addition
    shown = service._material_text(original["candidate_as"], "P00")
    assert context in shown and (addition is None or addition in shown)


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
@pytest.mark.parametrize("source,replacement", [
    ("к 12:00", "к 11:00"),
    ("специалист по качеству сможет представить", "вы обязаны представить"),
])
def test_p00_maps_the_frozen_follow_up_and_repairs_a_changed_claim(choices, snapshot_inputs, scheme, source, replacement):
    snapshot = _snapshot(snapshot_inputs, choices[scheme][0])
    follow_up = next(record for record in snapshot["spec02_records"] if record["ref"] == "M05.limit")
    gateway = FactsGateway(context=B2B_CONTEXT, p00_addition=follow_up["text"])
    confirmed = service.prepare(snapshot, gateway)
    assert confirmed["admitted_for_participant"] and confirmed["repair"] is None
    reviewers = set()
    for _, _, payload in gateway.calls:
        dispatch = payload.get("review_dispatch")
        if not dispatch or facts.P00_CHECK not in dispatch["check_ids"]:
            assert "p00_paragraph_sources" not in payload
            assert "p00_profile_evidence_options" not in payload
            continue
        reviewers.add(dispatch["reviewer"])
        assert payload["candidate_as"] == confirmed["candidate_as"]
        assert payload["profile"]["user_context"]["constraints_and_interactions"] == LIMITS
        options = payload["p00_profile_evidence_options"]
        assert options == [{"profile_ref": ref, "profile_quote": quote}
                           for ref, quotes in snapshot["spec02_p00"]["profile_sources"].items() for quote in quotes]
        assert {"profile_ref": WORK_REF, "profile_quote": WORK} in options
        assert all(pair["profile_ref"] != "profile/user_context/constraints_and_interactions" for pair in options)
        assert payload["required_output"]["p00_basis"]["profile_evidence_rule"] == RULES["p00_profile_evidence"]
        opening, professional, task, optional = payload["p00_paragraph_sources"]
        assert opening["basis"]["kind"] == "opening"
        assert professional["basis"] == {"kind": "professional_context", "field": "spec02_p00.profile_sources"}
        assert task["basis"]["record"]["ref"] == "P00.task"
        assert optional == {
            "paragraph_no": 4, "candidate_text": follow_up["text"], "basis": {"kind": "case_record", "record": follow_up},
        }
    assert reviewers == {"tester", "challenger"}
    functional_gate(service.build_persistence_trace(snapshot, confirmed), operation_id=snapshot["operation_id"])

    unbound = follow_up["text"].replace(source, replacement)
    assert unbound != follow_up["text"]
    gateway = FactsGateway(context=B2B_CONTEXT, p00_addition=unbound)
    prepared = service.prepare(snapshot, gateway)
    assert prepared["admitted_for_participant"] and prepared["repair"]["outcome"] == "PASS"
    assert not prepared["repair"]["original_tester"]["aggregation"]["admitted_for_participant"]
    original_reviews = [payload for _, _, payload in gateway.calls
                        if "p00_paragraph_sources" in payload and payload["review_dispatch"]["round"] == 1]
    assert {payload["review_dispatch"]["reviewer"] for payload in original_reviews} == {"tester", "challenger"}
    for payload in original_reviews:
        assert payload["p00_paragraph_sources"][-1] == {
            "paragraph_no": 4, "candidate_text": unbound, "basis": {"kind": "unbound"},
        }
    [request] = [payload for route, _, payload in gateway.calls if ":generation:repair:" in route]
    assert [row["code"] for row in request["deterministic_failures"]] == [facts.P00_UNSOURCED]
    assert request["spec02_p00"] == snapshot["spec02_p00"]
    assert request["spec02_records"] == snapshot["spec02_records"]
    assert request["fixed_material_ids"] == ["M03"]


@pytest.mark.parametrize("proof,field", [
    ({"context_quote": CORPORATE_CONTEXT}, "context_quote"),
    ({"profile_evidence": []}, "profile_evidence"),
    ({"profile_evidence": [{"profile_ref": "profile/user_context/position_or_status", "profile_quote": WORK}]},
     "profile_evidence.0.profile_ref"),
    ({"profile_evidence": [
        {"profile_ref": WORK_REF, "profile_quote": WORK},
        {"profile_ref": "profile/user_context/constraints_and_interactions", "profile_quote": LIMITS},
    ]}, "profile_evidence.1.profile_ref"),
    ({"profile_evidence": [{"profile_ref": WORK_REF, "profile_quote": DECISIONS}]},
     "profile_evidence.0.profile_quote"),
    ({"profile_evidence": [{"profile_ref": WORK_REF, "profile_quote": "В B2B-продажах утверждаю сроки."}]},
     "profile_evidence.0.profile_quote"),
])
def test_p00_does_not_accept_a_reviewer_proof_for_other_text_or_source(choices, snapshot_inputs, proof, field):
    snapshot = _snapshot(snapshot_inputs, choices["weakens"][0])
    prepared = service.prepare(snapshot, FactsGateway(context=B2B_CONTEXT, p00_proof=proof))
    assert not prepared["admitted_for_participant"] and prepared["repair"] is None
    for rows in prepared["tester"]["independent_checks"].values():
        row = next(item for item in rows if item["check_id"] == facts.P00_CHECK)
        assert row["status"] == "TECHNICAL_ERROR"
        assert row["protocol_errors"][0]["path"] == f"p00_basis.{field}"


@pytest.mark.parametrize("variant,expected_error", [
    ("nested", None),
    ("same_in_both_places", None),
    ("conflicting_sources", "P00_BASIS_CONFLICT"),
    ("foreign_nested_source", "P00_BASIS_REQUIRED"),
])
def test_p00_basis_inside_same_review_row(choices, snapshot_inputs, variant, expected_error):
    snapshot = _snapshot(snapshot_inputs, choices["weakens"][0])

    class EnvelopeGateway(FactsGateway):
        def review_response(self, routing, payload, checks):
            response = super().review_response(routing, payload, checks)
            reviewed = json.loads(response.content)
            for row in reviewed["checks"]:
                if row["check_id"] != facts.P00_CHECK:
                    continue
                basis = deepcopy(row["p00_basis"])
                if variant in {"nested", "foreign_nested_source"}:
                    row.pop("p00_basis")
                if variant in {"conflicting_sources", "foreign_nested_source"}:
                    basis["profile_evidence"].append({
                        "profile_ref": "profile/user_context/constraints_and_interactions",
                        "profile_quote": LIMITS,
                    })
                row["adversarial_review"]["p00_basis"] = basis
            response.content = json.dumps(reviewed, ensure_ascii=False)
            return response

    prepared = service.prepare(snapshot, EnvelopeGateway(context=B2B_CONTEXT))
    assert prepared["admitted_for_participant"] is (expected_error is None)
    for checks in prepared["tester"]["independent_checks"].values():
        [row] = [row for row in checks if row["check_id"] == facts.P00_CHECK]
        if expected_error is None:
            assert row["status"] == "PASS"
            assert row["p00_basis"]["profile_evidence"] == [{"profile_ref": WORK_REF, "profile_quote": WORK}]
        else:
            assert row["status"] == "TECHNICAL_ERROR"
            assert row["protocol_errors"][0]["code"] == expected_error
    if expected_error is None:
        functional_gate(service.build_persistence_trace(snapshot, prepared), operation_id=snapshot["operation_id"])


def test_p00_old_profile_proof_cannot_cover_a_deadline_appended_in_the_same_sentence(choices, snapshot_inputs):
    snapshot = _snapshot(snapshot_inputs, choices["weakens"][0])
    changed = B2B_CONTEXT.removesuffix(".") + " и должны завершить сверку за три рабочих дня."
    gateway = FactsGateway(context=changed, p00_proof={"context_quote": B2B_CONTEXT})
    candidate = service.generate(snapshot, gateway)
    reviewed = service.test_candidate(snapshot, candidate, gateway)
    assert not reviewed["aggregation"]["admitted_for_participant"]
    assert {row["protocol_errors"][0]["path"] for row in reviewed["aggregation"]["incomplete_checks"]} == {
        "p00_basis.context_quote",
    }


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
@pytest.mark.parametrize("duration", ["3 рабочих дня", "три рабочих дня", "36 часов"])
def test_p00_inline_deadline_requires_a_case_record_even_with_both_full_profile_quotes(
        choices, snapshot_inputs, scheme, duration):
    bound = choices[scheme][0]
    snapshot = _snapshot(snapshot_inputs, bound)
    changed = B2B_CONTEXT.removesuffix(".") + f" и должны завершить сверку за {duration}."
    gateway = FactsGateway(context=changed, repaired_context=B2B_CONTEXT)
    prepared = service.prepare(snapshot, gateway)
    repair = prepared["repair"]
    assert repair is not None and repair["outcome"] == "PASS"
    assert prepared["admitted_for_participant"]
    rejected = repair["original_candidate_as"]
    old_review = repair["original_tester"]
    assert not old_review["aggregation"]["admitted_for_participant"]
    assert not old_review["aggregation"]["incomplete_checks"]
    assert changed in service._material_text(rejected, "P00")
    for role, checks in old_review["independent_checks"].items():
        check = next(row for row in checks if row["check_id"] == facts.P00_CHECK)
        assert check["reviewer"] == role and check["status"] == "PASS"
        assert check["candidate_checksum"] == repair["original_candidate_checksum"]
        assert check["p00_basis"] == {
            "context_quote": changed,
            "profile_evidence": [{"profile_ref": WORK_REF, "profile_quote": WORK}],
        }
    [request] = [payload for route, _, payload in gateway.calls if ":generation:repair:" in route]
    [finding] = request["deterministic_failures"]
    assert finding["code"] == facts.P00_UNSOURCED
    assert finding["path"] == "candidate_as/Материалы/P00/Текст"
    assert finding["actual"] == changed and duration in finding["reason"]
    assert request["spec02_records"] == snapshot["spec02_records"]
    assert request["fixed_material_ids"] == ["M03"]
    accepted = prepared["candidate_as"]
    shown = service._material_text(accepted, "P00")
    assert B2B_CONTEXT in shown and duration not in shown
    for material_id in facts.MATERIAL_IDS[1:]:
        assert service._material_text(accepted, material_id) == service._material_text(rejected, material_id)
    assert all(next(row for row in rows if row["check_id"] == facts.P00_CHECK)["status"] == "PASS"
               for rows in prepared["tester"]["independent_checks"].values())
    functional_gate(service.build_persistence_trace(snapshot, prepared), operation_id=bound["preparation_key"])


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
def test_p00_follow_up_promise_requires_the_case_record_even_inside_profile_sentence(choices, snapshot_inputs, scheme):
    bound = choices[scheme][0]
    snapshot = _snapshot(snapshot_inputs, bound)
    follow_up = next(record["text"] for record in snapshot["spec02_records"] if record["ref"] == "M05.limit")
    promise = next(sentence for sentence in follow_up.split(". ") if "12:00" in sentence)
    confirmed = service.prepare(snapshot, FactsGateway(context=B2B_CONTEXT, p00_addition=follow_up))
    assert confirmed["admitted_for_participant"] and confirmed["repair"] is None

    changed = B2B_CONTEXT.removesuffix(".") + ", а " + promise[0].lower() + promise[1:].replace("12:00", "11:00")
    gateway = FactsGateway(context=changed, p00_addition=follow_up, repaired_context=B2B_CONTEXT,
                           repaired_p00_addition=follow_up)
    prepared = service.prepare(snapshot, gateway)
    repair = prepared["repair"]
    assert repair is not None and repair["outcome"] == "PASS"
    original = repair["original_tester"]
    assert not original["aggregation"]["admitted_for_participant"]
    for rows in original["independent_checks"].values():
        check = next(row for row in rows if row["check_id"] == facts.P00_CHECK)
        assert check["status"] == "PASS"
        assert check["p00_basis"] == {"context_quote": changed, "profile_evidence": [
            {"profile_ref": WORK_REF, "profile_quote": WORK},
        ]}
    [request] = [payload for route, _, payload in gateway.calls if ":generation:repair:" in route]
    [finding] = request["deterministic_failures"]
    assert finding["code"] == facts.P00_UNSOURCED and finding["path"] == "candidate_as/Материалы/P00/Текст"
    assert finding["actual"] == changed and "11:00" in finding["reason"]
    assert prepared["admitted_for_participant"]
    shown = prepared["compiled_case"]["participant_presentation"]["introduction"]
    assert shown == confirmed["compiled_case"]["participant_presentation"]["introduction"]
    assert B2B_CONTEXT in shown and follow_up in shown and shown.count("12:00") == 1 and "11:00" not in shown
    functional_gate(service.build_persistence_trace(snapshot, prepared), operation_id=bound["preparation_key"])


def test_test22_reproduction_separates_p00_follow_up_from_i02(snapshot_inputs):
    snapshot = _snapshot(snapshot_inputs, _choice("test22-follow-up-reproduction"))
    follow_up = next(record for record in snapshot["spec02_records"] if record["ref"] == "M05.limit")
    assert "специалист по качеству сможет представить 01.07.2025 к 12:00" in follow_up["text"]
    excerpt = "Следующую проверку можно получить 01.07.2025 к 12:00."
    gateway = FactsGateway(context=B2B_CONTEXT, p00_addition=excerpt, repaired_p00_addition=follow_up["text"])

    prepared = service.prepare(snapshot, gateway)

    repair = prepared["repair"]
    assert repair["outcome"] == "PASS"
    [request] = [payload for route, _, payload in gateway.calls if ":generation:repair:" in route]
    [failure] = request["deterministic_failures"]
    assert (failure["code"], failure["path"], failure["actual"]) == (
        facts.P00_UNSOURCED, "candidate_as/Материалы/P00/Текст", excerpt,
    )
    assert request["blocking_failures"] == []
    assert follow_up in request["spec02_records"]
    assert follow_up["text"] in service._material_text(prepared["candidate_as"], "P00")
    for material_id in facts.MATERIAL_IDS[1:]:
        assert service._material_text(prepared["candidate_as"], material_id) == service._material_text(
            repair["original_candidate_as"], material_id,
        )
    assert all(row["status"] == "PASS" and row["i02_basis"] == facts.PROOF_REFS
               for review_round in (repair["original_tester"], prepared["tester"]) for row in _i02(review_round))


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


class M02Gateway(FactsGateway):
    def __init__(self, transform, **kwargs):
        super().__init__(**kwargs)
        self.transform = transform

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing, _, _ = self.calls[-1]
        if ":generation:" in routing:
            candidate = json.loads(response.content)
            material = next(row for row in candidate["Материалы"] if row["MaterialID"] == "M02")
            material["Текст"] = self.transform(material["Текст"])
            response.content = json.dumps(candidate, ensure_ascii=False)
        return response


@pytest.mark.parametrize("scheme", ["weakens", "strengthens"])
def test_m02_slot_and_p00_single_sentence_with_semicolon_reach_both_roles(choices, snapshot_inputs, scheme):
    snapshot = _snapshot(snapshot_inputs, choices[scheme][0])
    records = snapshot["spec02_records"]
    follow_up = next(row["text"] for row in records if row["ref"] == "M05.limit")
    context = B2B_CONTEXT.removesuffix(".") + "; это моя регулярная задача."
    gateway = M02Gateway(lambda _: RULES["m02_text_slot"], context=context, p00_addition=follow_up)
    prepared = service.prepare(snapshot, gateway)

    assert prepared["admitted_for_participant"] and prepared["repair"] is None
    assert prepared["author_content_binding"]["record_bound_materials"] == ["M02"]
    candidate = prepared["candidate_as"]
    assert service._material_text(candidate, "M02") == "\n\n".join(
        row["text"] for row in records if row["material_id"] == "M02"
    )
    for _, _, payload in gateway.calls:
        if "review_dispatch" in payload:
            assert payload["candidate_as"] == candidate
    assert facts.presentation_matches(candidate, prepared["compiled_case"]["participant_presentation"])
    functional_gate(service.build_persistence_trace(snapshot, prepared), operation_id=snapshot["operation_id"])


@pytest.mark.parametrize("defect", ["duration", "status", "missing", "duplicate", "character"])
def test_submitted_m02_record_changes_still_fail(choices, snapshot_inputs, defect):
    snapshot = _snapshot(snapshot_inputs, choices["weakens"][0])
    record = next(row["text"] for row in snapshot["spec02_records"] if row["ref"] == "M02.duration")
    changed = {
        "duration": record.replace("Средний срок — ", "Средний срок — 9", 1),
        "status": record.replace("исходный план", "подтверждённый замер", 1),
        "missing": "",
        "duplicate": record + "\n\n" + record,
        "character": record.replace("–", "-", 1),
    }[defect]
    gateway = M02Gateway(lambda text: text.replace(record, changed))
    prepared = service.prepare(snapshot, gateway)
    assert not prepared["admitted_for_participant"]
    assert "record_bound_materials" not in prepared["author_content_binding"]
    [finding] = prepared["tester"]["aggregation"]["deterministic_failures"]
    assert (finding["code"], finding["record_ref"]) == ("SPEC02_RECORD_MISMATCH", "M02.duration")
