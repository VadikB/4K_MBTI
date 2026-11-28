import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from Api import m5_functional_generation_service as service


def add_adaptation_mappings(candidate, author):
    material_ids = [item["MaterialID"] for item in candidate["Материалы"]]
    event_ids = [item["EventID"] for item in candidate["События"]]
    character_ids = [item["CharacterID"] for item in candidate["Активные персонажи"]]
    for index, target in enumerate(candidate["IndicatorObservability"]):
        target.update({
            "material_refs": material_ids[:1],
            "event_refs": event_ids[:1],
            "character_refs": character_ids[:1],
            "authority_refs": ["participant"],
            "author_mapping": {
                "source_pointer": f"/IndicatorObservability/{index}",
                "source_checksum": service.checksum(author["IndicatorObservability"][index]),
            },
        })
    return candidate


class Gateway:
    enabled = True
    def __init__(self): self.profiles = []; self.generation_requirements = []; self.tester_payloads = []
    def chat_with_trace(self, messages, **kwargs):
        payload = json.loads(next(item["content"] for item in reversed(messages) if item["role"] == "user"))
        if ":generation:" in kwargs["routing_key"]:
            self.profiles.append(payload["profile"])
            self.generation_requirements.append(payload["requirements"])
            candidate = deepcopy(payload["author_as_example"])
            add_adaptation_mappings(candidate, payload["author_as_example"])
            content = json.dumps(candidate, ensure_ascii=False)
        else:
            self.tester_payloads.append(payload)
            required = (payload.get("applicability_plan") or {}).get("required_checks") or payload["protected_checks"]
            checks = [{"check_id": item["check_id"], "status": "PASS", "reason": "fixture", "findings": [],
                       "adversarial_review": {"candidate_conflicts": [], "resolution": "no conflict"}}
                      for item in required]
            envelope = {"checks": checks}
            if "candidate_checksum" in payload:
                envelope["candidate_checksum"] = payload["candidate_checksum"]
            content = json.dumps(envelope, ensure_ascii=False)
        return SimpleNamespace(content=content, sent={"parameters": kwargs},
                               provider={"finish_reason": "stop", "request_id": kwargs["routing_key"]})


def profile(task):
    return {"status": "ready", "base_role": "specialist_expert",
            "organization_context": {"operating_context": "test"},
            "role_profile": {"position_or_status": task, "responsibility_object": task, "authority": "analyse"},
            "user_context": {"regular_tasks": task, "decision_situations": task,
                             "constraints_and_interactions": "coordinate"}}


def test_shared_service_admits_only_after_deterministic_and_independent_checks():
    gateway = Gateway()
    first = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("credit risk"), operation_id="op-1")
    second = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("warehouse supply"), operation_id="op-2")
    result_a, result_b = service.prepare(first, gateway), service.prepare(second, gateway)
    assert result_a["admitted_for_participant"] is True
    assert result_b["admitted_for_participant"] is True
    assert result_a["input_snapshot_checksum"] != result_b["input_snapshot_checksum"]
    assert first["refs"]["package"] == {
        "id": "m5-functional-personalization-cases",
        "version": "0.5",
        "compiler": {
            "id": "m5-functional-json-compiler",
            "version": "0.5.0",
            "source_schema_profile": "functional-personalization-indicator-v2",
            "indicator_layer_contract": "m5-functional-indicator-two-layer/1.0.0",
        },
    }
    assert gateway.profiles[0]["user_context"]["regular_tasks"] != gateway.profiles[1]["user_context"]["regular_tasks"]
    assert "Предыдущая версия AS" in gateway.generation_requirements[0]["required_top_level_fields_exact"]
    assert gateway.generation_requirements[0]["omit_empty_required_fields"] is False
    assert result_a["tester"]["aggregation"]["status"] == "PASS"
    tester = next(payload for payload in gateway.tester_payloads if "applicability_plan" in payload)
    assert tester["required_output"]["checks"][0]["check_id"].startswith("exact id")
    assert all(len((payload.get("applicability_plan") or {}).get("required_checks")
                   or payload.get("protected_checks", [])) <= 8
               for payload in gateway.tester_payloads)
    assert result_a["tester"]["provider_operation"]["kind"] == "independent_tester_v2_batched"
    assert len(result_a["tester"]["provider_operation"]["batches"]) > 1
    tester_rules = tester["protocol_rules"]
    assert tester_rules["never_require_mutating_immutable_author_layer"] is True
    assert "hidden fact IDs are forbidden" in tester_rules["reference_namespaces_are_closed"]["material_refs"]
    challenger = next(payload for payload in gateway.tester_payloads if "protected_checks" in payload)
    assert challenger["rules"]["author_only_names_are_expected_provenance_and_must_not_be_changed"] is True
    assert challenger["rules"]["hidden_facts_are_verified_semantically_via_conditions_and_events"] is True
    assert result_a["compiled_case"]["author_assessment_situation"] == result_a["candidate_as"]
    assert result_a["compiled_case"]["author_as_source"]["sha256"] == result_a["candidate_checksum"]
    assert set(result_a["execution_rules"]["cases"]) == {"CASE.SPEC.01"}


