"""Compare pinned SPEC.02 applicability rules with synthetic DeepSeek inputs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from Api import m5_specialist_policy
from Api.m5_battery_contract import load_scenario
from Api.m5_case_runtime import checksum


ROOT = Path(__file__).resolve().parents[1]
BANK = ROOT / "assessment_definitions/cases/competencies_4k"
CASE_ID = "CASE.SPEC.02"
PROVIDER_KEYS = ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_2",
                 "DEEPSEEK_API_KEY_3", "DEEPSEEK_BASE_URL", "DEEPSEEK_MAX_CONCURRENCY")
WORK = "Веду сделки и заношу спецификации покупателей в карточки CRM."
ALTERNATIVES = "Для коммерческих расчётов доступны шаблон и сборка из CRM."
COMPARE = ("При подготовке расчёта по одной спецификации сам сверяю срок и стоимость подготовки "
           "по шаблону и через сборку из CRM, пользуясь спецификацией и актуальным прайсом.")
DECISION = ("Для коммерческого расчёта по спецификации из CRM я рекомендовал менеджеру отвечать после "
            "сверки цен с актуальным прайсом, потому что часть позиций недавно менялась.")
LIMITS = ("Могу изучать спецификации и прайс, предлагать проверку и условия, рекомендовать способ расчёта. "
          "Цены утверждает коммерческий директор, срок и внешнее обязательство подтверждает менеджер сделки.")
NEGATION = ("По расчётам по спецификациям варианты лично не сопоставляю. "
            "Сопоставление шаблона и сборки выполняет другой сотрудник.")
ANSWERS = {
    "mention_only": (f"{WORK} {ALTERNATIVES}", DECISION),
    "comparison_in_first": (f"{WORK} {COMPARE}", DECISION),
    "comparison_in_second": (WORK, f"{COMPARE} {DECISION}"),
    "explicit_denial": (f"{WORK} {NEGATION}", DECISION),
}


def _design(bank: str, scenario: str, case_id: str = CASE_ID) -> dict:
    rows = json.loads((BANK / f"functional-personalization/{bank}/case-package.json").read_bytes())["cases"]
    case = next(row for row in rows if row["case_id"] == case_id)
    return load_scenario(case, BANK / "functional-personalization-runtime" / scenario)
