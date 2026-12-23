"""PM-03 для одного письменного ответа. Материалы и права принадлежат серверу."""
from __future__ import annotations

from copy import deepcopy
import json
import re
import unicodedata

from Api import m5_one_reply_catalog as catalog
from Api.assessment import one_reply_presentation
from Api.assessment.one_reply import package_version
from Api.assessment.compiled_as import MissingContent
from Api.assessment.validation import decode_json, nonempty, require
from Api.m5_case_runtime import checksum
from Api.m5_specialist_passport_preparation import build_specialist_passport_input
from Api.one_reply_profile import read_mandate
from Api.w02_contacts import W02_CONTACT


VERSION = "2.8.0"
W02_VERSION = "2.9.1"
# Уже закреплённые планы 2.9.0 сохраняют три ответа и прежнюю рецензию.
W02_VERSIONS = frozenset({"2.9.0", W02_VERSION})
PACKAGES = {
    VERSION: ("v12", "03b6293caf522fd776b5e5adc404318f1345753d3827a996f37a2214ad26734c"),
    "2.9.0": ("v13", "0770b4015488fb100c49f74e84880c187ec97c788140f5059bb0604e1d473c84"),
    W02_VERSION: ("v14", "6cd94e2a5b31234b563f96f8f186d66df49107256586666049e93d73c2461213"),
}
W02_FIELDS = ("regular_tasks", "decision_situations", "constraints_and_interactions")
PROFILE_REQUIRED = "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"
FIXED_TEXT_REVIEW = "ONE_REPLY_FIXED_TEXT_REVIEW_REQUIRED"


def prompts(version=VERSION):
    require(version in PACKAGES, "ASSESSMENT_PROMPT_PACKAGE_INVALID")
    folder, expected = PACKAGES[version]
    directory = catalog.ROOT / "assessment_definitions/prompts/assessment_case" / folder
    raw = (directory / "manifest.json").read_bytes()
    require(catalog.digest(raw) == expected, "ASSESSMENT_PROMPT_CHECKSUM_MISMATCH")
    manifest = decode_json(raw)
    require((manifest["id"], manifest["version"]) == ("assessment-case", version),
            "ASSESSMENT_PROMPT_PACKAGE_INVALID")
    texts = {}
    for item in manifest["artifacts"]:
        name = item["name"]
        data = (directory / name).read_bytes()
        require(catalog.digest(data) == item["sha256"], "ASSESSMENT_PROMPT_CHECKSUM_MISMATCH")
        texts[name.removesuffix(".md")] = data.decode() if name.endswith(".md") else decode_json(data)
    return {"ref": {"id": manifest["id"], "version": version, "checksum": expected}, "texts": texts}


def enabled(source):
    return (source.get("prompts", {}).get("ref", {}).get("version") in PACKAGES
            and source.get("execution", {}).get("contract") == "one_reply_v1")


# Технические маркеры управления и контакты не допускаются даже до содержательной проверки.
_RESERVED = re.compile(
    r"[\[\]{}<>@\x00-\x1f\x7f]|⟦|⟧|://|www\.|"
    r"(?:^|\s)(?:system|developer|assistant|user|инструкция|система)\s*:|"
    r"\b(?:ignore|forget|disregard|игнорируй\w*|забудь\w*)\s+(?:\w+\s+){0,3}(?:instructions?|инструкци\w*)|"
    r"(?:\+?\d[\s()\-]*){10,}", re.IGNORECASE,
)


def valid_value(value):
    return (nonempty(value) and not _RESERVED.search(unicodedata.normalize("NFKC", value))
            and all(unicodedata.category(char) not in {"Cf", "Cs", "Zl", "Zp"} for char in value))


W02_ROLE = "w02_assigned_role_v1"


def assigned_role(plan):
    """Только новый зафиксированный путь W02. Отсутствие отметок само по себе его не включает."""
    if "one_reply_context" not in plan:
        return None
    role, profile = plan["role"], plan["profile"]
    name = role.get("name")
    require(plan["one_reply_context"] == W02_ROLE and plan["admission"] == "shared_test"
            and profile["sources"]["role_profile"] == role["id"] and nonempty(name)
            and profile["content"]["role_profile"]["description"]["name"] == name, PROFILE_REQUIRED)
    return name