def test_provider_cannot_overwrite_frozen_author_indicator_content():
    changed_fields = {
        "K1.I01": ("Конкретное условие", "Что сохранить при адаптации", "Дефект потери"),
        "K1.I13": ("Конкретное условие", "Что сохранить при адаптации"),
        "K1.I14": ("Конкретное условие", "Что сохранить при адаптации", "Дефект потери"),
        "K4.I06": ("Дефект потери",),
    }

    class PilotMutationGateway(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            payload = json.loads(next(item["content"] for item in reversed(messages)
                                      if item["role"] == "user"))
            if ":generation:" in kwargs["routing_key"]:
                candidate = deepcopy(payload["author_as_example"])
                for target in candidate["IndicatorObservability"]:
                    for field in changed_fields.get(target["IndicatorID"], ()):
                        target[field] = "LLM_CHANGED_AUTHOR_CONTENT"
                add_adaptation_mappings(candidate, payload["author_as_example"])
                return SimpleNamespace(content=json.dumps(candidate, ensure_ascii=False), sent={},
                                       provider={"finish_reason": "stop"})
            return super().chat_with_trace(messages, **kwargs)

    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="a06-pilot-regression",
    )
    result = service.prepare(snapshot, PilotMutationGateway())

    expected = {item["IndicatorID"]: item
                for item in snapshot["author_as_example"]["IndicatorObservability"]}
    actual = {item["IndicatorID"]: item for item in result["candidate_as"]["IndicatorObservability"]}
    adapted = {item["IndicatorID"]: item
               for item in result["candidate_as"]["IndicatorTargetLayers"]["adapted"]["targets"]}
    assert result["admitted_for_participant"] is True
    assert result["repair"] is None
    assert result["generation_operation"]["kind"] == "generation"
    assert result["deterministic_validation"]["status"] == "PASS"
    assert result["author_content_binding"]["changed"] is True
    assert (result["author_content_binding"]["provider_candidate_checksum"]
            != result["candidate_checksum"])
    for indicator_id, fields in changed_fields.items():
        for field in fields:
            assert actual[indicator_id][field] == expected[indicator_id][field]
            assert adapted[indicator_id][field] == "LLM_CHANGED_AUTHOR_CONTENT"


def test_saved_r10_pilot_uses_adapted_sales_view_for_semantic_review():
    root = Path(__file__).resolve().parents[2]
    evidence = json.loads((root / "docs/evc/evidence/"
        "r10-c01-sales-real-provider-attempt-raw-2026-10-26.json").read_text())
    payload = json.loads(evidence["repair"]["original_tester"]["provider_operation"]
                         ["sent"]["messages"][-1]["content"])
    bound = payload["candidate_as"]
    author = bound["IndicatorTargetLayers"]["author"]["targets"]
    adapted = bound["IndicatorTargetLayers"]["adapted"]["targets"]
    assert "Елены" in author[0]["Конкретное условие"]
    assert "Артёма" in adapted[0]["Конкретное условие"]
    assert adapted[0]["material_refs"] == ["M01", "M02"]

    concrete = service.concrete_adapted_candidate(bound)

    assert concrete["IndicatorObservability"] == adapted
    assert "IndicatorTargetLayers" not in concrete
    assert "Артёма" in concrete["IndicatorObservability"][0]["Конкретное условие"]


