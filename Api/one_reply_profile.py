"""Read the frozen OneReply mandate independently of the participant's answer."""

MANDATE_FIELD = "one_reply_mandate"
MANDATE_SCHEMA_VERSION = 1
DECISION_FIELD = "decision_situations"


def read_mandate(user_context: dict) -> tuple[dict | None, str | None]:
    if MANDATE_FIELD in user_context:
        mandate = user_context[MANDATE_FIELD]
        if isinstance(mandate, dict) and mandate.get("schema_version") == MANDATE_SCHEMA_VERSION:
            return mandate, MANDATE_FIELD
    else:
        legacy = user_context.get(DECISION_FIELD)
        if isinstance(legacy, dict) and "confirmed_cases" in legacy:
            return legacy, DECISION_FIELD
    return None, None


def decision_answer(user_context: dict) -> str | list | None:
    value = user_context.get(DECISION_FIELD)
    if isinstance(value, (str, list)):
        return value
    _, source = read_mandate(user_context)
    if source != DECISION_FIELD:
        return None
    answer_set = user_context.get("acquaintance_answers")
    if not isinstance(answer_set, dict):
        return None
    return next((item["raw_answer"] for item in answer_set.get("items", [])
                 if isinstance(item, dict) and item.get("key") == DECISION_FIELD
                 and isinstance(item.get("raw_answer"), str)), None)
