"""Run from the root of base 9aa7addf to reproduce the reconstructed №47."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from Api import m5_battery_profile as battery, m5_specialist_policy


def main():
    short = "При повторяющихся увольнениях техников в подразделении"
    long = short + " я сам сопоставляю данные по графикам смен."
    limits = "Даём рекомендации. Бюджет утверждает руководитель."

    def evidence(field, quote):
        return {"field": field, "path": f"user_context/{field}", "quote": quote}

    profile = {"user_context": {"regular_tasks": long, "constraints_and_interactions": limits}}
    fit = {"candidate_evidence": {"work": {"object": [evidence("regular_tasks", short)]},
                                  "authority": {"decision_owner": [evidence("constraints_and_interactions", limits)]}}}
    task = dict.fromkeys(battery.WORK_TASK_FIELDS, "Синтетическое значение")
    task["evidence"] = {"object": {"path": "user_context/regular_tasks", "quote": long},
                        "authority": {"path": "user_context/constraints_and_interactions", "quote": limits}}
    policy = m5_specialist_policy._read(Path.cwd(), "1.1")
    try:
        battery._bind_work_task(fit, {}, profile, {"status": "selected", "task": task}, specialist_policy=policy)
    except ValueError as exc:
        if str(exc) != "M5_BATTERY_WORK_TASK_EVIDENCE_INVALID":
            raise
        print(json.dumps({"status": "REPRODUCED", "scope": "synthetic reconstruction, not original provider response",
                          "error": str(exc), "field": "object", "verified_fragment": short, "model_quote": long},
                         ensure_ascii=False))
    else:
        raise RuntimeError("The archived matcher did not reject the expanded quote")


if __name__ == "__main__":
    main()