def test_repair_receives_concrete_projection_and_two_layer_requirements():
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="repair-two-layer",
    )
    generated = service.generate(snapshot, Gateway())
    captured = {}

    class RepairGateway(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            payload = json.loads(messages[-1]["content"])
            captured.update(payload)
            return SimpleNamespace(content=json.dumps(payload["rejected_candidate_as"], ensure_ascii=False),
                                   sent={"parameters": kwargs},
                                   provider={"finish_reason": "stop", "request_id": kwargs["routing_key"]})

    tested = {"aggregation": {"blocking_failures": [{"code": "fixture"}],
                              "deterministic_failures": []}}
    repaired = service.repair_candidate(snapshot, generated, tested, RepairGateway())

    assert "IndicatorTargetLayers" not in captured["rejected_candidate_as"]
    assert (captured["rejected_candidate_as"]["IndicatorObservability"]
            == generated["candidate_as"]["IndicatorTargetLayers"]["adapted"]["targets"])
    requirements = captured["requirements"]["indicator_target_layers"]
    assert requirements["required_fields_per_adapted_target"] == list(service.ADAPTED_TARGET_FIELDS)
    assert requirements["preserve_existing_valid_references"] is True
    assert repaired["deterministic_validation"]["status"] == "PASS"


@pytest.mark.parametrize("case_id", ["CASE.SPEC.01", "CASE.SPEC.02"])
def test_repair_receives_same_frozen_content_contract_as_generation(case_id):
    class CaptureGateway(Gateway):
        def __init__(self):
            super().__init__()
            self.messages = []

        def chat_with_trace(self, messages, **kwargs):
            self.messages.append(deepcopy(messages))
            return super().chat_with_trace(messages, **kwargs)

    snapshot = service.build_historical_input_snapshot(case_id=case_id, profile=profile("synthetic tasks"),
        operation_id="repair-contract", synthetic=True)
    gateway = CaptureGateway()
    generation = service.generate(snapshot, gateway)
    tested = {"aggregation": {"blocking_failures": [{"code": "SYNTHETIC_FAILURE"}],
                              "deterministic_failures": []}}
    repaired = service.repair_candidate(snapshot, generation, tested, gateway)
    contract_message = {"role": "system", "content": "Содержательный контракт:\n" +
        service._frozen_file(snapshot, "generation_contract").read_text(encoding="utf-8")}

    assert gateway.messages[0].count(contract_message) == 1
    assert gateway.messages[1].count(contract_message) == 1
    assert json.loads(gateway.messages[1][-1]["content"])["blocking_failures"] == tested["aggregation"]["blocking_failures"]
    operation = repaired["provider_operation"]
    assert operation["input_checksum"] == service.checksum(gateway.messages[1])
    assert operation["operation_id"] == "repair-contract:generation:repair:" + operation["input_checksum"][:12]


def test_repair_reads_contract_from_snapshot_ref_not_default_package(tmp_path):
    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.02", profile=profile("synthetic tasks"),
        operation_id="repair-frozen-contract", synthetic=True)
    generation = service.generate(snapshot, Gateway())
    # Technical snapshot fixture: whitespace differs, normative content is unchanged.
    contract = service._frozen_file(snapshot, "generation_contract").read_bytes() + b"\n"
    frozen = tmp_path / "frozen-contract.json"
    frozen.write_bytes(contract)
    snapshot["refs"]["generation_contract"] = {"path": str(frozen), "sha256": service.checksum(contract)}
    captured = []

    class RepairGateway(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            captured.extend(messages)
            return super().chat_with_trace(messages, **kwargs)

    service.repair_candidate(snapshot, generation,
        {"aggregation": {"blocking_failures": [], "deterministic_failures": []}}, RepairGateway())

    assert {"role": "system", "content": "Содержательный контракт:\n" + contract.decode()} in captured


@pytest.mark.parametrize("failure", ["checksum", "unavailable"])
def test_repair_rejects_broken_frozen_contract_before_gateway(failure):
    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.02", profile=profile("synthetic tasks"),
        operation_id="repair-invalid-contract", synthetic=True)
    generation = service.generate(snapshot, Gateway())
    if failure == "checksum":
        snapshot["refs"]["generation_contract"]["sha256"] = "0" * 64
        expected = "CYCLE_DEPENDENCY_CHECKSUM_MISMATCH:generation_contract"
    else:
        snapshot["refs"]["generation_contract"]["path"] += ".missing"
        expected = "CYCLE_DEPENDENCY_UNAVAILABLE:generation_contract"
    gateway = Gateway()

    with pytest.raises(ValueError, match=expected):
        service.repair_candidate(snapshot, generation,
            {"aggregation": {"blocking_failures": [], "deterministic_failures": []}}, gateway)
    assert gateway.profiles == []


def test_repeated_blocking_failure_is_not_admitted_after_single_repair():
    class AlwaysRejectedGateway(Gateway):
        def __init__(self):
            super().__init__()
            self.operations = []

        def chat_with_trace(self, messages, **kwargs):
            self.operations.append(kwargs["routing_key"])
            response = super().chat_with_trace(messages, **kwargs)
            if ":tester:" in kwargs["routing_key"]:
                raw = json.loads(response.content)
                for check in raw["checks"]:
                    if check["check_id"] == "critical_prohibition:02":
                        check.update(status="FAIL", reason="Synthetic persistent blocking failure",
                            findings=[{"code": "SYNTHETIC_BLOCKING", "severity": "blocking",
                                "paths": ["candidate_as"], "reason": "Synthetic fixture",
                                "requirement_ref": check["check_id"]}])
                response.content = json.dumps(raw)
            return response

    gateway = AlwaysRejectedGateway()
    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.02", profile=profile("synthetic tasks"),
        operation_id="repair-remains-rejected", synthetic=True)
    result = service.prepare(snapshot, gateway)

    assert result["repair"]["original_tester"]["aggregation"]["status"] == "FAIL"
    assert result["tester"]["aggregation"]["status"] == "FAIL"
    assert result["admitted_for_participant"] is False
    assert result["compiled_case"] is None and result["execution_rules"] is None
    assert sum(":generation:repair:" in operation for operation in gateway.operations) == 1
    assert sum(":generation:" in operation for operation in gateway.operations) == 2


