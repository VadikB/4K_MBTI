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
    gaps = alarm_gaps(bind_sources(snapshot, candidate, [organization]), snapshot=snapshot, accepted=True)
    assert gaps[0]["applied"] is True
    assert gaps[0]["source"] == {"kind": "organization_context", "ref": "/organization_context/business_processes"}


@pytest.mark.parametrize("source", [
    {"kind": "participant_answer", "path": "/user_context/regular_tasks", "quote": "горизонт 12 месяцев"},
    {"kind": "organization_context", "path": "/organization_context/business_processes", "quote": "ровно 19 дней"},
    {"kind": "industry_reference", "ref": "неутверждённый"},
])
def test_supplement_rejects_source_substitution(snapshot, candidate, source):
    with pytest.raises(ValueError, match="M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"):
        bind_sources(snapshot, candidate, [row(source)])


def test_repair_keeps_one_gap_with_final_text_or_explicitly_unapplied(snapshot, candidate):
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
