"""Compare pinned SPEC.02 applicability rules with synthetic DeepSeek inputs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from Api import m5_specialist_policy
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_profile import review, verified_receipt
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


def _run(profile: dict, designs: list[dict], policy: dict | None, provider: dict, gateway, run_id: str) -> dict:
    started = perf_counter()
    before = len(gateway.calls)
    result = {"input_checksum": checksum(profile), "scenario": designs[0]["ref"], "run_id": run_id}
    try:
        fits = review(profile, designs, gateway, operation_id=run_id, policy=policy, provider_ref=provider)
        fit = fits[CASE_ID]
        for design in designs:
            verified_receipt(profile, design, fits[design["profile_fit"]["case_id"]], policy=policy)
        task = fit.get("work_task_review")
        result.update(
            criteria={key: row["status"] for key, row in fit["evidence"].items()},
            source_paths={
                key: {component: sorted({proof["path"] for proof in group}) for component, group in parts.items()}
                for key, parts in fit.get("candidate_evidence", {}).items()
            },
            stage=fit.get("stage", "18/profile_fit"),
            work_task=task["status"] if task is not None else None,
            server_decision=fit["status"], decisive_criterion=fit.get("criterion"),
            case_statuses={key: row["status"] for key, row in fits.items()},
        )
    except Exception as exc:
        # Provider exception text can carry transport details. The receipt only needs the outcome and phase.
        code = str(exc).split(":", 1)[0]
        error = code if code.startswith(("M5_BATTERY_", "DEEPSEEK_")) and code.isupper() else type(exc).__name__
        result.update(server_decision="technical_failure", error=error,
                      stage=getattr(exc, "m5_preparation_stage", "18/profile_fit"))
    calls = gateway.calls[before:]
    return {**result, "call_count": len(calls), "calls": calls, "elapsed_seconds": round(perf_counter() - started, 3)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--with-spec09", action="store_true", help="Review both cases in the same provider dispatch")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    os.environ["DB_POOL_MIN_SIZE"] = "0"
    if args.env_file:
        from dotenv import dotenv_values

        values = dotenv_values(args.env_file)
        os.environ.update({key: values[key] for key in PROVIDER_KEYS if values.get(key)})

    from Api.llm.deepseek_gateway import DeepSeekGateway
    from Api.llm.provider_contract import load_provider_contract

    class TimedGateway(DeepSeekGateway):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.calls = []

        def chat(self, messages, *, routing_key, **kwargs):
            started = perf_counter()
            try:
                return super().chat(messages, routing_key=routing_key, **kwargs)
            finally:
                self.calls.append({"operation": routing_key.split(":", 1)[0],
                                   "elapsed_seconds": round(perf_counter() - started, 3)})

    provider = load_provider_contract()
    policy = m5_specialist_policy.load(m5_specialist_policy.binding_ref(
        {"code": "specialist_pilot", "version": "2.2"},
        {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"},
    ))
    gateway = TimedGateway(base_url=provider["endpoint"].removesuffix("/chat/completions"), model=provider["model"])
    receipt = {"provider": {key: provider[key] for key in ("provider", "model", "version", "checksum")},
               "policy": policy["ref"], "synthetic": True, "runs": [],
               "status": "RUNNING" if gateway.enabled else "PROVIDER_UNAVAILABLE"}

    def save():
        args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    save()
    if not gateway.enabled:
        return 2
    case_ids = (CASE_ID, "CASE.SPEC.09") if args.with_spec09 else (CASE_ID,)
    variants = {"before": ([_design("0.9", "1.10.4", case_id) for case_id in case_ids], None),
                "after": ([_design("0.10", "1.11.1", case_id) for case_id in case_ids], policy)}
    for label, (work, decision) in ANSWERS.items():
        for variant, (design, rules) in variants.items():
            for attempt in range(1, args.repeat + 1):
                profile = {"user_context": {"regular_tasks": work, "decision_situations": decision,
                                            "constraints_and_interactions": LIMITS}}
                run = _run(profile, design, rules, provider, gateway, f"{label}:{variant}:{attempt}")
                receipt["runs"].append({"input": label, "variant": variant, "attempt": attempt, **run})
                save()
    receipt["status"] = "COMPLETED"
    save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