def test_author_binding_does_not_recreate_missing_indicator_target():
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="a06-missing-target",
    )
    candidate = deepcopy(snapshot["author_as_example"])
    candidate["IndicatorObservability"].pop()

    bound = service.bind_frozen_author_indicator_content(snapshot, candidate)
    validation = service.deterministic_checks(snapshot, bound)

    assert len(bound["IndicatorObservability"]) == len(snapshot["author_as_example"]["IndicatorObservability"])
    assert len(bound["IndicatorTargetLayers"]["adapted"]["targets"]) == len(candidate["IndicatorObservability"])
    assert validation["status"] == "FAIL"
    assert next(item for item in validation["checks"]
                if item["code"] == "indicator_adapted_target_set")["result"] == "FAIL"


def test_two_layer_contract_accepts_valid_adaptation_and_compiles_it():
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="two-layer-positive",
    )
    result = service.prepare(snapshot, Gateway())

    layers = result["candidate_as"]["IndicatorTargetLayers"]
    assert result["admitted_for_participant"] is True
    assert layers["author"]["targets"] == snapshot["author_as_example"]["IndicatorObservability"]
    assert layers["author"]["checksum"] == service.checksum(layers["author"]["targets"])
    assert layers["adapted"]["checksum"] == service.checksum(layers["adapted"]["targets"])
    compiled = {item["indicator_id"]: item for item in result["compiled_case"]["indicator_targets"]}
    adapted = {item["IndicatorID"]: item for item in layers["adapted"]["targets"]}
    assert compiled["K1.I01"]["observation_condition"] == adapted["K1.I01"]["Конкретное условие"]
    assert compiled["K1.I01"]["author_basis"]["target_checksum"] == service.checksum(
        layers["author"]["targets"][0]
    )
    assert compiled["K1.I01"]["material_refs"] == adapted["K1.I01"]["material_refs"]
    assert compiled["K1.I01"]["event_refs"] == adapted["K1.I01"]["event_refs"]
    assert compiled["K1.I01"]["character_refs"] == adapted["K1.I01"]["character_refs"]
    assert compiled["K1.I01"]["authority_refs"] == adapted["K1.I01"]["authority_refs"]


def test_two_layer_contract_rejects_lost_condition_bad_reference_and_authority():
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="two-layer-negative",
    )
    gateway = Gateway()
    generated = service.generate(snapshot, gateway)
    targets = generated["candidate_as"]["IndicatorTargetLayers"]["adapted"]["targets"]
    targets[0]["Конкретное условие"] = ""
    targets[1]["material_refs"] = ["UNKNOWN_MATERIAL"]
    targets[2]["authority_refs"] = ["character:UNKNOWN"]
    generated["candidate_as"]["IndicatorTargetLayers"]["adapted"]["checksum"] = service.checksum(targets)

    validation = service.deterministic_checks(snapshot, generated["candidate_as"])

    failure = next(item for item in validation["checks"]
                   if item["code"] == "indicator_adaptation_references")
    assert validation["status"] == "FAIL"
    assert failure["result"] == "FAIL"
    assert failure["actual"][0]["empty_condition"] is True
    assert failure["actual"][1]["material_refs"] == ["UNKNOWN_MATERIAL"]
    assert failure["actual"][2]["authority_refs"] == ["character:UNKNOWN"]


def test_two_layer_contract_rejects_duplicate_adapted_target_before_mapping():
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="two-layer-duplicate",
    )
    generated = service.generate(snapshot, Gateway())
    targets = generated["candidate_as"]["IndicatorTargetLayers"]["adapted"]["targets"]
    targets[1] = deepcopy(targets[0])
    generated["candidate_as"]["IndicatorTargetLayers"]["adapted"]["checksum"] = service.checksum(targets)

    validation = service.deterministic_checks(snapshot, generated["candidate_as"])

    failure = next(item for item in validation["checks"]
                   if item["code"] == "indicator_adapted_target_set")
    assert validation["status"] == "FAIL"
    assert failure["result"] == "FAIL"
    assert failure["actual"][1]["duplicate_ids"] == [targets[0]["IndicatorID"]]


