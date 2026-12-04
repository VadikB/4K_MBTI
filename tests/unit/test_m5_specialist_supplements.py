import pytest

from Api import m5_specialist_policy as policy
from Api.m5_functional_generation_service import _merged_supplements
from Api.m5_specialist_supplements import alarm_gaps, bind_sources


@pytest.fixture
def snapshot():
    ref = policy.binding_ref(
        {"code": "specialist_pilot", "version": "2.2"},
        {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"},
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
