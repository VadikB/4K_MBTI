"""Независимый расчёт расписания; не планировщик кейса."""
from datetime import datetime,timedelta

def model_check_case03(scheme: dict, *, rules: dict, initiated_by: str, scheme_authored_by: str) -> dict:
    rules_version = str(rules["version"])
    routes = scheme.get("routes") if isinstance(scheme, dict) else None
    if not isinstance(routes, dict) or any(key not in routes for key in "ABCDEF"):
        return {"status": "INDETERMINATE", "reason": "ROUTE_OR_CONDITION_NOT_SPECIFIED",
                "initiated_by": initiated_by, "scheme_authored_by": scheme_authored_by, "rules_version": rules_version}
    inputs = {key: (value.get("start"), value.get("duration_minutes"), value.get("deadline"))
              for key, value in rules["inputs"].items()}
    durations = rules["route_duration_minutes"]
    results = {}
    for key in "ABCDEF":
        route = routes[key]
        if route not in {"catalog", "unique", "defer", "reject_for_input"}:
            return {"status": "INDETERMINATE", "reason": f"UNKNOWN_ROUTE:{key}",
                    "initiated_by": initiated_by, "scheme_authored_by": scheme_authored_by, "rules_version": rules_version}
        start, duration, deadline = inputs[key]
        if start is None or route in {"defer", "reject_for_input"}:
            results[key] = {"route": route, "computable": route in {"defer", "reject_for_input"}, "finish": None}
            continue
        expected_duration = int(durations[route])
        if duration != expected_duration:
            duration = expected_duration
        finish = datetime.fromisoformat(start) + timedelta(minutes=duration)
        day_end = int(rules["workday"]["end_hour"])
        if finish.hour > day_end or (finish.hour == day_end and finish.minute):
            overflow = finish - finish.replace(hour=day_end, minute=0)
            finish = (finish + timedelta(days=1)).replace(hour=int(rules["workday"]["start_hour"]), minute=0) + overflow
        results[key] = {"route": route, "computable": True, "finish": finish.isoformat(timespec="minutes"),
                        "meets_deadline": finish <= datetime.fromisoformat(deadline)}
    return {"status": "COMPLETED", "results": results, "initiated_by": initiated_by,
            "scheme_authored_by": scheme_authored_by, "rules_version": rules_version}