def test_two_layer_contract_rejects_semantic_substitution_from_independent_tester():
    class SemanticSubstitutionGateway(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            if ":tester:" in kwargs["routing_key"]:
                payload = json.loads(next(item["content"] for item in reversed(messages)
                                          if item["role"] == "user"))
                checks = []
                for item in payload["applicability_plan"]["required_checks"]:
                    failed = item["check_id"].startswith("indicator:")
                    checks.append({
                        "check_id": item["check_id"], "status": "FAIL" if failed else "PASS",
                        "reason": "meaning substituted" if failed else "fixture",
                        "findings": ([{"code": "ADAPTATION_MEANING_SUBSTITUTED", "severity": "blocking",
                                      "paths": ["candidate_as.IndicatorTargetLayers.adapted"],
                                      "reason": "существенное условие подменено",
                                      "requirement_ref": item["check_id"]}] if failed else []),
                        "adversarial_review": {"candidate_conflicts": [], "resolution": "checked"},
                    })
                return SimpleNamespace(content=json.dumps({"candidate_checksum": payload.get("candidate_checksum"),
                                                           "checks": checks}), sent={},
                                       provider={"finish_reason": "stop"})
            return super().chat_with_trace(messages, **kwargs)

    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("sales"), operation_id="two-layer-semantic",
    )
    generation = service.generate(snapshot, SemanticSubstitutionGateway())
    tested = service.test_candidate(snapshot, generation, SemanticSubstitutionGateway())
    assert tested["aggregation"]["status"] == "FAIL"
    assert tested["aggregation"]["admitted_for_participant"] is False


def test_frozen_package_03_snapshot_keeps_legacy_handoff_contract():
    class LegacyGateway(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            payload = json.loads(next(item["content"] for item in reversed(messages)
                                      if item["role"] == "user"))
            if ":generation:" in kwargs["routing_key"]:
                return SimpleNamespace(
                    content=json.dumps(payload["author_as_example"], ensure_ascii=False),
                    sent={}, provider={"finish_reason": "stop"},
                )
            return super().chat_with_trace(messages, **kwargs)

    package_03 = service.ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization/0.3"
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("legacy"), operation_id="legacy-03",
        source_root=package_03 / "sources/functional-v0.2",
    )
    prepared = service.prepare(snapshot, LegacyGateway())
    trace = service.build_persistence_trace(snapshot, prepared)

    assert prepared["admitted_for_participant"] is True
    assert "IndicatorTargetLayers" not in prepared["candidate_as"]
    assert trace["schema_version"] == 2
    assert "indicator_target_layers_checksum" not in trace


def test_shared_service_closes_admission_when_tester_omits_required_checks():
    class EmptyTester(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            if ":tester:" in kwargs["routing_key"]:
                return SimpleNamespace(content='{"checks":[]}', sent={}, provider={"finish_reason":"stop"})
            return super().chat_with_trace(messages, **kwargs)
    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("risk"), operation_id="op-x")
    result = service.prepare(snapshot, EmptyTester())
    assert result["admitted_for_participant"] is False
    assert result["tester"]["aggregation"]["status"] == "INCOMPLETE"
    assert result["compiled_case"] is None and result["execution_rules"] is None


def test_tester_rejects_check_returned_by_wrong_batch():
    class MisroutedGateway(Gateway):
        def __init__(self):
            super().__init__()
            self.first_check = None
            self.returned_once = False

        def chat_with_trace(self, messages, **kwargs):
            response = super().chat_with_trace(messages, **kwargs)
            if ":tester:" in kwargs["routing_key"]:
                body = json.loads(response.content)
                if self.first_check is None:
                    self.first_check = body["checks"].pop(0)
                elif not self.returned_once:
                    body["checks"].append(self.first_check)
                    self.returned_once = True
                response.content = json.dumps(body)
            return response

    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("risk"),
                                            operation_id="tester-batch-binding")
    result = service.prepare(snapshot, MisroutedGateway())
    assert result["admitted_for_participant"] is False
    missing = next(item for item in result["tester"]["checks"]
                   if item["check_id"] == result["tester"]["provider_operation"]["batches"][0]["required_check_ids"][0])
    assert missing["status"] == "NOT_RUN", missing


