"""Контрольный ответ М8 использует только основания из реального запроса."""

import json

from Api.m8_results import PROGRAM_PARTIAL_CONTRACT
from tests.one_reply_m6 import OneReplyReportGateway


def _reply(*, contract, basis, reasons, limits):
    evidence = {"bases": [basis], "partial_result": {"contract_version": contract,
                "limitation_reasons": reasons}, "limitation_catalog": limits}
    return json.loads(OneReplyReportGateway().chat([{}, {"content": json.dumps(evidence)}]))


def test_program_scope_explanation_uses_passed_basis_and_quote_refs():
    basis = {"skill_id": "K1.1", "ref": "source-m6", "rationale": "Контрольное основание М6.",
             "fragments": [{"ref": "source-fragment", "quote": "Сверю исходную запись."}]}
    result = _reply(contract=PROGRAM_PARTIAL_CONTRACT, basis=basis, reasons=[], limits={})

    explanation, quote = result["claims"]
    assert result["summary_claim_indexes"] == [0]
    assert explanation["text"] == basis["rationale"]
    assert explanation["basis_refs"] == quote["basis_refs"] == ["source-m6"]
    assert quote["source_ref"] == "source-fragment"


def test_program_scope_without_fragments_does_not_invent_observations():
    basis = {"skill_id": "K1.1", "ref": "source-m6", "rationale": "Данных недостаточно.",
             "outcome": "insufficient_data", "fragments": []}
    limitations = {"L1": "Недостаточно данных для вывода."}
    reasons = [{"code": "observation_missing", "message": limitations["L1"]}]
    result = _reply(contract=PROGRAM_PARTIAL_CONTRACT, basis=basis, reasons=reasons, limits=limitations)

    (claim,) = result["claims"]
    assert result["summary_claim_indexes"] == [0]
    assert claim["kind"] == "limitation" and claim["source_ref"] == "L1" and claim["basis_refs"] == []
    assert _reply(contract=PROGRAM_PARTIAL_CONTRACT, basis=basis, reasons=[], limits={}) == {
        "summary_claim_indexes": [], "claims": [],
    }


def test_legacy_scope_still_uses_written_coverage_limitation():
    basis = {"skill_id": "K1.1", "ref": "source-m6", "fragments": []}
    limitations = {"L1": "Прежнее пояснение охвата."}
    reasons = [{"code": "written_coverage", "message": limitations["L1"]}]
    result = _reply(contract="m8-partial-result/1.1.0", basis=basis, reasons=reasons, limits=limitations)

    (claim,) = result["claims"]
    assert result["summary_claim_indexes"] == [0]
    assert claim["kind"] == "limitation" and claim["source_ref"] == "L1"