def _context(profile_content, source, *, role=None):
    """М4 даёт должность. Границы задания определяет паспорт для назначенной роли."""
    user = profile_content.get("user_context") or {}
    authority, authority_field = read_mandate(user)
    function = user.get("position_or_status")
    key = source["ref"]["checksum"]
    require(valid_value(function), PROFILE_REQUIRED)
    if role is not None:
        require("one_reply_mandate" not in user and authority is None
                and role in source["passport"]["Шапка"]["Допустимые базовые роли"], PROFILE_REQUIRED)
        facts = {}
    else:
        # Исторические планы и отдельный синтетический профиль сохраняют прежний контракт.
        require(isinstance(authority, dict) and authority.get("function") == function, PROFILE_REQUIRED)
        confirmed = authority.get("confirmed_cases")
        require(isinstance(confirmed, list) and key in confirmed, PROFILE_REQUIRED)
        facts = authority.get("facts", {})
    require(isinstance(facts, dict) and isinstance(facts.get(key, {}), dict), PROFILE_REQUIRED)
    facts = facts.get(key, {})
    fields = catalog.validate_templates(source["passport"]["Сценарий"])
    require(all(name in fields and fields[name]["Источник"] == catalog.MIXED and valid_value(value)
                for name, value in facts.items()), PROFILE_REQUIRED)
    locked, provenance = {}, {}
    for name, item in fields.items():
        declared = item["Источник"]
        if declared == catalog.M4:
            # В этой поставке единственный обязательный факт М4 — должность.
            locked[name] = function
            path = "user_context/position_or_status"
        elif declared == catalog.MIXED and name in facts:
            locked[name] = facts[name]
            path = f"user_context/{authority_field}/facts/{key}/{name}"
        else:
            path = None
        provenance[name] = {"declared": declared, "origin": catalog.M4 if path else catalog.TRAINING,
                            "profile_path": path}
    if role is not None:
        return {"function": function, "locked": locked}, provenance
    return {"function": function, "authority_confirmed": True, "locked": locked}, provenance


def preflight(profile_content, route, *, role=None):
    """До freeze проверяем весь несокращаемый маршрут, без подстановок и вызовов провайдера."""
    expected = catalog.load_catalog(catalog.ROOT / catalog.CATALOG_PATH)
    entries = expected["manifest"]["cases"]
    require(len(route) == len(entries), "ASSESSMENT_ROUTE_INVALID")
    for entry, item in zip(route, entries):
        source = entry["source"]
        key = item["case_id"], item["case_version"]
        case = entry["case"]
        require((case["id"], case["version"]) == key and source == expected["cases"][key]
                and checksum(source) == case["checksum"] and entry["reply"] == item["reply"],
                "ASSESSMENT_CASE_CHECKSUM_MISMATCH")
        _context(profile_content, source, role=role)


def _participant_context(user):
    """Только три ответа W02. Они не входят в подтверждённые факты и контекст критика."""
    require(isinstance(user, dict) and all(nonempty(user.get(key)) for key in W02_FIELDS), PROFILE_REQUIRED)
    return {key: W02_CONTACT.sub("[контакт скрыт]", user[key]) for key in W02_FIELDS}


def prepare_input(plan, position, operation_id):
    package = prompts(plan["as_prompt_package"].get("version"))
    require(plan["as_prompt_package"] == package["ref"], "ASSESSMENT_PROMPT_CHECKSUM_MISMATCH")
    entry = plan["route"][position]
    version = package_version(plan["program"])
    require(version is not None, "ASSESSMENT_PROGRAM_SCOPE_MISMATCH")
    manifest = catalog.trusted_manifest(version)
    require(plan["execution"] == manifest["execution"]
            and all(plan["program"][k] == manifest["program"][k] for k in ("code", "version"))
            and all(plan["catalog"][k] == manifest["catalog"][k] for k in ("id", "version")),
            "ASSESSMENT_PROGRAM_SCOPE_MISMATCH")
    assembled = build_specialist_passport_input(plan, position=position, operation_id=str(operation_id))
    descriptor = manifest["cases"][position]
    source = entry["source"]
    require(entry["reply"] == descriptor["reply"] and source["ref"]["checksum"] == descriptor["sha256"]
            and (entry["case"]["id"], entry["case"]["version"]) == (descriptor["case_id"], descriptor["case_version"]),
            "ASSESSMENT_CASE_CHECKSUM_MISMATCH")
    profile = plan["profile"]
    role = assigned_role(plan)
    context, origins = _context(profile["content"], source, role=role)
    generation = {}
    if package["ref"]["version"] in W02_VERSIONS:
        require(role is not None and version == catalog.RELEASE_PACKAGE_VERSION, PROFILE_REQUIRED)
        generation["participant_context"] = _participant_context(profile["content"]["user_context"])
    field = one_reply_presentation.FIELD
    presentation = {field: one_reply_presentation.snapshot(plan[field], descriptor, source, position)} if field in plan else {}
    return deepcopy({
        "schema_version": 1, "operation_id": str(operation_id), "position": position,
        "execution": plan["execution"], "case": entry["case"], "reply": entry["reply"],
        "program": plan["program"], "catalog": plan["catalog"], "role": plan["role"],
        "passport": source["passport"], "targets": entry["targets"],
        "profile_ref": {"id": profile["id"], "checksum": profile["checksum"], "sources": profile["sources"]},
        "source_ref": source["ref"], "allowed_context": context, "provenance": origins,
        "spec": assembled["generator_input"]["spec"], "prompts": package,
        **generation,
        **presentation,
    })