@pytest.mark.parametrize("stage", ["tester", "challenger"])
@pytest.mark.parametrize("binding", ["missing", "foreign"])
def test_protocol_v2_rejects_unbound_candidate_review(stage, binding):
    class UnboundGateway(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            response = super().chat_with_trace(messages, **kwargs)
            if f":{stage}:" in kwargs["routing_key"]:
                body = json.loads(response.content)
                if binding == "missing":
                    body.pop("candidate_checksum")
                else:
                    body["candidate_checksum"] = service.checksum({"synthetic_candidate": "other"})
                response.content = json.dumps(body)
            return response

    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("risk"),
                                            operation_id=f"candidate-binding-{stage}-{binding}")
    result = service.prepare(snapshot, UnboundGateway())
    assert snapshot["refs"]["protocol_package"]["version"] == "2.0.0"
    assert result["admitted_for_participant"] is False
    assert result["tester"]["aggregation"]["status"] == "INCOMPLETE"
    confidentiality = next(item for item in result["tester"]["checks"]
                           if item["check_id"] == "common.confidentiality")
    assert confidentiality["status"] == "TECHNICAL_ERROR"
    assert ("не содержит привязки" if binding == "missing" else "другому кандидату") in confidentiality["reason"]


def test_frozen_protocol_v1_still_accepts_its_original_checks_only_envelope():
    snapshot = service.build_historical_input_snapshot(
        case_id="CASE.SPEC.01", profile=profile("legacy"), operation_id="protocol-v1-compatibility",
        protocol_package=service.ROOT / "assessment_definitions/prompts/m5_functional_protocol/v1",
    )
    assert snapshot["refs"]["protocol_package"]["version"] == "1.0.0"
    snapshot["refs"].pop("protocol_package")  # pre-v2 frozen snapshot shape
    gateway = Gateway()
    result = service.prepare(snapshot, gateway)
    assert "candidate_checksum" not in gateway.tester_payloads[0]
    assert result["admitted_for_participant"] is True


def test_malformed_provider_json_is_retried_once_without_salvaging_fragments():
    class MalformedOnce(Gateway):
        def __init__(self): super().__init__(); self.calls = 0
        def chat_with_trace(self, messages, **kwargs):
            self.calls += 1
            response = super().chat_with_trace(messages, **kwargs)
            if self.calls == 1: response.content += '{"second":"object"}'
            return response
    gateway = MalformedOnce()
    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("risk"), operation_id="op-r")
    result = service.prepare(snapshot, gateway)
    assert result["admitted_for_participant"] is True
    assert result["generation_operation"]["parse_failures"][0]["code"] == "PROVIDER_JSON_INVALID"
    tester_batches = len(result["tester"]["provider_operation"]["batches"])
    challenger_batches = len(result["tester"]["challenger_operation"]["batches"])
    assert gateway.calls == 2 + tester_batches + challenger_batches


def test_blocking_tester_failure_triggers_one_full_repair_and_retest():
    class RepairingGateway(Gateway):
        def __init__(self): super().__init__(); self.tester_calls = 0
        def chat_with_trace(self, messages, **kwargs):
            if ":tester:" in kwargs["routing_key"]:
                self.tester_calls += 1
                if self.tester_calls == 1:
                    payload = json.loads(next(x["content"] for x in reversed(messages) if x["role"] == "user"))
                    required = payload["applicability_plan"]["required_checks"]
                    checks = []
                    for item in required:
                        failed = item["check_id"] == "common.professional_consistency"
                        checks.append({"check_id": item["check_id"], "status": "FAIL" if failed else "PASS",
                            "reason": "fixture blocking mismatch" if failed else "fixture pass",
                            "findings": ([{"code": "ROLE_MISMATCH", "severity": "blocking",
                                "paths": ["candidate_as.role"], "reason": "fixture",
                                "requirement_ref": item["check_id"]}] if failed else []),
                            "adversarial_review": {"candidate_conflicts": [], "resolution": "fixture"}})
                    return SimpleNamespace(content=json.dumps({"candidate_checksum": payload.get("candidate_checksum"),
                                                               "checks": checks}), sent={},
                                           provider={"finish_reason": "stop"})
            return super().chat_with_trace(messages, **kwargs)

    snapshot = service.build_historical_input_snapshot(case_id="CASE.SPEC.01", profile=profile("risk"), operation_id="op-repair")
    result = service.prepare(snapshot, RepairingGateway())
    assert result["admitted_for_participant"] is True
    assert result["repair"]["original_tester"]["aggregation"]["status"] == "FAIL"
    assert result["repair"]["repair_generation_operation"]["kind"] == "generation_repair"
    assert result["repair"]["repair_generation_operation"]["prompt_ref"] == {
        "id": "m5_functional_repair", "version": "1.0.0",
        "checksum": "d0b424cbff9000dfd3aa55341f89c63f20964c254a0077dc65cf95d90c77ccf0",
    }
    assert result["tester"]["aggregation"]["status"] == "PASS"


