"""Проекции сохранённых сценарных данных для чтения прежних M6, без планирования ходов."""
FACILITATOR='FACILITATOR'

def scenario_contract(payload: dict) -> dict | None:
    return (payload.get("runtime_rules") or {}).get("battery_scenario")

def supports_compact_audience(payload: dict) -> bool:
    return payload.get("case_id") in {"CASE.SPEC.03", "CASE.SPEC.06"} and bool(scenario_contract(payload))

def is_character_response_label(design: dict | None, material_id: str | None, speaker_id: str | None) -> bool:
    return bool(design and isinstance(speaker_id, str) and material_id == f"CHARACTER.{speaker_id}"
                and (speaker_id == FACILITATOR or speaker_id in design["roles"]))

def delivery_content(material_id: str, material: dict) -> dict:
    return {"material_id": material_id, "title": material["Название"], "text": material["Текст"]}
def addressed_contract(payload: dict) -> dict | None:
    return (payload.get("runtime_rules") or {}).get("scenario_contract")
