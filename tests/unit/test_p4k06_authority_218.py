"""The hiring decision stays with its confirmed owner after a supplement."""

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.m5_specialist_supplements import SupplementReceiptError
from tests import p4k06_fixture as fixture


@pytest.mark.parametrize("condition,allowed", [
    pytest.param("Кандидата на работу нанимает руководитель.", True, id="manager-acts"),
    pytest.param("Кандидата на работу нанимаете вы.", False, id="participant-acts"),
    pytest.param("Руководитель вправе нанять кандидата.", True, id="manager-has-authority"),
    pytest.param("Вы вправе нанять кандидата.", False, id="participant-granted-authority"),
    pytest.param("Вам поручено нанять кандидата.", False, id="participant-delegated-authority"),
    pytest.param("Вы рекомендуете руководителю нанять кандидата.", True, id="professional-recommendation"),
    pytest.param("Руководитель нанимает кандидата и вы оцениваете рабочий образец.", True, id="manager-and-professional-roles"),
    pytest.param("Кандидата по рабочему образцу оцениваете вы.", True, id="professional-assessment"),
])
def test_training_condition_respects_the_confirmed_decision_owner(condition, allowed):
    quote = "Учебное условие: " + condition

    def reply(candidate):
        introduction = next(item for item in candidate["Материалы"] if item["MaterialID"] == "P00")
        introduction["Текст"] += "\n\n" + quote
        row = {**fixture.supplement(9, material_quote=quote), "source": {"kind": "training_condition"}}
        return fixture.package_reply(candidate, row)

    gateway = fixture.MatrixGateway(9, reply, reply)
    snapshot = fixture.snapshot(9, gateway, version="1.3")
    if not allowed:
        with pytest.raises(SupplementReceiptError) as error:
            fixture.generation.prepare(snapshot, gateway)
        assert (error.value.reason, error.value.path) == ("SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY", "/supplements/0/source/kind")
        assert len(gateway.generation_calls) == 2 and not gateway.calls
        return

    prepared = fixture.generation.prepare(snapshot, gateway)
    assert prepared["admitted_for_participant"] and prepared["tester"]["review_statuses"] == {"tester": "PASS", "challenger": "PASS"}
    trace = fixture.generation.build_persistence_trace(snapshot, prepared)
    functional_gate(trace, operation_id=snapshot["operation_id"], evidence_scope=snapshot["refs"].get("profile_evidence_scope"))