@pytest.mark.parametrize('mutation', ['pass_blocking', 'fail_without_basis', 'checksum', 'missing'])
@pytest.mark.parametrize('reviewer', ['tester', 'challenger'])
def test_admission01_protocol_failure_never_requests_candidate_repair(mutation, reviewer, record_property):
    class BrokenReview(Gateway):
        def __init__(self):
            super().__init__()
            self.repairs = 0

        def chat_with_trace(self, messages, **kwargs):
            self.repairs += int(':generation:repair:' in kwargs['routing_key'])
            response = super().chat_with_trace(messages, **kwargs)
            if f':{reviewer}:' in kwargs['routing_key']:
                raw = json.loads(response.content)
                check = next((x for x in raw['checks'] if x['check_id'] == 'common.authority'), None)
                if check:
                    if mutation == 'pass_blocking':
                        check['findings'] = [{'severity': 'blocking'}]
                    elif mutation == 'fail_without_basis':
                        check.update(status='FAIL', findings=[{'severity': 'blocking'}])
                    elif mutation == 'checksum':
                        raw['candidate_checksum'] = '0' * 64
                    else:
                        raw['checks'].remove(check)
                response.content = json.dumps(raw)
            return response

    gateway = BrokenReview()
    snapshot = service.build_historical_input_snapshot(case_id='CASE.SPEC.01', profile=profile('synthetic'),
                                           operation_id=f'admission01-{reviewer}-{mutation}', synthetic=True)
    result = service.prepare(snapshot, gateway)
    record_property('generation_calls', len(gateway.profiles))
    record_property('repair_calls', gateway.repairs)
    assert not result['admitted_for_participant']
    assert result['compiled_case'] is None
    assert gateway.repairs == 0
    assert result['tester']['aggregation']['status'] == 'INCOMPLETE'
    assert result['tester']['aggregation']['verification_errors']


def test_admission01_tester_block_survives_incomplete_challenger_and_is_retested_after_repair(record_property):
    class MixedReview(Gateway):
        def __init__(self):
            super().__init__()
            self.repaired = False
            self.repairs = 0
            self.repair_payload = None

        def chat_with_trace(self, messages, **kwargs):
            key = kwargs['routing_key']
            if ':generation:repair:' in key:
                self.repairs += 1
                self.repaired = True
                self.repair_payload = json.loads(next(x['content'] for x in reversed(messages) if x['role'] == 'user'))
            response = super().chat_with_trace(messages, **kwargs)
            if ':generation:repair:' in key:
                candidate = json.loads(response.content)
                candidate['Название'] += ' — синтетическая исправленная редакция'
                response.content = json.dumps(candidate)
            if not self.repaired and (':tester:' in key or ':challenger:' in key):
                raw = json.loads(response.content)
                check = next((x for x in raw['checks'] if x['check_id'] == 'common.authority'), None)
                if check:
                    if ':tester:' in key:
                        check.update(status='FAIL', reason='synthetic localized defect', findings=[{
                            'code': 'SYNTHETIC_AUTHORITY', 'severity': 'blocking',
                            'paths': ['candidate_as.Вводная участнику'], 'reason': 'synthetic basis',
                            'requirement_ref': 'common.authority'}])
                    else:
                        raw['checks'].remove(check)
                response.content = json.dumps(raw)
            return response

    gateway = MixedReview()
    snapshot = service.build_historical_input_snapshot(case_id='CASE.SPEC.01', profile=profile('synthetic'),
                                           operation_id='admission01-mixed', synthetic=True)
    result = service.prepare(snapshot, gateway)
    record_property('generation_calls', len(gateway.profiles))
    record_property('repair_calls', gateway.repairs)
    record_property('tested_candidate_checksum', result['tester']['candidate_checksum'])
    assert gateway.repairs == 1
    original = result['repair']['original_tester']
    assert original['aggregation']['blocking_failures'][0]['findings'][0]['code'] == 'SYNTHETIC_AUTHORITY'
    assert original['aggregation']['incomplete_checks']
    assert original['candidate_checksum'] == result['repair']['original_candidate_checksum']
    assert gateway.repair_payload['blocking_failures']
    assert result['candidate_checksum'] != result['repair']['original_candidate_checksum']
    assert result['tester']['candidate_checksum'] == result['candidate_checksum']
    assert result['admitted_for_participant']


