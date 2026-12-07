from copy import deepcopy

import pytest

from Api import m5_specialist_policy as policy
from Api import m5_specialist_supplements as supplements
from Api.m5_functional_generation_service import _merged_supplements
from Api.m5_participant_grounding import bind_p00
from Api.m5_specialist_supplements import alarm_gaps, bind_sources


@pytest.fixture
def snapshot():
    ref = policy.binding_ref(
        {"code": "specialist_pilot", "version": "2.2"},
        {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"},
        version="1.2",
    )
    return {
        "refs": {policy.DEPENDENCY: ref},
        "profile": {"user_context": {"decision_situations": ["Для сравнения беру горизонт 12 месяцев."]},
                    "organization_context": {"business_processes": "Плановый горизонт 12 месяцев."}},
    }


@pytest.fixture
def candidate():
    return {"Материалы": [{"MaterialID": "M01", "Текст": "В задаче используется горизонт 12 месяцев."}]}


def row(source):
    return {"key": "cost_horizon", "label": "Горизонт расчёта затрат", "material_id": "M01",
            "quote": "горизонт 12 месяцев", "source": source}


def test_supplements_bind_the_material_and_distinguish_confirmed_answers(snapshot, candidate):
    participant = row({"kind": "participant_answer", "path": "/user_context/decision_situations/0",
                       "quote": "горизонт 12 месяцев"})
    confirmed = bind_sources(snapshot, candidate, [participant])
    assert alarm_gaps(confirmed, snapshot=snapshot, accepted=True) == []
    organization = row({"kind": "organization_context", "path": "/organization_context/business_processes",
                        "quote": "горизонт 12 месяцев"})
    training = row({"kind": "training_condition"})
    for received in (organization, training):
        sourced = bind_sources(snapshot, candidate, [received])
        assert sourced == confirmed
        assert alarm_gaps(sourced, snapshot=snapshot, accepted=True) == []


def test_supplement_reports_an_organization_fact_absent_from_answers(snapshot, candidate):
    snapshot["profile"]["user_context"]["decision_situations"] = ["Сравниваю условия поставки."]
    organization = row({"kind": "organization_context", "path": "/organization_context/business_processes",
                        "quote": "горизонт 12 месяцев"})
    gaps = alarm_gaps(bind_sources(snapshot, candidate, [organization]), snapshot=snapshot, accepted=True)
    assert gaps[0]["applied"] is True
    assert gaps[0]["source"] == {"kind": "organization_context", "ref": "/organization_context/business_processes"}


def test_frozen_policy_1_0_replays_the_original_organization_source(snapshot, candidate):
    snapshot["refs"][policy.DEPENDENCY] = policy.binding_ref(
        {"code": "specialist_pilot", "version": "2.2"},
        {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"},
        version="1.0",
    )
    organization = row({"kind": "organization_context", "path": "/organization_context/business_processes",
                        "quote": "горизонт 12 месяцев"})
    assert bind_sources(snapshot, candidate, [organization]) == [organization]


def test_same_value_in_another_topic_does_not_close_the_gap(snapshot, candidate):
    snapshot["profile"]["user_context"]["decision_situations"] = ["Сопровождаю гарантию 12 месяцев."]
    item = row({"kind": "organization_context", "path": "/organization_context/business_processes", "quote": "12 месяцев"})
    assert bind_sources(snapshot, candidate, [item]) == [item]


@pytest.mark.parametrize("source", [
    {"kind": "participant_answer", "path": "/user_context/regular_tasks", "quote": "горизонт 12 месяцев"},
    {"kind": "organization_context", "path": "/organization_context/business_processes", "quote": "ровно 19 дней"},
    {"kind": "industry_reference", "ref": "неутверждённый"},
])
def test_supplement_rejects_source_substitution(snapshot, candidate, source):
    with pytest.raises(ValueError, match="M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"):
        bind_sources(snapshot, candidate, [row(source)])


def test_repair_keeps_one_gap_with_final_text_or_explicitly_unapplied(snapshot, candidate):
    snapshot["profile"]["user_context"] = {}
    item = row({"kind": "training_condition"})
    assert bind_sources(snapshot, candidate, [item]) == [item]
    changed = {**item, "quote": "горизонт 6 месяцев"}
    final = _merged_supplements([item], [changed])
    assert len(final) == 1
    assert alarm_gaps(final, snapshot=snapshot, accepted=True)[0]["supplement"] == changed["quote"]
    removed = _merged_supplements([item], [])
    assert alarm_gaps(removed, snapshot=snapshot, accepted=True)[0]["applied"] is False
    assert alarm_gaps([item], snapshot=snapshot, accepted=False)[0]["applied"] is False
    with pytest.raises(ValueError, match="M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"):
        bind_sources(snapshot, candidate, [changed])


def test_repair_moves_a_gap_to_the_confirmed_source_under_same_key(snapshot, candidate):
    original = {**row({"kind": "training_condition"}), "quote": "горизонт 6 месяцев"}
    repaired = row({"kind": "participant_answer", "path": "/user_context/decision_situations/0",
                    "quote": "горизонт 12 месяцев"})
    initial = {"Материалы": [{"MaterialID": "M01", "Текст": "В задаче используется горизонт 6 месяцев."}]}
    pending = bind_sources(snapshot, initial, [original])
    final = bind_sources(snapshot, candidate, [repaired])
    assert len(alarm_gaps(pending, snapshot=snapshot, accepted=False)) == 1
    assert _merged_supplements(pending, final) == final
    assert alarm_gaps(final, snapshot=snapshot, accepted=True) == []


@pytest.fixture
def strict_snapshot(snapshot):
    snapshot["refs"][policy.DEPENDENCY] = policy.binding_ref(
        {"code": "specialist_pilot", "version": "2.2"},
        {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"},
    )
    snapshot["as_contract"] = {"fields": {"AssessmentSituationID": "", "Материалы": ""}}
    return snapshot


@pytest.fixture
def strict_candidate(candidate):
    return {"AssessmentSituationID": "situation-local-06", **candidate}


@pytest.mark.parametrize("version,expected", [
    ("1.0", "cb69ba087c7841b60333a5f0369ce7e3c6eff74ccc5c806e88778509b370b754"),
    ("1.1", "25b24e28c15a6159a2843e7771fe01545fc6971d891d6b6b869c807cdb755fc3"),
    ("1.2", "a67e21bd1d4eab49c743f7ff94b272b666bcc795904215bafffb9112c21441f1"),
])
def test_archived_preparation_policy_checksum_and_wrapper(version, expected, strict_candidate):
    ref = policy.binding_ref({"code": "specialist_pilot", "version": "2.2"},
                             {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"},
                             version=version)
    assert ref["checksum"] == expected
    snapshot = {"refs": {policy.DEPENDENCY: ref}}
    nested = {"candidate_as": {"candidate_as": strict_candidate}, "supplements": []}
    assert not supplements.strict_contract(snapshot)
    assert supplements.split_response(nested, snapshot) == ({"candidate_as": nested["candidate_as"]}, [])


def test_current_request_uses_one_root_for_generation_and_repair(strict_snapshot, strict_candidate):
    assert supplements.strict_contract(strict_snapshot)
    for fields in ({}, {"rejected_candidate_as": strict_candidate, "previous_supplements": []}):
        payload = supplements.add_request_basis({"requirements": {"required_top_level_fields_exact": list(strict_candidate),
                                                                  "base_role": "specialist"}, **fields}, strict_snapshot)
        assert payload["requirements"] == {"required_top_level_fields_exact": ["candidate_as", "supplements"],
                                           "required_candidate_as_fields_exact": list(strict_candidate),
                                           "base_role": "specialist"}
        assert payload["situation_supplement_contract"]["response_protocol"] == "strict-envelope-v1"
        assert {field: payload[field] for field in fields} == fields
    packet = {"candidate_as": strict_candidate, "supplements": []}
    assert supplements.split_response(packet, strict_snapshot) == ({"candidate_as": strict_candidate}, [])
    assert supplements.bind_sources(strict_snapshot, strict_candidate, []) == []


@pytest.mark.parametrize("variant,path", [
    ("bare", "/candidate_as"), ("array_root", "/"), ("missing", "/supplements"), ("null", "/supplements"),
    ("dict_instead_of_rows", "/supplements"), ("double", "/candidate_as"), ("extra", "/"),
    ("extra_as", "/candidate_as"), ("missing_as_field", "/candidate_as"),
    ("null_as_field", "/candidate_as/AssessmentSituationID"), ("object_as_field", "/candidate_as/Материалы"),
])
def test_strict_envelope_rejects_malformed_response(strict_snapshot, strict_candidate, variant, path):
    valid = {"candidate_as": strict_candidate, "supplements": []}
    variants = {
        "bare": strict_candidate, "array_root": [], "missing": {"candidate_as": strict_candidate},
        "null": {**valid, "supplements": None}, "dict_instead_of_rows": {**valid, "supplements": {}},
        "double": {**valid, "candidate_as": {"candidate_as": strict_candidate}},
        "extra": {**valid, "something": "unexpected"},
        "extra_as": {**valid, "candidate_as": {**strict_candidate, "CaseID": "CASE.SPEC.01"}},
        "missing_as_field": {**valid, "candidate_as": {"AssessmentSituationID": "local"}},
        "null_as_field": {**valid, "candidate_as": {**strict_candidate, "AssessmentSituationID": None}},
        "object_as_field": {**valid, "candidate_as": {**strict_candidate, "Материалы": {}}},
    }
    with pytest.raises(supplements.SupplementReceiptError) as fault:
        supplements.split_response(variants[variant], strict_snapshot)
    assert fault.value.path == path
    assert str(fault.value).startswith(supplements.ERROR + ":")


@pytest.mark.parametrize("source,path", [
    ({"type": "participant_answer", "path": "/user_context/decision_situations/0", "quote": "горизонт 12 месяцев"},
     "/source/kind"),
    ({"kind": "participant_answer", "path": "/user_context/decision_situations/00", "quote": "горизонт 12 месяцев"},
     "/source/path"),
    ({"kind": "participant_answer", "path": "/user_context/decision_situations/1", "quote": "горизонт 12 месяцев"},
     "/source/path"),
    ({"kind": "participant_answer", "path": "/user_context/position_or_status", "quote": "горизонт 12 месяцев"},
     "/source/path"),
    ({"kind": "participant_answer", "path": "/user_context/decision_situations/0", "quote": "горизонт 12 дней"},
     "/source/quote"),
    ({"kind": "industry_reference", "ref": "unapproved"}, "/source/ref"),
    ({"kind": "training_condition"}, "/source/kind"),
])
def test_strict_source_errors_keep_exact_address(strict_snapshot, strict_candidate, source, path):
    with pytest.raises(supplements.SupplementReceiptError) as fault:
        bind_sources(strict_snapshot, strict_candidate, [row(source)])
    assert fault.value.path == "/supplements/0" + path


def test_spec01_keeps_only_a_real_common_excerpt_in_both_persons(strict_snapshot, strict_candidate):
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = "Я проверяю только комплектность документов."
    strict_candidate["Материалы"][0]["Текст"] = "Вы проверяете только комплектность документов."
    item = row({"kind": "participant_answer", "path": "/user_context/regular_tasks",
                "quote": "Я проверяю только комплектность документов."})
    item["quote"] = "Вы проверяете только комплектность документов."
    with pytest.raises(supplements.SupplementReceiptError, match="SOURCE_QUOTE_NOT_VERBATIM"):
        bind_sources(strict_snapshot, strict_candidate, [item])
    item["quote"] = item["source"]["quote"] = "только комплектность документов."
    assert bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = "Я не проверяю только комплектность документов."
    with pytest.raises(supplements.SupplementReceiptError, match="SOURCE_QUOTE_NOT_VERBATIM"):
        bind_sources(strict_snapshot, strict_candidate, [item])


def test_spec09_checks_final_p00_after_position_binding(strict_snapshot):
    work_quote = "Проверяю расчёты по заявкам."
    position = "Специалист по коммерческим расчётам"
    profile = strict_snapshot["profile"]
    profile["user_context"].update(regular_tasks=work_quote, position_or_status=position)
    marker = "{{participant_position}}"
    draft = {"Материалы": [{"MaterialID": "P00", "Текст": f"{marker}\n\n{work_quote}"}]}
    candidate = bind_p00(draft, profile, {"p00": {"position_available": True}},
                         {"position_marker": marker, "position_prefix": "Должность — "})
    final = f"Должность — {position}\n\n{work_quote}"
    assert candidate["Материалы"][0]["Текст"] == final
    item = row({"kind": "participant_answer", "path": "/user_context/regular_tasks", "quote": work_quote})
    item.update(material_id="P00", quote=f"{marker}\n\n{work_quote}")
    with pytest.raises(supplements.SupplementReceiptError, match="/quote:MATERIAL_QUOTE_NOT_VERBATIM"):
        bind_sources(strict_snapshot, candidate, [item])
    item["quote"] = final
    assert bind_sources(strict_snapshot, candidate, [item]) == [item]
    item["source"]["type"] = item["source"].pop("kind")
    with pytest.raises(supplements.SupplementReceiptError, match="/source/kind:SOURCE_KIND_INVALID"):
        bind_sources(strict_snapshot, candidate, [item])


def test_confirmed_fact_requires_its_explicit_source(strict_snapshot, strict_candidate):
    organization = row({"kind": "organization_context", "path": "/organization_context/business_processes",
                        "quote": "горизонт 12 месяцев"})
    with pytest.raises(supplements.SupplementReceiptError, match="CONFIRMED_PARTICIPANT_SOURCE_REQUIRED"):
        bind_sources(strict_snapshot, strict_candidate, [organization])
    strict_snapshot["profile"]["user_context"]["decision_situations"] = ["Гарантия на оборудование 12 месяцев."]
    assert bind_sources(strict_snapshot, strict_candidate, [organization]) == [organization]
    assert organization["source"]["kind"] == "organization_context"


def test_training_condition_must_qualify_the_linked_fact(strict_snapshot, strict_candidate):
    strict_snapshot["profile"]["user_context"] = {}
    item = row({"kind": "training_condition"})
    strict_candidate["Материалы"][0]["Текст"] = "В учебном примере обсуждают нагрузки. Горизонт 12 месяцев."
    item["quote"] = "Горизонт 12 месяцев."
    with pytest.raises(supplements.SupplementReceiptError, match="TRAINING_CONDITION_NOT_LABELLED"):
        bind_sources(strict_snapshot, strict_candidate, [item])
    strict_candidate["Материалы"][0]["Текст"] = "В учебном примере используем горизонт 12 месяцев."
    item["quote"] = "горизонт 12 месяцев"
    assert bind_sources(strict_snapshot, strict_candidate, [item]) == [item]


@pytest.mark.parametrize(("text", "quote", "reason"), [
    ("В учебном примере поставщик не переносит дату выдачи.", "поставщик не переносит дату выдачи.", None),
    ("Для учебного расчёта задают четыре окна, однако график доставки действует постоянно.",
     "график доставки действует постоянно.", "TRAINING_CONDITION_NOT_LABELLED"),
    ("Учебное условие: утвердите заявку перед передачей.",
     "утвердите заявку перед передачей.", "SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY"),
    ("Учебное условие: вы передаёте заявку, а руководитель утверждает закупку.",
     "вы передаёте заявку, а руководитель утверждает закупку.", None),
])
def test_training_marker_binds_its_claim_without_granting_decision_rights(strict_snapshot, strict_candidate,
                                                                         text, quote, reason):
    strict_candidate["Материалы"][0]["Текст"] = text
    item = {**row({"kind": "training_condition"}), "quote": quote}
    if reason is None:
        assert bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
    else:
        with pytest.raises(supplements.SupplementReceiptError, match=reason):
            bind_sources(strict_snapshot, strict_candidate, [item])


def test_strict_source_does_not_transfer_duration_between_two_named_subjects(strict_snapshot, strict_candidate):
    profile = strict_snapshot["profile"]
    profile["organization_context"]["business_processes"] = "Для ремонта оборудования установлен контрольный срок 12 месяцев."
    material = "Для аренды офиса установлен контрольный срок 12 месяцев."
    strict_candidate["Материалы"][0]["Текст"] = material
    item = {**row({"kind": "organization_context", "path": "/organization_context/business_processes",
                   "quote": "контрольный срок 12 месяцев"}), "quote": material}
    with pytest.raises(supplements.SupplementReceiptError, match="SOURCE_QUOTE_NOT_VERBATIM"):
        bind_sources(strict_snapshot, strict_candidate, [item])


def test_strict_receipt_rejects_ambiguous_material_and_duplicate_key(strict_snapshot, strict_candidate):
    participant = row({"kind": "participant_answer", "path": "/user_context/decision_situations/0",
                       "quote": "горизонт 12 месяцев"})
    assert bind_sources(strict_snapshot, strict_candidate, [participant]) == [participant]
    with pytest.raises(supplements.SupplementReceiptError, match="/1/key:SUPPLEMENT_KEY_INVALID_OR_DUPLICATED"):
        bind_sources(strict_snapshot, strict_candidate, [participant, participant])
    strict_candidate["Материалы"].append({"MaterialID": "M01"})
    with pytest.raises(supplements.SupplementReceiptError, match="MATERIAL_MISSING_OR_AMBIGUOUS"):
        bind_sources(strict_snapshot, strict_candidate, [participant])


def test_technical_correction_keeps_valid_rows_and_source_kind(strict_snapshot, strict_candidate):
    valid = row({"kind": "participant_answer", "path": "/user_context/decision_situations/0",
                 "quote": "горизонт 12 месяцев"})
    broken = deepcopy(valid)
    broken.update(key="other_fact", label="Ещё одно поле")
    broken["source"]["type"] = broken["source"].pop("kind")
    original = {"candidate_as": strict_candidate, "supplements": [valid, broken]}
    with pytest.raises(supplements.SupplementReceiptError, match="/source/kind:SOURCE_KIND_INVALID"):
        supplements.validate_technical_correction(strict_snapshot, original, original, assembled_candidate=strict_candidate)
    corrected = {"candidate_as": strict_candidate, "supplements": [valid, {**valid, "key": broken["key"],
                                                                         "label": broken["label"]}]}
    supplements.validate_technical_correction(strict_snapshot, original, corrected, assembled_candidate=strict_candidate)
    assert supplements.recoverable_candidate_as(strict_snapshot, {"candidate_as": {"candidate_as": strict_candidate}}) == strict_candidate
    changed = deepcopy(corrected)
    changed["candidate_as"]["Материалы"][0]["Текст"] += " Ещё одна задача."
    with pytest.raises(supplements.SupplementReceiptError, match="TECHNICAL_CORRECTION_CHANGED_AS"):
        supplements.validate_technical_correction(strict_snapshot, original, changed, assembled_candidate=strict_candidate)
    changed = deepcopy(corrected)
    changed["supplements"][0]["label"] = "Новый заголовок"
    with pytest.raises(supplements.SupplementReceiptError, match="TECHNICAL_CORRECTION_CHANGED_VALID_ROW"):
        supplements.validate_technical_correction(strict_snapshot, original, changed, assembled_candidate=strict_candidate)
    changed = deepcopy(corrected)
    changed["supplements"][1]["source"] = {"kind": "training_condition"}
    with pytest.raises(supplements.SupplementReceiptError, match="TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND"):
        supplements.validate_technical_correction(strict_snapshot, original, changed, assembled_candidate=strict_candidate)
    with pytest.raises(supplements.SupplementReceiptError, match="TECHNICAL_CORRECTION_CHANGED_ROW_COUNT"):
        supplements.validate_technical_correction(strict_snapshot, original, {**corrected, "supplements": []},
                                                  assembled_candidate=strict_candidate)


def test_technical_correction_can_fix_two_independent_defects_in_one_source(strict_snapshot, strict_candidate):
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = "Я проверяю только комплектность документов."
    material = "Вы проверяете только комплектность документов."
    strict_candidate["Материалы"][0]["Текст"] = material
    previous = row({"type": "participant_answer", "path": "/user_context/regular_tasks",
                    "quote": "Я проверяю только комплектность документов."})
    previous["quote"] = material
    corrected = {**previous, "source": {"kind": "participant_answer", "path": "/user_context/regular_tasks",
                                       "quote": "только комплектность документов."}}
    envelope = {"candidate_as": strict_candidate}
    supplements.validate_technical_correction(strict_snapshot, {**envelope, "supplements": [previous]},
                                              {**envelope, "supplements": [corrected]},
                                              assembled_candidate=strict_candidate)
    assert bind_sources(strict_snapshot, strict_candidate, [corrected]) == [corrected]


def test_repair_removal_requires_fact_to_be_removed_from_materials(strict_snapshot, strict_candidate):
    previous = row({"kind": "participant_answer", "path": "/user_context/decision_situations/0",
                    "quote": "горизонт 12 месяцев"})
    original_candidate = deepcopy(strict_candidate)
    strict_candidate["Материалы"].append({"MaterialID": "M02", "Текст": "Всё ещё используем горизонт 12 месяцев."})
    strict_candidate["Материалы"][0]["Текст"] = "Вводные уточнены."
    with pytest.raises(supplements.SupplementReceiptError, match="REPAIR_REMOVED_PRESENT_FACT"):
        supplements.validate_repair_supplements(strict_snapshot, strict_candidate, [previous], [],
                                                previous_candidate=original_candidate)
    strict_candidate["Материалы"][1]["Текст"] = "Вводные уточнены."
    supplements.validate_repair_supplements(strict_snapshot, strict_candidate, [previous], [],
                                            previous_candidate=original_candidate)