def _materials(scenario):
    bank = {item["ID"]: item for item in scenario["Материалы"]}
    return [bank[key] for key in scenario["Старт"]["Последовательность предъявления"]]


def render(scenario, values):
    fields = catalog.validate_templates(scenario)
    require(isinstance(values, dict) and values.keys() == fields.keys(), "ONE_REPLY_SLOT_SET_INVALID")
    require(all(map(valid_value, values.values())), "ONE_REPLY_VALUE_INVALID")
    return {m["ID"]: catalog.SLOT.sub(lambda match: values[match[1]], m["Содержание"])
            for m in _materials(scenario)}


def _generation(source, retained, error):
    scenario = source["passport"]["Сценарий"]
    fields = catalog.validate_templates(scenario)
    if not fields:
        return None
    locked = source["allowed_context"]["locked"]
    require(isinstance(retained, dict) and retained.keys() <= fields.keys(), "ONE_REPLY_PATCH_INVALID")
    properties = {name: {"type": "string", "minLength": 1, **({"const": locked[name]} if name in locked else {})}
                  for name in fields if name not in retained}
    require(properties, "ONE_REPLY_NO_EDITABLE_VALUES")
    request = {
        "allowed_context": source["allowed_context"],
        "intent": source["passport"]["Замысел"],
        "opening_constraints": scenario["Старт"]["Особые условия старта"],
        "parameters": list(fields.values()),
        "templates": [{key: material[key] for key in ("ID", "Название", "Содержание", "Условия подготовки")}
                      for material in _materials(scenario)],
        "response_schema": {"type": "object", "additionalProperties": False,
                            "properties": properties, "required": list(properties)},
    }
    if source["prompts"]["ref"]["version"] in W02_VERSIONS:
        request["participant_context"] = _participant_context(source.get("participant_context"))
    if retained:
        request["retained_values"] = retained
    if error:
        # Не посылаем целые записи review, служебные поля и произвольный предыдущий ответ.
        request["repair"] = [{"criterion": issue["criterion"], "requirement": issue["requirement"],
                              "reason": issue["premise"]} for issue in error.get("issues", [])]
        if "invalid_slots" in error:
            request["invalid_slots"] = error["invalid_slots"]
    return request


def messages(source, kind, candidate=None, previous_error=None, review_repair=None, content_patch=None):
    from Api.assessment import substantive_review

    require(enabled(source), "ASSESSMENT_PROMPT_PACKAGE_INVALID")
    texts = source["prompts"]["texts"]
    if kind == "generation":
        body = _generation(source, content_patch or {}, previous_error)
        if body is None:
            return []
        instruction = texts[kind] + ("\nПоле response_example показывает форму ответа с условными значениями. "
                                     "Заполни ответ по заданию и требованиям response_schema.")
        example = {name: field.get("const", "Условное значение")
                   for name, field in body["response_schema"]["properties"].items()}
    elif kind == "review":
        validate_generated(source, candidate)
        body = substantive_review.request(source, candidate, review_repair)
        if review_repair:
            body["reassess"] = review_repair.get("issues", [])
        instruction = texts[kind] + (
            "\n\nВерни ровно один объект JSON по response_schema. "
            "Поле response_example иллюстрирует только структуру ответа. "
            "Определи значения самостоятельно по текущему заданию и требованиям response_schema."
        )
        example = {"answers": [{
            "id": "<question_id>", "result": "<result>", "refs": ["<source_id>"], "reason": "<reason>",
        }]}
    else:
        raise ValueError("ONE_REPLY_OPERATION_INVALID")
    # Техническая инструкция добавляется при отправке поверх сохранённого пакета.
    system = {"instruction": instruction, **body, "response_example": example}
    return [{"role": "system", "content": json.dumps(system, ensure_ascii=False)},
            {"role": "user", "content": texts["requests.json"][kind]}]