@pytest.mark.parametrize('field,value', [
    ('Активные персонажи', None), ('Активные персонажи', {}),
    ('Активные персонажи', [None]), ('Активные персонажи', [{'CharacterID': []}]),
    ('Активные персонажи', [{'CharacterID': 7}]),
    ('Материалы', [{'MaterialID': []}]), ('Стартовые MaterialIDs', [{}]),
])
@pytest.mark.parametrize('stage', ['generation', 'repair'])
def test_admission01_malformed_candidate_is_structured_validation_failure(field, value, stage):
    class MalformedCandidate(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            response = super().chat_with_trace(messages, **kwargs)
            if ':generation:' in kwargs['routing_key']:
                candidate = json.loads(response.content)
                candidate[field] = value
                response.content = json.dumps(candidate)
            return response

    snapshot = service.build_historical_input_snapshot(case_id='CASE.SPEC.01', profile=profile('synthetic'),
                                           operation_id='admission01-shape', synthetic=True)
    gateway = MalformedCandidate()
    if stage == 'generation':
        result = service.generate(snapshot, gateway)
    else:
        original = service.generate(snapshot, Gateway())
        result = service.repair_candidate(snapshot, original,
            {'aggregation': {'blocking_failures': [], 'deterministic_failures': []}}, gateway)
    validation = result['deterministic_validation']
    assert validation['status'] == 'FAIL'
    assert any(error['error_class'] == 'candidate_validation' and field in error['path']
               and error['check'] for error in validation['errors'])


@pytest.mark.parametrize('case_id', ['CASE.SPEC.02', 'CASE.SPEC.07'])
def test_admission01_written_case_accepts_empty_character_namespace(case_id):
    snapshot = service.build_historical_input_snapshot(case_id=case_id, profile=profile('synthetic'),
                                           operation_id='admission01-empty-characters', synthetic=True)
    assert snapshot['author_as_example']['Активные персонажи'] == []
    result = service.prepare(snapshot, Gateway())
    assert result['admitted_for_participant']


@pytest.mark.parametrize('stage', ['tester', 'challenger'])
@pytest.mark.parametrize('exhausted', [False, True])
def test_admission01_json_retry_keeps_same_candidate_and_existing_limit(stage, exhausted, record_property):
    class ReviewJson(Gateway):
        def __init__(self):
            super().__init__()
            self.calls = []
            self.review_candidates = []

        def chat_with_trace(self, messages, **kwargs):
            key = kwargs['routing_key']
            self.calls.append(key)
            response = super().chat_with_trace(messages, **kwargs)
            if f':{stage}:01:' in key:
                payload = json.loads(next(x['content'] for x in reversed(messages) if x['role'] == 'user'))
                self.review_candidates.append(payload['candidate_checksum'])
                if exhausted or not key.endswith(':json-retry'):
                    response.content = '{"checks":'
            return response

    snapshot = service.build_historical_input_snapshot(case_id='CASE.SPEC.01', profile=profile('synthetic'),
                                           operation_id='admission01-json', synthetic=True)
    gateway = ReviewJson()
    result = service.prepare(snapshot, gateway)
    record_property('generation_calls', sum(':generation:' in key for key in gateway.calls))
    record_property('repair_calls', sum(':generation:repair:' in key for key in gateway.calls))
    record_property('technical_review_attempts', len(gateway.review_candidates))
    assert len(gateway.review_candidates) == 2
    assert len(set(gateway.review_candidates)) == 1
    assert sum(':generation:' in key for key in gateway.calls) == 1
    assert result['repair'] is None
    assert result['admitted_for_participant'] is (not exhausted)
    if exhausted:
        assert result['tester']['aggregation']['status'] == 'INCOMPLETE'
        assert any(x['code'] == 'PROVIDER_JSON_INVALID_RETRY_EXHAUSTED'
                   for x in result['tester']['aggregation']['verification_errors'])


@pytest.mark.parametrize('stage', ['generation', 'repair'])
@pytest.mark.parametrize('field,value', [('character_refs', ['MISSING']), ('material_refs', [{}]),
                                       ('event_refs', None), ('authority_refs', [42])])
def test_admission01_bad_reference_is_checked_in_generated_and_repaired_candidate(stage, field, value):
    class InvalidReference(Gateway):
        def chat_with_trace(self, messages, **kwargs):
            response = super().chat_with_trace(messages, **kwargs)
            if ':generation:' in kwargs['routing_key']:
                candidate = json.loads(response.content)
                candidate['IndicatorObservability'][0][field] = value
                response.content = json.dumps(candidate)
            return response

    snapshot = service.build_historical_input_snapshot(case_id='CASE.SPEC.01', profile=profile('synthetic'),
                                           operation_id='admission01-bad-ref', synthetic=True)
    if stage == 'generation':
        result = service.generate(snapshot, InvalidReference())
    else:
        result = service.repair_candidate(snapshot, service.generate(snapshot, Gateway()),
            {'aggregation': {'blocking_failures': [], 'deterministic_failures': []}}, InvalidReference())
    failure = next(x for x in result['deterministic_validation']['checks']
                   if x['code'] == 'indicator_adaptation_references')
    assert failure['result'] == 'FAIL'
    assert field in str(failure['actual'])