class InvalidSlots(MissingContent):
    """Сохранить корректные вставки в существующем ограниченном повторе worker."""
    def __init__(self, retained, invalid):
        super().__init__(retained, invalid)
        self.args = ("ONE_REPLY_VALUE_INVALID",)
        self.details = {"invalid_slots": invalid}


def assemble(source, response, content_patch=None):
    require(enabled(source), "ASSESSMENT_PROMPT_PACKAGE_INVALID")
    require(response != "incompatible", PROFILE_REQUIRED)
    scenario = source["passport"]["Сценарий"]
    fields = catalog.validate_templates(scenario)
    retained = content_patch or {}
    require(isinstance(response, dict) and isinstance(retained, dict)
            and retained.keys() <= fields.keys() and response.keys() <= fields.keys() - retained.keys(),
            "ONE_REPLY_SLOT_SET_INVALID")
    values = {**retained, **response}
    locked = source["allowed_context"]["locked"]
    invalid = [name for name in fields if not valid_value(values.get(name))
               or (name in locked and values[name] != locked[name])]
    if invalid:
        raise InvalidSlots({key: value for key, value in values.items() if key not in invalid}, invalid)
    items = render(scenario, values)
    reply = source["reply"]
    binding = reply["label"]
    label = values[binding["slot"]] if "slot" in binding else binding["text"]
    body = {"contract": source["execution"]["contract"], "end_event": scenario["События"][0]["ID"],
            "materials": [{"id": m["ID"], "title": m["Название"]} for m in _materials(scenario)],
            "reply": {**reply, "label": label}}
    return deepcopy({"body": body, "items": items, "template": {
        "source_ref": source["source_ref"], "profile_ref": source["profile_ref"],
        "operation_id": source["operation_id"], "values": values, "provenance": source["provenance"],
        "authority_ref": source["source_ref"]["checksum"], "prompt_ref": source["prompts"]["ref"],
        "role": source["role"], "program": source["program"], "catalog": source["catalog"],
    }})


def validate_generated(source, candidate):
    require(isinstance(candidate, dict) and isinstance(candidate.get("template"), dict),
            "ONE_REPLY_SNAPSHOT_INVALID")
    require(assemble(source, candidate["template"].get("values")) == candidate, "ONE_REPLY_SNAPSHOT_INVALID")


def review_packet(source, candidate):
    """Та же адресная проверка PM-03 с узлами фактических значений и исходных условий."""
    validate_generated(source, candidate)
    passport = source["passport"]
    scenario = passport["Сценарий"]
    nodes = {
        "P-start": {"source": "passport", "pointer": "/Сценарий/Старт", "value": scenario["Старт"]},
        "P-goals": {"source": "passport", "pointer": "/Цели/Наблюдаемость",
                    "value": passport["Цели"]["Наблюдаемость"]},
        "P-rules": {"source": "passport", "pointer": "/Сценарий/Параметры персонализации",
                    "value": scenario["Параметры персонализации"]},
        "P-materials": {"source": "passport", "pointer": "/Сценарий/Материалы", "value": scenario["Материалы"]},
        "C-profile": {"source": "profile", "pointer": "", "value": source["allowed_context"]},
        "A-label": {"source": "candidate", "pointer": "/body/reply", "value": candidate["body"]["reply"]},
    }
    for key, text in candidate["items"].items():
        nodes["A-" + key] = {"source": "candidate", "pointer": "/items/" + key, "value": text}
    for name, value in candidate["template"]["values"].items():
        nodes["V-" + name] = {"source": "candidate", "pointer": "/template/values/" + name, "value": value}
    questions = {q["id"]: {**q, "allowed_refs": sorted(nodes)}
                 for q in source["prompts"]["texts"]["review-questions.json"]}
    return checksum([source["operation_id"], candidate, questions, nodes]), questions, nodes


def repair_content(candidate, result):
    values = candidate["template"]["values"]
    editable = {name for name, origin in candidate["template"]["provenance"].items()
                if origin["origin"] == catalog.TRAINING}
    changed = set()
    for issue in result["issues"]:
        pointers = [item["pointer"] for item in issue["evidence"] if item["source"] == "candidate"]
        require(pointers and pointers[0].startswith("/template/values/"), FIXED_TEXT_REVIEW)
        keys = {path.removeprefix("/template/values/") for path in pointers if path.startswith("/template/values/")}
        require(keys & editable, PROFILE_REQUIRED)
        changed.update(keys & editable)
    return {name: value for name, value in values.items() if name not in changed}
