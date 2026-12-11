"""Versioned standalone internal review. All captured content is escaped."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections import defaultdict
from html import escape

from Api import cycle_review_provenance as provenance
from Api.cycle_review_store import digest
from Api.assessment.legacy_review_paths import SERVER_BOUND_REVIEW_PACKAGES, _locate_candidate_path, candidate_path_value

VERSION = "3"
MISSING = "Исходный текст не сохранён."
ROLE = {
    "generator": "Генератор", "tester": "Tester", "challenger": "Challenger",
    "repair": "Генератор · исправление", "context_review": "Проверка соответствия контексту",
    "m5-semantic": "Правило диалога M5",
    "profile_work_task": "Разбор рабочей задачи", "profile_fit": "Сопоставление профиля и паспортов",
    "m5-specialist-profile-evidence": "Отбор сведений профиля",
    "m5-specialist-profile-verification": "Проверка сведений профиля",
    "m6": "Свидетельства", "m6-v2": "Свидетельства", "m6-assessment": "Оценивание индикаторов",
    "m6-assessment-v2": "Оценивание индикаторов", "m6-admission": "Допуск вклада в расчёт",
    "m8-description": "Описание результата M8", "m8-description-validation": "Проверка описания M8",
}
STATE = {
    "completed": "Завершён", "stopped": "Остановлен", "draft": "Подготовлен",
    "closed": "Завершена", "scenario_ended": "Сценарий завершён", "active": "Предъявлена",
    "paused": "Приостановлена", "terminated": "Прервана", "not_reached": "Очередь не дошла",
    "not_presented": "Участнику не предъявлена", "unconfirmed": "Предъявление не подтверждено",
}
EVENT = {
    "as_input": "Источники и вход подготовки AS", "as_prepared": "Сборка, проверки и решение по AS",
    "as_candidate": "Сгенерированная версия AS", "as_repair": "Результат попытки исправления",
    "context_review_selection": "Выбор версии после проверки контекста",
    "preparation_request": "Запрос подготовки и замороженные параметры",
    "dialogue_input": "Контекст хода диалога", "dialogue_attempt_outcome": "Итог попытки хода",
    "evaluation_input": "Вход оценивания",
    "evaluation_output": "Результат оценивания", "calculation_input": "Вход расчёта",
    "calculation_output": "Решения по вкладам", "results_input": "Вход подготовки M8",
    "report_output": "Результат подготовки M8", "acquaintance": "Ввод участника",
    "clarification": "Решение по уточнению", "profile_resolved": "Фиксация профиля",
}

_STYLE = """
:root{color-scheme:light;--text:#142239;--dim:#485a70;--line:#d5dfe9;--blue:#174e83;--light:#eff5fa}
*{box-sizing:border-box}body{margin:0;background:#f4f7fa;color:var(--text);font:16px/1.58 system-ui,sans-serif}
main{max-width:1120px;margin:auto;padding:2rem clamp(1rem,4vw,3rem) 4rem}
header{background:#17334e;color:white;border-radius:20px;padding:clamp(1.3rem,4.5vw,3rem)}
header p{margin:.45rem 0;color:#e3edf6;overflow-wrap:anywhere}h1{font-size:clamp(2rem,4vw,3.2rem);line-height:1.13;margin:.45rem 0 1rem}
h2{font-size:1.68rem;margin:0 0 .65rem}h3{margin:1rem 0 .4rem}h4{margin:.75rem 0 .25rem}
a{color:var(--blue);text-underline-offset:.2em}a:focus-visible,summary:focus-visible{outline:2px solid #006cb6;outline-offset:3px}
nav{display:flex;flex-wrap:wrap;gap:.45rem 1.2rem;margin:1.2rem 0 1.7rem;padding-left:.2rem}
section{padding:1.25rem clamp(.8rem,3vw,2rem);margin:1rem 0;border:1px solid var(--line);border-radius:16px;background:white}
details{margin:.55rem 0;padding:.48rem .7rem;border:1px solid var(--line);border-radius:9px;min-width:0}
summary{cursor:pointer;font-weight:650;overflow-wrap:anywhere}summary small{font-weight:500;color:var(--dim);margin-left:.5rem}
.case{background:var(--light);padding:.75rem}.case>div{background:white;border-radius:8px;padding:.65rem;margin-top:.7rem}
.reading{border-inline-start:3px solid #abc8df;margin:.75rem 0;padding:.2rem .85rem}
.meta,small{color:var(--dim);overflow-wrap:anywhere}header small{color:#e3edf6}
pre{margin:.4rem 0;color:var(--text);background:#f3f6f9;padding:.7rem;border-radius:6px;white-space:pre-wrap;
    overflow-wrap:anywhere;font:13px/1.55 ui-monospace,monospace}
p,li,td,dd{overflow-wrap:anywhere}dd{margin:0 0 .55rem}dt{font-weight:650}p{margin:.4rem 0 .7rem}
table{width:100%;border-collapse:collapse;font-size:.95rem}th,td{padding:.52rem .6rem;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.scroll{overflow-x:auto}.text{white-space:pre-wrap}.prose p{white-space:pre-wrap}.cols,.radars{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:.8rem}
.card{min-width:0;border:1px solid var(--line);border-radius:9px;padding:.8rem;margin:.5rem 0}
blockquote{margin:.4rem 0;padding:.25rem .7rem;border-left:3px solid #9ebdd6}
:target{scroll-margin:1rem;outline:2px solid #7da8c8;outline-offset:2px}
figure{margin:.5rem 0;padding:.6rem;border:1px solid var(--line);border-radius:9px;text-align:center}
svg{display:block;width:min(100%,320px);height:auto;margin:auto}figure ol,figure details{text-align:left}
.grid,.axis{stroke:#aabed0;fill:none}.point{fill:#174e83;stroke:white;stroke-width:1.5}.polygon{fill:#a8c9e380;stroke:#174e83;stroke-width:2}
.shared-point{fill:#a13b00}.hit{fill:transparent}.review-comparison h4{margin-top:0}
@media print{body{background:white}main{max-width:none;padding:0}header{color:var(--text);background:white;border:1px solid var(--line)}
header p{color:var(--text)}details{break-inside:avoid}}
"""
_SCRIPT = """function reveal(){let node=document.getElementById(location.hash.slice(1));if(!node)return;let parent=node;
while(parent){if(parent.tagName==='DETAILS')parent.open=true;parent=parent.parentElement;}node.scrollIntoView();}
addEventListener('hashchange',reveal);addEventListener('DOMContentLoaded',reveal);
document.addEventListener('click',event=>{const link=event.target.closest('a[href^="#"]');if(link&&link.hash===location.hash)reveal();});"""


def h(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def anchor(kind, value):
    return f"{kind}-{digest(str(value).encode())[:24]}"


def link(target, label):
    return f'<a href="#{h(target)}">{h(label)}</a>'


def pre(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return f"<pre>{h(text)}</pre>"


def detail(title, body, *, ident=None, opened=False, css=None, status=None):
    attrs = (f' id="{h(ident)}"' if ident else "") + (" open" if opened else "")
    attrs += f' class="{h(css)}"' if css else ""
    attrs += f' data-status="{h(status)}"' if status else ""
    return f"<details{attrs}><summary>{h(title)}</summary><div>{body}</div></details>"


def _text(value):
    return f'<div class="text">{h(value)}</div>'


def _prose(text):
    if not isinstance(text, str):
        return pre(text)
    blocks = []
    for block in re.split(r"\n[ \t]*\n", text):
        lines = block.splitlines()
        if len(lines) > 1 and "|" in lines[0] and re.fullmatch(r"[|\-: \t]+", lines[1]):
            columns = lambda line: [h(cell.strip()) for cell in line.strip("|").split("|")]
            headings = "</th><th>".join(columns(lines[0]))
            rows = "".join("<tr><td>" + "</td><td>".join(columns(line)) + "</td></tr>" for line in lines[2:])
            blocks.append(f'<div class="scroll"><table><thead><tr><th>{headings}</th></tr></thead><tbody>{rows}</tbody></table></div>')
        elif lines and all(re.match(r"^\s*[-*] ", line) for line in lines):
            blocks.append("<ul>" + "".join(f"<li>{h(line.strip()[2:])}</li>" for line in lines) + "</ul>")
        else:
            blocks.append(f"<p>{h(block)}</p>")
    return '<div class="prose">' + "".join(blocks) + "</div>"


def _model_calls(snapshot):
    associated = defaultdict(list)
    validations = defaultdict(list)
    prepared = []
    legacy_validations = []
    for event in snapshot["events"]:
        scope = event["scope"]
        if event["kind"] == "request_prepared":
            prepared.append(event)
        elif event["kind"] == "model_validation":
            if scope.get("attempt_id") is not None:
                validations[scope["attempt_id"]].append(event["body"])
            else:
                legacy_validations.append(event)
        elif scope.get("attempt_id") is not None:
            associated[scope["attempt_id"]].append(event)

    # Old snapshots used routing keys. Recover a link only when their saved scope identifies one call.
    keys = ("operation_id", "request_key", "operation_attempt", "attempt_token")
    for event in legacy_validations:
        scope = event["scope"]
        matching = [call for call in prepared if call["id"] < event["id"]
                    and all(call["scope"].get(key) == scope[key] for key in keys if key in scope)]
        if len(matching) == 1 and scope.get("request_key"):
            validations[matching[0]["id"]].append(event["body"])
    return [(e, associated[e["id"]], validations[e["id"]]) for e in prepared]


def _receipts(exchanges):
    finished = {e["scope"]["transport_attempt"]: e["body"] for e in exchanges if e["kind"] == "transport_finished"}
    transports = [(e, finished.get(e["scope"]["transport_attempt"]))
                  for e in exchanges if e["kind"] == "transport_started"]
    result = next((e for e in exchanges if e["kind"] == "provider_result"), None)
    return transports, result


def _verified_messages(exchanges):
    transports, result = _receipts(exchanges)
    for sent, end in reversed(transports):
        if end and end["outcome"] not in {"timeout", "network_error"}:
            return sent["scope"].get("messages")
    if result and result["body"]["status"] == "received":
        return result["scope"].get("messages")
    return None


def _messages(message_refs):
    if message_refs is None:
        return "<p>Отправка не подтверждена.</p>"
    return "<ol>" + "".join(
        f'<li>{h(ref.get("role"))} · {link(anchor("message", ref.get("content_sha256")), "Текст сообщения")}</li>'
        for ref in message_refs) + "</ol>"


def _dialogue_identity(scope, token=None):
    if scope.get("phase") != "dialogue" or not all(scope.get(key) for key in
                                                     ("assessment_situation_id", "turn_id", "operation_id")):
        return None
    token = token or scope.get("attempt_token")
    if token is not None:
        return (scope.get("assessment_situation_id"), scope["operation_id"], scope["turn_id"], token)
    return None


def _call_connections(calls):
    ids = {event["id"] for event, _, _ in calls}
    by_rule = defaultdict(list)
    for event, _, _ in calls:
        scope = event["scope"]
        identity = _dialogue_identity(scope)
        if identity and scope.get("rule_id"):
            by_rule[(identity, scope["role"], scope["rule_id"])].append(event["id"])
    connections = defaultdict(list)
    for event, _, _ in calls:
        scope = event["scope"]
        current = event["id"]
        previous = scope.get("retry_of_attempt_id")
        if previous is None and scope.get("previous_attempt_token"):
            identity = _dialogue_identity(scope, scope["previous_attempt_token"])
            candidates = by_rule[(identity, scope.get("role"), scope.get("rule_id"))]
            if len(candidates) == 1:
                previous = candidates[0]
        if previous in ids and previous < current:
            connections[current].append((previous, "Предыдущая попытка"))
            connections[previous].append((current, "Следующая попытка"))
    return connections


def _call_caption(event, exchanges):
    scope = event["scope"]
    role = ROLE.get(scope["role"], scope["role"])
    result = next((item["body"] for item in exchanges if item["kind"] == "provider_result"), {})
    model = (result.get("provider") or {}).get("model") or result.get("model") or event["body"].get("model")
    status = result.get("status", "Ответ не зафиксирован")
    if status == "received":
        status = "Ответ получен"
    model_attempt = scope.get("call_attempt") or 1
    attempt = f"попытка {model_attempt}"
    if _dialogue_identity(scope) and scope.get("operation_attempt") is not None:
        attempt = f'попытка хода {scope["operation_attempt"]} · вызов модели {model_attempt}'
    qualification = {"interim": "промежуточное", "final": "итоговое"}.get(scope.get("mode"))
    if scope.get("phase") == "assessment" and qualification:
        role = f"{role} ({qualification})"
    return f'{role} · {attempt} · {model or "модель не указана"} · {status}'


def _call_card(event, exchanges, validations, connections, preparation_links=()):
    scope = event["scope"]
    transports, result = _receipts(exchanges)
    transport_markup = []
    for sent, end in transports:
        outcome = end["outcome"] if end else "Исход не зарегистрирован"
        contents = _messages(sent["scope"].get("messages"))
        if not end or outcome in {"timeout", "network_error"}:
            contents = "<p>Доставка запроса не подтверждена.</p>" + contents
        if end and end.get("response_content") is not None:
            contents += pre(end["response_content"])
        transport_markup.append(detail(f'Попытка транспорта {sent["scope"]["transport_attempt"]} · {outcome}',
                                       contents + pre(sent["body"])))
    confirmed = _verified_messages(exchanges)
    sent_markup = _messages(confirmed)
    if confirmed is not None and confirmed != scope.get("messages"):
        sent_markup = "<p>Шлюз подтвердил отправку другого набора сообщений.</p>" + sent_markup
    built = detail("Запрос перед отправкой", _messages(scope.get("messages"))) + "".join(transport_markup)
    raw = result["body"].get("response_content") if result else None
    outcome = result["body"]["status"] if result else None
    if raw is not None:
        original = pre(raw)
    elif outcome == "received":
        original = f"<p>{MISSING}</p>"
    elif outcome is None:
        original = "<p>Исход вызова не установлен.</p>"
    else:
        original = "<p>Текст ответа не получен или недоступен. Исход записан ниже.</p>"
    relations = connections.get(event["id"], ())
    relation = ("<p>" + " · ".join(link(anchor("call", call_id), label) for call_id, label in relations) + "</p>"
                if relations else "")
    metadata = {key: value for key, value in scope.items() if key != "messages"}
    if result:
        metadata["provider_result"] = {key: value for key, value in result["body"].items() if key != "response_content"}
    notes = _processing_notes(event, validations, preparation_links, relations=relations)
    links = ("<p>" + " · ".join(link(target, label) for target, label in preparation_links) + "</p>"
             if preparation_links else "")
    version = scope.get("candidate_checksum") or scope.get("case_version") or "Нет ссылки в записи"
    content = (f'<p class="meta">Запись {event["id"]} · {h(event["recorded_at"])} · Версия входа {h(version)}'
               f' · {link("inputs", "Что поступило на вход")}</p>{relation}'
               + links + _call_provenance(event, exchanges)
               + detail("Что отправлено", links + sent_markup + built, ident=anchor("call-input", event["id"]))
               + detail("Что вернулось дословно", original)
               + detail("Как обработано", notes + detail("Реквизиты вызова", pre(metadata)), css="call-processing"))
    return detail(_call_caption(event, exchanges), content, ident=anchor("call", event["id"]))


def _event_log(events):
    return "".join(detail(EVENT[e["kind"]], pre(e["body"]), ident=anchor("event", e["id"]))
                   for e in events if e["kind"] in EVENT)


_PROFILE_LABELS = {
    "organization_context": "Организация в профиле",
    "role_profile": "Назначенная роль",
    "user_context": "Должность и рабочие сведения участника",
    "name": "Название",
    "organization_type": "Тип организации",
    "industry": "Отрасль",
    "activity_description": "Деятельность",
    "description": "Описание",
    "card": "Карточка роли",
    "regular_tasks": "Регулярные задачи",
    "decision_situations": "Ситуации принятия решений",
    "constraints_and_interactions": "Ограничения и взаимодействие",
    "position_or_status": "Должность или статус",
    "typical_tasks": "Типовые задачи",
    "case_reality_level": "Уровень реалистичности кейса",
    "organization_name_usage_rules": "Правила использования названия",
    "acquaintance_answers": "Подтверждённое знакомство",
}
_PROFILE_SOURCES = {
    "organization": _PROFILE_LABELS["organization_context"],
    "role": _PROFILE_LABELS["role_profile"],
    "participant": _PROFILE_LABELS["user_context"],
    "questionnaire": "Подтверждённая анкета организации",
    "acquaintance": "Подтверждённый ответ участника",
    "position_at_confirmation": "Должность в карточке участника при подтверждении",
}
_SOURCE_TRANSFORMS = {
    "projection": "Отобрано из профиля без изменения значения",
    "quoted_excerpt": "Цитата из указанного поля",
    "frozen_copy": "Скопировано в зафиксированный профиль",
    "confirmed_questionnaire_selection": "Выбрано из подтверждённой анкеты",
    "identity/1.0": "Значение подтверждено без изменения",
    "strip": "Удалены пробелы по краям",
    "strip_and_limit_1000": "Удалены пробелы по краям, сохранено до 1000 символов",
    "nonempty_text_list": "Сохранены непустые текстовые значения списком",
}


def _source_field(profile_id, path):
    return anchor("profile-field", (profile_id, path))


def _attempt_field(receipt, binding):
    return anchor("attempt-field", (receipt["id"], binding["message"], binding["address"]))


def _field_parts(path):
    return [part.replace("~1", "/").replace("~0", "~") for part in path.split("/")[1:]]


def _reading_value(value):
    if isinstance(value, dict) and value:
        return "<dl>" + "".join(f"<dt>{h(_PROFILE_LABELS.get(key, key))}</dt><dd>{_reading_value(item)}</dd>"
                                for key, item in value.items()) + "</dl>"
    if isinstance(value, list) and value:
        return "<ul>" + "".join(f"<li>{_reading_value(item)}</li>" for item in value) + "</ul>"
    return _text(value if value not in (None, "", [], {}) else "Пустое значение")


def _provenance_exchanges(event, exchanges):
    transports, result = _receipts(exchanges)
    records = []
    for sent, end in transports:
        if sent["scope"].get("messages") is None:
            continue
        outcome = (end or {}).get("outcome")
        confirmed = outcome in {"completed", "http_error", "invalid_json", "invalid_envelope",
                                "incomplete_body", "truncated", "empty_response"}
        records.append((sent, "confirmed" if confirmed else "unconfirmed",
                        f'транспортная попытка {sent["scope"]["transport_attempt"]}'))
    if result and result["body"].get("status") == "received":
        messages = result["scope"].get("messages")
        if messages is not None and not any(level == "confirmed" and sent["scope"].get("messages") == messages
                                            for sent, level, _ in records):
            records.append((result, "confirmed", "квитанция шлюза"))
    prepared = event["scope"].get("messages")
    if not any(level == "confirmed" and sent["scope"].get("messages") == prepared for sent, level, _ in records):
        records.insert(0, (event, "prepared", "сборка запроса"))
    return records


_PROOF_LABELS = {
    "confirmed": "Передача подтверждена",
    "prepared": "Запрос подготовлен",
    "unconfirmed": "Доставка не подтверждена",
}


def _call_provenance(event, exchanges):
    sections = []
    for receipt, proof, origin in _provenance_exchanges(event, exchanges):
        scope = receipt["scope"]
        lineage = scope.get("provenance") or {}
        title = f"{_PROOF_LABELS[proof]} · {origin}"
        messages = scope.get("messages") or []
        rows = []
        for binding in lineage.get("bindings", []):
            index = binding["message"]
            if index >= len(messages) or not messages[index].get("content_sha256"):
                continue
            field = binding["field"]
            source = link(_source_field(lineage["profile_id"], field), _PROFILE_LABELS.get(_field_parts(field)[-1], field))
            message = link(anchor("message", messages[index]["content_sha256"]), f"Сообщение {index + 1}")
            transform = binding["transform"]
            transformed = _reading_value(binding["value"]) if "value" in binding else ""
            rows.append(f'<li id="{_attempt_field(receipt, binding)}">'
                        f'{source} · {message} · <code>{h(binding["address"])}</code>'
                        f' · {h(_SOURCE_TRANSFORMS.get(transform, transform))}{transformed}</li>')
        body = "<ul>" + "".join(rows) + "</ul>" if rows else ""
        if lineage.get("coverage") == "profile_projection":
            body += "<p>Остальные поля отсутствуют в зафиксированной проекции профиля в этой записи.</p>"
        else:
            body += "<p>Для остальных полей данных о включении в запрос недостаточно.</p>" if rows else (
                "<p>Происхождение данных профиля установить по этой записи нельзя.</p>")
        sections.append(detail(title, body, ident=anchor("attempt-source", receipt["id"])))
    return detail("Связи с полями профиля", "".join(sections), opened=bool(sections))


def _documents_and_profile(snapshot, calls):
    context = snapshot["context"]
    registration = snapshot["registration"]
    profile = context["profile"] or {}
    docs = "".join(detail(doc["name"], _prose(doc["text"]) +
        (f'<p class="meta">Граница текста · {h(doc["boundary"])}</p>' if doc.get("boundary") else ""))
        for doc in registration["documents"])
    if not docs:
        docs = "<p>Исходные документы не приложены. Доступны записи ввода в продукте.</p>"
    questionnaire = context["questionnaire"] or registration.get("binding")
    questionnaire_body = (_reading_value(questionnaire.get("answers_json") or questionnaire)
                          if questionnaire else f"<p>{MISSING}</p>")
    blocks = detail("Анкета организации", questionnaire_body, ident="organization-questionnaire")
    if profile:
        blocks += detail("Зафиксированный профиль", _reading_value(profile["content_json"]) +
                         detail("Версии первичных источников", pre({key: {
                             field: value for field, value in (profile.get(key) or {}).items() if field != "definition"
                             and field != "professional"} for key in ("organization", "participant", "role")})))
    cycle = snapshot["cycle"] or {}
    manifest = cycle.get("execution_manifest_json") or {}
    return (detail("Документы заказчика", docs, opened=True) + blocks + _provenance(snapshot, calls) +
            detail("Программа, контракты и версии источников", pre(manifest) if manifest else f"<p>{MISSING}</p>"))


def _frozen_lineage(profile):
    for path, value in provenance.fields(profile["content_json"]):
        if len(path) < 2 or path[0] not in provenance.SECTIONS:
            continue
        source_kind = provenance.SECTIONS[path[0]]
        source = profile.get(source_kind) or {}
        yield {
            "field": provenance.pointer(*path),
            "value": value,
            "source": {"kind": source_kind, "path": provenance.pointer(*path[1:]),
                       **{key: source.get(key) for key in ("id", "version", "checksum")}},
            "transform": "frozen_copy",
        }


def _source_ref(source, transform):
    if not source:
        return "<p>Запись об исходной версии отсутствует.</p>"
    label = _PROFILE_SOURCES.get(source["kind"], source["kind"])
    if source["kind"] == "questionnaire":
        source_label = link("organization-questionnaire", label)
    elif source["kind"] == "acquaintance":
        source_label = link(anchor("confirmation", source["id"]), label)
    else:
        source_label = h(label)
    details = []
    for key, title in (("id", "Запись"), ("version", "Версия"), ("checksum", "SHA-256")):
        if source.get(key) is not None:
            details.append(f'{title} {h(source[key])}')
    details.append(f'<code>{h(source["path"])}</code>')
    body = f'<p>{source_label} · {" · ".join(details)}</p>'
    if source.get("question"):
        body += f'<p>{h(source["question"])}</p>'
    if transform:
        body += f'<p>{h(_SOURCE_TRANSFORMS.get(transform, transform))}</p>'
    return body


def _provenance(snapshot, calls):
    profile = snapshot["context"]["profile"] or {}
    saved = defaultdict(dict)
    for event in snapshot["events"]:
        if event["kind"] == "profile_provenance":
            data = event["body"]
            saved[data["profile_id"]].update({item["field"]: item for item in data["fields"]})
    if profile and profile["id"] not in saved:
        saved[profile["id"]].update({item["field"]: item for item in _frozen_lineage(profile)})

    hits = defaultdict(list)
    for event, exchanges, _ in calls:
        for receipt, proof, origin in _provenance_exchanges(event, exchanges):
            lineage = receipt["scope"].get("provenance") or {}
            for binding in lineage.get("bindings", []):
                key = (lineage["profile_id"], binding["field"])
                label = f"{_call_caption(event, exchanges)} · {_PROOF_LABELS[proof]} · {origin}"
                message = f'Сообщение {binding["message"] + 1} · {binding["address"]}'
                hits[key].append((_attempt_field(receipt, binding), label, message))
                saved[lineage["profile_id"]].setdefault(binding["field"], None)

    groups = []
    for profile_id, entries in saved.items():
        rows = []
        for path, entry in sorted(entries.items()):
            parent, _, index = path.rpartition("/")
            container = entries.get(parent) if index.isdecimal() else None
            if entry is None and container and isinstance(container["value"], list):
                if len(index) <= 9 and int(index) < len(container["value"]):
                    source = {**container["source"], "path": f'{container["source"]["path"]}/{index}'}
                    entry = {**container, "value": container["value"][int(index)], "source": source}
            entry = entry or {}
            parts = _field_parts(path)
            title = " / ".join(_PROFILE_LABELS.get(part, part) for part in parts)
            body = _reading_value(entry["value"]) if "value" in entry else "<p>Поле видно в сообщении.</p>"
            body += f'<p class="meta"><code>{h(path)}</code></p>'
            body += _source_ref(entry.get("source"), entry.get("transform"))
            upstream = entry.get("upstream")
            if upstream:
                body += detail("Исходное значение", _source_ref(upstream, upstream.get("transform")) +
                               _reading_value(upstream["value"]))
            links = hits.get((profile_id, path), [])
            if links:
                body += detail(f"Записи запроса · {len(links)}", "<ul>" + "".join(
                    f"<li>{link(target, label)}<br><code>{h(message)}</code></li>" for target, label, message in links
                ) + "</ul>")
            else:
                body += "<p>Связи с этим полем в сохранённых запросах отсутствуют.</p>"
            rows.append(detail(title, body, ident=_source_field(profile_id, path)))
        groups.append(detail(f"Профиль {profile_id}", "".join(rows), opened=True))
    return detail("Происхождение полей и включение в запросы", "".join(groups) or
                  "<p>Поля профиля ещё не зафиксированы.</p>")


def _acquaintance(snapshot):
    confirmations = snapshot["context"]["confirmations"]
    if not confirmations:
        log = _event_log([item for item in snapshot["events"] if item["kind"] == "acquaintance"])
        return log or "<p>Подтверждённое знакомство отсутствует.</p>"
    sections = []
    for item in confirmations:
        answers = item["answers_json"]
        rows = []
        question_objects = {q["key"]: q for q in (item["question_schema_json"].get("questions") or [])
                            if isinstance(q, dict) and "key" in q}
        for entry in answers.get("items", []):
            question = entry.get("question_text") or entry.get("question") or question_objects.get(entry.get("key"), {}).get("text")
            rows.append(f'<div class="reading"><strong>{h(question or entry.get("key"))}</strong>'
                        f'{_prose(entry.get("raw_answer", ""))}</div>')
        sections.append(detail(f'Подтверждение {item["id"]} · {item["confirmed_at"]}',
                               "".join(rows) + detail("Полная запись", pre(item)),
                               ident=anchor("confirmation", item["id"]), opened=item is confirmations[-1]))
    history = _event_log([item for item in snapshot["events"] if item["kind"] in {"acquaintance", "profile_resolved"}])
    return "".join(sections) + history


def _material(value, label=None):
    if isinstance(value, str):
        return (f'<h4>{h(label)}</h4>' if label else "") + _prose(value)
    if not isinstance(value, dict):
        return pre(value)
    title = value.get("title") or value.get("name") or value.get("Название") or label
    text = value.get("text") or value.get("Текст") or value.get("content_text") or value.get("content")
    content = _prose(text) if isinstance(text, str) else pre(value)
    return (f'<h4>{h(title)}</h4>' if title else "") + content


_DIALOGUE_STATUS = {
    "failed": "Ход остановлен",
    "applied": "Ход применён",
    "rejected_late": "Ход отклонён",
    "superseded": "Попытка замещена",
}


def _dialogue_history(snapshot, calls):
    by_attempt = defaultdict(list)
    for event, exchanges, validations in calls:
        if identity := _dialogue_identity(event["scope"]):
            by_attempt[identity].append((event, exchanges, validations))
    outcomes = {identity: event for event in snapshot["events"] if event["kind"] == "dialogue_attempt_outcome"
                if (identity := _dialogue_identity(event["scope"])) is not None}
    following = defaultdict(list)
    for identity, event in outcomes.items():
        scope = event["scope"]
        if scope.get("previous_attempt_token"):
            following[_dialogue_identity(scope, scope["previous_attempt_token"])].append(identity)

    turn_ids = {str(turn["turn_id"]) for situation in snapshot["situations"] for turn in situation["turns"]}
    turns = defaultdict(lambda: defaultdict(list))
    for identity, event in outcomes.items():
        scope, result = event["scope"], event["body"]
        status = result["status"]
        number = scope.get("operation_attempt")
        if status == "applied" and not scope.get("previous_attempt_token") and not following.get(identity):
            continue
        step = f' в позиции {result["sequence_no"]}' if result.get("sequence_no") is not None else ""
        headline = _DIALOGUE_STATUS.get(status, status)
        body = f'<p><strong>Попытка {h(number)} · {h(headline)}</strong>{h(step)}.</p>'
        body += _reason_markup(result)
        attempt_calls = by_attempt.get(identity, [])
        for call, exchanges, validations in attempt_calls:
            rule = call["scope"].get("rule_id")
            semantic = [receipt for receipt in validations if receipt.get("kind") == "dialogue_decision"]
            if status != "applied" and rule and rule == result.get("rule_id"):
                _, provider = _receipts(exchanges)
                raw = provider["body"].get("response_content") if provider else None
                if isinstance(raw, str) and raw:
                    short = raw[:240] + ("…" if len(raw) > 240 else "")
                    body += f'<p>Полученный ответ модели</p><blockquote>{h(short)}</blockquote>'
            if status == "applied":
                body += "".join(_reason_markup(receipt) for receipt in semantic)
            body += f'<p>{link(anchor("call", call["id"]), _call_caption(call, exchanges))}</p>'
        previous = (_dialogue_identity(scope, scope["previous_attempt_token"])
                    if scope.get("previous_attempt_token") else None)
        if previous in outcomes:
            body += f'<p>{link(anchor("dialogue-attempt", previous), "Предыдущая попытка хода")}</p>'
        for successor in following.get(identity, []):
            body += f'<p>{link(anchor("dialogue-attempt", successor), "Следующая попытка хода")}</p>'
        turn_id = str(scope["turn_id"])
        if status == "applied" and previous in outcomes and turn_id in turn_ids:
            body += f'<p>{link(anchor("turn", turn_id), "Реплика, с которой продолжился диалог")}</p>'
        title = f"Попытка хода {number} · {headline}"
        markup = detail(title, body, ident=anchor("dialogue-attempt", identity), opened=True, status=status)
        turns[str(scope.get("assessment_situation_id"))][turn_id].append(markup)
    return turns


def _dialogue(situation, attempts=None):
    if not situation or not situation.get("presented_at"):
        return f'<p>{STATE["not_presented"] if not situation else STATE["unconfirmed"]}.</p>'
    payload = situation["participant_payload"] or {}
    opening = []
    static_fields = (
        ("title", "Название"), ("intro", "Вступление"), ("introduction", "Вступление"), ("task", "Задание"),
        ("task_text", "Задание"), ("instructions", "Инструкции"), ("context", "Контекст"),
        ("scenario", "Ситуация"), ("participant_task", "Задание"), ("background", "Контекст"),
        ("briefing", "Вступление"), ("brief", "Вступление"), ("initial_message", "Вступление"),
        ("opening_text", "Вступление"), ("goal", "Цель"), ("assignment", "Задание"),
        ("initial_situation", "Исходная ситуация"), ("trigger", "Событие"), ("assessee_task", "Задание"),
        ("assessee_position", "Позиция"), ("participants_and_positions", "Участники"),
        ("conditions_and_constraints", "Условия и ограничения"),
    )
    for field, title in static_fields:
        if payload.get(field):
            opening.append(_material(payload[field], title))
    authors = {r["character_id"]: r.get("display_name", r.get("name", r["character_id"]))
               for r in situation["characters"] or [] if r.get("character_id")}
    authors.update(assessee="Участник", assessment="Оценка")
    visible = []
    attempts = dict(attempts or {})
    audiences = situation["audiences"] or {}
    for turn in situation["turns"]:
        ident = str(turn["turn_id"])
        recipients = audiences.get(ident, [])
        if turn["speaker_type"] == "character" and recipients and "assessee" not in recipients:
            continue
        author = authors.get(turn["speaker_id"], turn["speaker_id"])
        recipient = " · " + ", ".join(authors.get(key, key) for key in recipients) if recipients else ""
        rows = attempts.pop(ident, [])
        history = f'<div class="dialogue-attempts">{"".join(rows)}</div>' if rows else ""
        visible.append((turn["sequence_no"], f'<div class="reading" id="{anchor("turn", ident)}">'
                        f'<p><strong>{h(author)}</strong>{h(recipient)}</p>{_prose(turn["content_text"])}{history}</div>'))
    for event in situation["events"]:
        if event["event_type"] not in {"material_disclosed", "mandatory_update"}:
            continue
        content = event["payload_json"]
        recipients = content.get("recipient_ids") or [content.get("recipient") or "assessee"]
        if "assessee" not in recipients or content.get("content") is None:
            continue
        visible.append((event["sequence_no"], f'<div class="reading" id="{anchor("material", event["event_id"])}">'
                        f'{_material(content["content"], event["material_id"])}</div>'))
    opening_markup = "".join(opening)
    unplaced = "".join("".join(rows) for rows in attempts.values())
    if unplaced:
        unplaced = f'<div class="dialogue-attempts"><h4>Попытки без сохранённой реплики</h4>{unplaced}</div>'
    return (f'<p class="meta" id="{anchor("presented", situation["assessment_situation_id"])}">'
            f'Открыта {h(situation["presented_at"])} · AS {h(situation["assessment_situation_id"])}</p>'
            f'{opening_markup}' + "".join(row[1] for row in sorted(visible)) + unplaced +
            detail("Сохранённая карточка участника", pre(payload)))


def _other_turns(situation):
    rows = []
    audiences = situation["audiences"] or {}
    for turn in situation["turns"]:
        ident = str(turn["turn_id"])
        recipients = audiences.get(ident, [])
        if turn["speaker_type"] == "character" and recipients and "assessee" not in recipients:
            rows.append(f'<div class="reading" id="{anchor("turn", ident)}">'
                        f'<p>{h(turn["speaker_id"])} · {h(", ".join(recipients))}</p>'
                        f'{_prose(turn["content_text"])}</div>')
    return detail("Служебные реплики вне диалога участника", "".join(rows)) if rows else ""


def _request_payloads(snapshot, exchanges):
    for ref in _verified_messages(exchanges) or []:
        if ref.get("role") != "user":
            continue
        text = snapshot["message_content"].get(ref.get("content_sha256"))
        if isinstance(text, str):
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                yield payload


def _pointer(payload, path):
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    current = payload
    for part in path[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and len(key) <= 10 and key.isascii() and key.isdigit() and int(key) < len(current):
            current = current[int(key)]
        else:
            return None
    return current


def _candidate_path(payload, path, protocol):
    candidate = payload.get("candidate_as")
    if not isinstance(candidate, dict):
        return None
    plan = payload.get("applicability_plan") or {}
    protocol = protocol or plan.get("protocol") or payload.get("protocol") or {}
    located = _locate_candidate_path(candidate, path, mixed_paths=protocol.get("version") in SERVER_BOUND_REVIEW_PACKAGES)
    if located and located[1]:
        address = located[0]
        return address, candidate_path_value(candidate, address)
    return None


def _review_source(check, payloads, protocol):
    findings = check.get("findings") or []
    findings = [item for item in findings if isinstance(item, dict)] if isinstance(findings, list) else []
    adversarial = check.get("adversarial_review") or {}
    conflicts = adversarial.get("candidate_conflicts") if isinstance(adversarial, dict) else None
    path_fields = [check.get("evidence_paths"), conflicts, *(item.get("paths") for item in findings)]
    paths = dict.fromkeys(path for field in path_fields if isinstance(field, list)
                         for path in field if isinstance(path, str))
    rows = []
    resolved = set()
    for payload in payloads:
        plan = payload.get("applicability_plan") or {}
        definitions = payload.get("protected_checks") or plan.get("required_checks") or []
        for definition in definitions:
            if isinstance(definition, dict) and definition.get("check_id") == check.get("check_id"):
                label = definition.get("requirement") or definition.get("statement") or definition.get("name")
                rows.append(detail("Фактическое задание рецензенту", _prose(label) if label else pre(definition)))
        for path in paths:
            address = _candidate_path(payload, path, protocol)
            if address is not None:
                tokens, value = address
                if tokens == ("Материалы",) and isinstance(value, list):
                    markup = ("<p>Роль указала коллекцию материалов. Конкретный фрагмент не уточнён.</p>"
                              + "".join(_material(item, item.get("MaterialID") if isinstance(item, dict) else None)
                                        for item in value))
                else:
                    markup = _material(value)
            elif path.startswith(("/candidate_as", "candidate_as")):
                continue
            else:
                value = _pointer(payload, path)
                if value is None:
                    continue
                markup = _material(value)
            resolved.add(path)
            rows.append(detail(path, markup))
    rows.extend(f'<p>Указатель <code>{h(path)}</code> не разрешён по подтверждённому входу.</p>'
                for path in paths if path not in resolved)
    return "".join(rows) or "<p>Указатель на фрагмент входа отсутствует.</p>"


def _validator_check(check):
    if not isinstance(check, dict):
        return ""
    issues = [item for item in check.get("protocol_errors") or [] if isinstance(item, dict)]
    if not issues and check.get("protocol_error_code"):
        issues = [{"code": check["protocol_error_code"]}]
    error_items = "".join(
        f'<li><code>{h(issue.get("code"))}</code>'
        + (f' · поле <code>{h(issue["path"])}</code>' if issue.get("path") else "") + "</li>"
        for issue in issues)
    reason = check.get("reason") or check.get("explanation")
    return (f'<p><strong>{h(check.get("status") or "Нет статуса")}</strong></p>'
            + (f'<p>{h(reason)}</p>' if reason else "") + (f'<ul>{error_items}</ul>' if error_items else ""))


def _context_receipt(receipt):
    stage = {"selection": "Выбор ситуации", "materials": "Материалы собранной ситуации"}.get(
        receipt.get("stage"), receipt.get("stage"))
    outcome = {"compatible": "Противоречий не зафиксировано", "findings": "Есть замечания",
               "technical_error": "Техническая ошибка"}.get(receipt.get("status"), receipt.get("status"))
    markup = (f'<p><strong>{h(stage)} · {h(outcome)}</strong> <code>{h(receipt.get("status"))}</code></p>'
              f'<p class="meta">Контрольная сумма входа <code>{h(receipt.get("input_checksum"))}</code></p>')
    if receipt.get("candidate_checksum"):
        markup += f'<p>Проверенная версия материалов <code>{h(receipt["candidate_checksum"])}</code></p>'
    if receipt.get("error_step"):
        markup += f'<p>Стадия сбоя {h(receipt["error_step"])} · {h(receipt.get("error_category"))}</p>'
    for finding in receipt.get("findings") or []:
        requirement = finding.get("requirement") or {}
        citations = [requirement, *(finding.get("evidence") or [])]
        quotes = "".join(f'<blockquote>{h(item.get("quote"))} <code>{h(item.get("path"))}</code></blockquote>'
                         for item in citations if isinstance(item, dict))
        markup += (f'<div class="reading"><strong>{h(finding.get("kind"))}</strong>'
                   f'<p>{h(finding.get("premise"))}</p><p>{h(finding.get("consequence"))}</p>{quotes}</div>')
    return markup + detail("Сохранённая квитанция", pre(receipt))


_PROCESS_REASON = {
    "PROVIDER_JSON_INVALID": "Ответ модели не разобран как JSON.",
    "SEMANTIC_OUTPUT_INVALID": "Ответ модели не прошёл разбор по формату решения правила диалога.",
    "M8_DESCRIPTION_SUMMARY_INVALID": (
        "Сводка не прошла проверку формата или опоры на сохранённые выводы."
    ),
    "M8_DESCRIPTION_FORMAT_INVALID": "Форма описания M8 не соответствует контракту.",
    "M8_DESCRIPTION_OUTPUT_INVALID": "Ответ не содержит требуемую структуру описания M8.",
    "M8_DESCRIPTION_LIMITATIONS_INVALID": "Ограничения в ответе не совпадают с доступными основаниями.",
    "M8_DESCRIPTION_PROVIDER_LENGTH": "Ответ оборвался из-за ограничения длины.",
    "M8_DESCRIPTION_PROVIDER_EMPTY_RESPONSE": "Провайдер вернул пустой ответ.",
    "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID": "Проверка охватила не все выводы из описания.",
    "M6_SCHEMA_VALIDATION": "Ответ не соответствует схеме оценивания.",
    "M6_INVALID_JSON": "Ответ оценивания не разобран как JSON.",
    "M6_AI_IDENTITY_MISMATCH": "Записанный вызов расходится с закреплёнными настройками модели.",
    "M6_ASSESSMENT_ATTEMPT_SUPERSEDED": "Запрос уже обработан другой попыткой.",
    "M6_ASSESSMENT_ATTEMPT_EXPIRED": "Срок обработки этой попытки истёк.",
    "M5_BATTERY_PROFILE_REVIEW_INVALID": "Ответ о применимости ситуаций не соответствует контракту.",
    "M5_BATTERY_WORK_TASK_REVIEW_INVALID": "Ответ о рабочей задаче не соответствует контракту.",
    "M5_BATTERY_WORK_TASK_EVIDENCE_INVALID": "Подтверждение рабочей задачи не найдено по указанной ссылке.",
}


def _reason_markup(record):
    code = record.get("code") or record.get("error_code") or record.get("reason_code")
    rule = record.get("rule_id")
    fields = [f'<code>{h(code)}</code>'] if code else []
    if rule:
        fields.append(f'Правило <code>{h(rule)}</code>')
    reason = record.get("basis") or record.get("message") or _PROCESS_REASON.get(code)
    return (("<p>" + " · ".join(fields) + "</p>") if fields else "") + (_prose(reason) if reason else "")


def _validation_issues(record):
    items = []
    for issue in record.get("validation_errors") or []:
        if not isinstance(issue, dict):
            continue
        path = issue.get("path")
        if isinstance(path, list):
            path = "/".join(map(str, path))
        target = issue.get("indicator_id")
        code = issue.get("code")
        items.append(f'<li><code>{h(code)}</code>' + (f' · поле <code>{h(path)}</code>' if path else "")
                     + (f' · индикатор {h(target)}' if target else "") + "</li>")
    return "<ul>" + "".join(items) + "</ul>" if items else ""


def _assessment_processing(record):
    interim = record["mode"] == "interim"
    label = "Промежуточное оценивание" if interim else "Итоговое оценивание"
    status = record.get("status")
    if status != "stored":
        action = "Результат не применён" if status == "not_applied" else "Результат не сохранён"
        return f'<p><strong>{label} · {action}</strong></p>' + _reason_markup(record) + _validation_issues(record)

    boundary = record.get("boundary_sequence")
    caption = "Сохранён частичный результат C-54" if record.get("result_status") == "partial_failure" else "Сохранён результат C-54"
    body = f'<p><strong>{label} · {caption}</strong></p>'
    if boundary is not None:
        body += f'<p>Оценивались материалы по позицию {h(boundary)} включительно.</p>'
    outcomes = {"INTERIM": "Промежуточный разбор", "ASSESSED": "Оценён", "NO_ASSESSMENT": "Оценка отсутствует",
                "TECHNICAL_FAILURE": "Технический сбой"}
    for row in record.get("targets") or []:
        status = outcomes.get(row["status"], row["status"])
        level = row.get("outcome")
        outcome = ("Недостаточно свидетельств · INSUFFICIENT_EVIDENCE"
                   if level == "INSUFFICIENT_EVIDENCE" else level)
        level = f' · {h(outcome)}' if outcome is not None else ""
        body += f'<p><strong>{h(row["indicator_id"])} · {h(status)}{level}</strong></p>'
        body += _prose(row["rationale"]) if row.get("rationale") else ""
        uncertainty = row.get("uncertainty") or {}
        for label, key in (("Какого признака не хватает", "missing_or_conflicting_feature"),
                           ("Влияние на оценку", "impact"), ("Нужное уточнение", "clarification_needed")):
            if uncertainty.get(key):
                body += f'<p>{label} · {h(uncertainty[key])}</p>'
        if row.get("stop_reason"):
            body += f'<p>Причина остановки · {h(row["stop_reason"])}</p>'
    if interim:
        body += "<p>Квитанция передаёт основания для решения об уточнении на этапе диалога.</p>"
    else:
        body += "<p>Сохранены итоговые основания для проверки допуска вкладов в расчёт.</p>"
    result_id = record.get("result_event_id")
    if result_id is not None:
        body += f'<p>{link(anchor("event", result_id), "Сохранённая версия оценивания")}</p>'
    return body


def _profile_processing(record):
    if record.get("status") != "accepted":
        return "<p><strong>Ответ по профилю отклонён.</strong></p>" + _reason_markup(record)
    titles = {"applicable": "Условия применимости подтверждены", "incompatible": "Выявлено несовпадение",
              "clarification_required": "Требуется уточнение"}
    body = []
    for item in record.get("assessments") or []:
        status = item.get("status")
        label = ("Рабочая задача подтверждена" if status == "applicable" and record["kind"] == "profile_work_task"
                 else titles.get(status, status))
        criteria = f'<p>Проверенное условие <code>{h(item["criterion"])}</code></p>' if item.get("criterion") else ""
        body.append(f'<p><strong>{h(item.get("case_id"))} · {h(label)}</strong></p>' + criteria + _reason_markup(item))
    return "".join(body)


def _general_processing(event, record, relations):
    role = event["scope"].get("role")
    status = record.get("status")
    known = {"accepted": "Ответ прошёл проверку", "rejected": "Ответ отклонён",
             "technical_failure": "Технический сбой при обработке"}
    label = known.get(status)
    if status == "accepted" and role == "m8-description-validation":
        label = "Смысловая проверка M8 принята"
    elif status == "rejected" and role == "m8-description-validation" and record.get("kind") == "m8_validation":
        label = "Смысловая проверка M8 отклонила описание"
    if not label and (record.get("code") or record.get("error_code")):
        label = "Сохранена ошибка обработки"
    text = f'<p><strong>{h(label or "Итог обработки в квитанции отсутствует")}</strong></p>'
    if record.get("outcome") is not None:
        text += f'<p>Результат правила · <code>{h(record["outcome"])}</code></p>'
    text += _reason_markup(record) + _validation_issues(record)
    for title, field in (("Вывод", "claim_decisions"), ("Фраза сводки", "summary_decisions")):
        for item in record.get(field) or []:
            if item.get("decision") != "supported":
                text += (f'<p>{title} {item["index"] + 1} · <code>{h(item["decision"])}</code></p>'
                         + _reason_markup(item))
    if status in {"rejected", "technical_failure"}:
        text += "".join(f'<p>{link(anchor("call", call_id), "Открыть следующую попытку обработки")}</p>'
                        for call_id, action in relations if action == "Следующая попытка")
    elif status == "accepted" and role == "m8-description":
        repeated = any(action == "Предыдущая попытка" for _, action in relations)
        readiness = ("Исправленное описание прошло проверку." if repeated else "Описание прошло проверку.")
        text += f'<p>{readiness} Смысловая проверка записывается отдельным вызовом.</p>'
    return text


def _processing_notes(event, validations, preparation_links=(), *, relations=()):
    rows = []
    for validation in validations:
        kind = validation.get("kind")
        if kind == "context_review":
            rows.append(_context_receipt(validation["receipt"]))
        elif kind in {"independent_review", "normalized_review"}:
            caption = ("Итог серверного валидатора" if kind == "normalized_review" else
                       "Результат привязки ответа к заданию")
            checks = "".join(f'<div class="reading"><strong>{h(check.get("check_id"))}</strong>'
                             f'{_validator_check(check)}</div>' for check in validation.get("checks") or [])
            rows.append(f'<h4>{caption}</h4>' + (checks or "<p>Обязательные проверки не извлечены.</p>")
                        + detail("Квитанция обработки", pre(validation)))
        elif kind in {"generated_candidate", "repair_candidate"}:
            rows.append(f'<p>Результат сборки <code>{h(validation.get("candidate_checksum"))}</code></p>'
                        + detail("Квитанция обработки", pre(validation)))
        else:
            if kind == "indicator_assessment":
                outcome = _assessment_processing(validation)
            elif kind in {"profile_fit", "profile_work_task"}:
                outcome = _profile_processing(validation)
            else:
                outcome = _general_processing(event, validation, relations)
            rows.append(f'<div class="processing-outcome">{outcome}</div>'
                        + detail("Квитанция обработки", pre(validation)))
    if not rows:
        rows.append("<p>Отдельная квитанция обработки для этого вызова отсутствует. "
                    "По сведениям о получении ответа итог проверки установить нельзя.</p>")
    if preparation_links:
        rows.append("<p>" + " · ".join(link(target, label) for target, label in preparation_links) + "</p>")
    return "".join(rows)


def _preparation_scope(event):
    scope = event["scope"]
    return scope.get("operation_id"), scope.get("attempt_token") or scope.get("operation_attempt")


def _extra_preparation_events(snapshot, case):
    key = case["case_id"], case["case_version"]
    return [event for event in snapshot["events"]
            if event["kind"] in {"as_candidate", "as_repair", "context_review_selection"}
            and _case_event_matches(event, key, case["situation"])]


def _candidate_ref(event):
    scope = event["scope"]
    dispatch = scope.get("review_dispatch") or {}
    return dispatch.get("candidate_sha256") or scope.get("candidate_checksum")


def _same_preparation(left, right):
    left_scope, right_scope = _preparation_scope(left), _preparation_scope(right)
    return left_scope[0] is not None and left_scope == right_scope


def _preparation_links(snapshot, route, calls):
    targets = defaultdict(list)
    for case in route:
        events = _extra_preparation_events(snapshot, case)
        for event, exchanges, validations in _case_calls(case, calls):
            role = event["scope"].get("role")
            if role in {"tester", "challenger", "context_review"}:
                targets[event["id"]].append((anchor("review-call", event["id"]), "Сопоставление при подготовке"))
            if role in {"tester", "challenger", "context_review", "generator", "repair"}:
                for trace in case["traces"]:
                    if _same_preparation(event, trace):
                        targets[event["id"]].append((anchor("preparation-decision", trace["id"]), "Решение сервера"))
                if role == "context_review":
                    targets[event["id"]].extend(
                        (anchor("context-selection", selection["id"]), "Выбранная версия материалов")
                        for selection in events if selection["kind"] == "context_review_selection"
                        and _same_preparation(event, selection))
                referenced = _candidate_ref(event)
                referenced = referenced or next((item.get("candidate_checksum") for item in validations
                                                if item.get("kind") in {"generated_candidate", "repair_candidate"}), None)
                if referenced:
                    for candidate in events:
                        if (_same_preparation(event, candidate) and candidate["kind"] in {"as_candidate", "as_repair"}
                                and candidate["body"].get("candidate_checksum") == referenced):
                            targets[event["id"]].append((anchor("prepared-candidate", candidate["id"]), "Версия ситуации"))
                            break
    return {key: tuple(dict.fromkeys(value)) for key, value in targets.items()}


def _call_navigation(event, *, links=()):
    return ("<p>" + " · ".join([link(anchor("call", event["id"]), "Исходник вызова"),
                              link(anchor("call-input", event["id"]), "Точный вход")]
                             + [link(target, label) for target, label in links]) + "</p>")


def _raw_role_check(check, payloads, protocol):
    reason = check.get("reason") or check.get("explanation")
    rows = [f'<p><strong>Ответ роли · {h(check.get("status") or "Статус отсутствует")}</strong></p>']
    if reason:
        rows.append(f'<blockquote>{h(reason)}</blockquote>')
    findings = check.get("findings") or []
    for finding in findings if isinstance(findings, list) else []:
        if not isinstance(finding, dict):
            continue
        rows.append(f'<p><strong>Замечание роли</strong> {h(finding.get("reason"))}</p>')
        if requirement := finding.get("requirement_ref"):
            rows.append(f'<p>Требование по ссылке роли <code>{h(requirement)}</code></p>')
        elif "requirement_ref" not in finding:
            rows.append("<p>Поле <code>requirement_ref</code> в замечании роли отсутствует.</p>")
    adversarial = check.get("adversarial_review")
    if isinstance(adversarial, dict) and adversarial.get("resolution"):
        rows.append(f'<p>Разбор возражений роли</p><blockquote>{h(adversarial["resolution"])}</blockquote>')
    return "".join(rows) + _review_source(check, payloads, protocol)


def _review_comparison(snapshot, case, calls):
    groups = defaultdict(lambda: defaultdict(list))
    comparisons = []
    protocols = {}
    selections = [event for event in _extra_preparation_events(snapshot, case)
                  if event["kind"] == "context_review_selection"]
    for trace_event in case["traces"]:
        trace = trace_event["body"]
        phases = [trace.get("tester") or {}, (trace.get("repair") or {}).get("original_tester") or {}]
        for tested in phases:
            version = tested.get("candidate_checksum") or trace.get("candidate_checksum")
            scope = _preparation_scope(trace_event)
            protocols[(scope, version)] = tested.get("protocol")
            for role, checks in (tested.get("independent_checks") or {}).items():
                for check in checks:
                    groups[(scope, version, check.get("check_id"))][role].append(
                        ("server", None, detail("Сохранённый итог валидатора по проверке роли", _validator_check(check))))

    for event, exchanges, validations in calls:
        role = event["scope"].get("role")
        if role not in {"tester", "challenger", "context_review"}:
            continue
        decision_links = [(anchor("preparation-decision", trace["id"]), "Решение сервера")
                          for trace in case["traces"] if _same_preparation(event, trace)]
        navigation = _call_navigation(event, links=decision_links)
        caption = _call_caption(event, exchanges)
        ident = anchor("review-call", event["id"])
        if role == "context_review":
            selected = [(anchor("context-selection", item["id"]), "Выбранная версия материалов")
                        for item in selections if _same_preparation(event, item)]
            link_markup = ("<p>Выбор версии материалов в этой попытке не зафиксирован.</p>" if not selected else "")
            body = navigation + _processing_notes(event, validations, selected) + link_markup
            comparisons.append(detail(caption, body, ident=ident))
            continue
        _, result = _receipts(exchanges)
        content = result["body"].get("response_content") if result else None
        try:
            raw = json.loads(content) if isinstance(content, str) else None
        except json.JSONDecodeError:
            raw = None
        checks = raw.get("checks") if isinstance(raw, dict) else None
        checks = [check for check in checks if isinstance(check, dict)] if isinstance(checks, list) else []
        if not checks:
            comparisons.append(detail(caption, navigation + "<p>Строки проверки в исходном ответе недоступны.</p>"
                                      + _processing_notes(event, validations), ident=ident))
            continue
        payloads = list(_request_payloads(snapshot, exchanges))
        scope, version = _preparation_scope(event), _candidate_ref(event)
        normalized = {check.get("check_id"): check for item in validations if item.get("kind") == "normalized_review"
                      for check in item.get("checks") or []}
        for index, check in enumerate(checks):
            key = check.get("check_id")
            body = navigation + _raw_role_check(check, payloads, protocols.get((scope, version)))
            if key in normalized:
                body += f'<h4>Оценка серверного валидатора</h4>{_validator_check(normalized[key])}'
            groups[(scope, version, key)][role].append(
                ("raw", key in normalized, detail(caption, body, ident=ident if index == 0 else None, opened=True)))
    for (scope, version, check_id), roles in groups.items():
        columns = []
        for role in ("tester", "challenger"):
            entries = roles.get(role, [])
            raw_rows = [markup for kind, _, markup in entries if kind == "raw"]
            has_normalized = any(normalized for _, normalized, _ in entries)
            server_rows = [markup for kind, _, markup in entries if kind == "server"]
            contents = "".join(raw_rows) or "<p>Дословный ответ по этой проверке не зафиксирован.</p>"
            if not has_normalized:
                contents += "".join(server_rows)
            columns.append(f'<div class="card"><h4>{h(ROLE[role])}</h4>{contents}</div>')
        label = check_id or "Проверка без идентификатора"
        version_meta = f'<p class="meta">Версия проверки <code>{h(version)}</code></p>' if version else ""
        comparisons.append(detail(label, version_meta + '<div class="cols review-comparison">' + "".join(columns) + "</div>"))
    return "".join(comparisons)


def _candidate_markup(candidate):
    if not isinstance(candidate, dict):
        return _material(candidate)
    sections = []
    for field, value in candidate.items():
        if isinstance(value, list):
            items = []
            for item in value:
                marker = item.get("MaterialID") or item.get("EventID") or item.get("CharacterID") if isinstance(item, dict) else None
                items.append(_material(item, marker))
            contents = "".join(items)
        else:
            contents = _material(value)
        sections.append(detail(field, contents, opened=field in {"Материалы", "Ситуация", "Задание"}))
    return "".join(sections)


def _preparation_decision(trace, situation, checked_event):
    decision = trace.get("admission_decision") or {}
    standard = decision.get("standard") or {}
    actual = decision.get("actual") or {}
    rule = decision.get("rule") or {}
    version = (decision.get("checked_version") or {}).get("checksum") or trace.get("candidate_checksum")
    standard_admitted = {True: "да", False: "нет"}.get(standard.get("admitted"), "нет записи")
    actual_admitted = {True: "да", False: "нет"}.get(actual.get("admitted"), "нет записи")
    result = (f'<p>Штатный вердикт <strong>{h(standard.get("review_status") or "Нет записи")}</strong> · '
              f'допуск по штатному правилу {standard_admitted}</p>'
              f'<p>Фактическое действие сервера <strong>{h(actual.get("reason") or "Нет записи")}</strong> · '
              f'допуск {actual_admitted}</p>'
              f'<p>Применённое правило {h(rule.get("mode"))} · версия {h(rule.get("version"))}</p>'
              f'<p>Проверенная версия <code>{h(version)}</code></p>')
    if checked_event:
        result += f'<p>{link(anchor("prepared-candidate", checked_event["id"]), "Открыть проверенную версию")}</p>'
    presentation = (situation or {}).get("preparation") or {}
    if presentation.get("candidate_checksum") == version and version and situation.get("presented_at"):
        result += (f'<p>Предъявление подтверждено · {h(situation["presented_at"])} · '
                   f'{link(anchor("presented", situation["assessment_situation_id"]), "Карточка участника")} · '
                   f'<code>{h(version)}</code></p>')
    elif actual:
        result += "<p>Предъявление этой версии не подтверждено в отчёте.</p>"
    return result + detail("Сохранённое решение сервера", pre(decision))


def _preparation(snapshot, case, calls):
    traces = case.get("traces") or []
    situation = case.get("situation")
    accepted_trace = (situation or {}).get("preparation")
    rows = []
    events = _extra_preparation_events(snapshot, case)
    candidate_events = [event for event in events if event["kind"] in {"as_candidate", "as_repair"}]
    for event in candidate_events:
        body = event["body"]
        checksum = body.get("candidate_checksum")
        caption = "Собранная версия ситуации" if event["kind"] == "as_candidate" else "Версия после исправления"
        text = _candidate_markup(body["candidate_as"]) if body.get("candidate_as") else "<p>Версия не собрана.</p>"
        rows.append(detail(caption, f'<p>Контрольная сумма <code>{h(checksum)}</code></p>' + text,
                           ident=anchor("prepared-candidate", event["id"])))
    for event in events:
        if event["kind"] != "context_review_selection":
            continue
        selection = event["body"]
        checksum = selection.get("checksum")
        references = [call for call in calls if call[0]["scope"].get("role") == "context_review"
                      and _same_preparation(event, call[0]) and _candidate_ref(call[0]) == checksum]
        linked = "".join(_call_navigation(call[0]) for call in references)
        verification = {True: "проверка подтверждена", False: "проверка не подтверждена"}.get(
            selection.get("verified"), "нет статуса проверки")
        rows.append(detail("Выбранная версия после проверки материалов",
                           f'<p><code>{h(checksum)}</code> · {h(verification)}</p>{linked}'
                           + detail("Квитанция выбора", pre(selection)), ident=anchor("context-selection", event["id"])))
    for trace_event in traces:
        trace = trace_event["body"]
        view = next((event for event in candidate_events if _same_preparation(event, trace_event)
                     and event["body"].get("candidate_checksum") == trace.get("candidate_checksum")), None)
        result = _preparation_decision(trace, situation, view)
        notes = [call for call in calls if _same_preparation(call[0], trace_event)
                 and call[0]["scope"].get("role") in {"tester", "challenger", "context_review"}]
        if notes:
            result += detail("Проверки, записанные в этой попытке подготовки", "<ul>" + "".join(
                f'<li>{link(anchor("review-call", event["id"]), _call_caption(event, exchanges))}'
                f'{_call_navigation(event)}</li>'
                for event, exchanges, _ in notes) + "</ul>")
        if repair := trace.get("repair"):
            result += f'<p>Исправление · {h(repair.get("outcome"))}</p>'
        if not view and trace.get("candidate_as"):
            result += detail("Собранный текст ситуации", _candidate_markup(trace["candidate_as"]))
        rows.append(detail(f'Решение по подготовке · попытка {trace_event["scope"].get("operation_attempt") or 1}',
                           result, ident=anchor("preparation-decision", trace_event["id"]), opened=True))
    if not traces and accepted_trace:
        rows.append(detail("Сохранённая запись подготовки", _preparation_decision(accepted_trace, situation, None)
                           + detail("Технические поля", pre(accepted_trace)), opened=True))
    comparison = _review_comparison(snapshot, case, calls)
    if comparison:
        rows.append(detail("Сопоставление Tester, Challenger и проверка контекста", comparison,
                           ident=anchor("review-case", case["ident"]), opened=True))
    return "".join(rows) or "<p>Подготовка не зафиксирована.</p>"


def _route(snapshot):
    plan = snapshot["plan"] or {}
    route = [dict(entry, position=index) for index, entry in enumerate(plan.get("route") or [], 1)]
    route_meta = {(item.get("case_id"), item.get("case_version")): item for item in plan.get("catalog", [])}
    rows = []
    assigned = set()
    traces = [e for e in snapshot["events"] if e["kind"] == "as_prepared"]
    inputs = [e for e in snapshot["events"] if e["kind"] == "as_input"]
    for entry in route:
        key = (entry["case_id"], entry["case_version"])
        attempts = [s for s in snapshot["situations"]
                    if s["position_no"] == entry["position"] or
                    (s["position_no"] is None and (s["case_id"], s["case_version"]) == key)]
        rows.extend(_route_entries(entry, key, attempts, traces, inputs, route_meta))
        assigned.update(s["id"] for s in attempts)
    for situation in snapshot["situations"]:
        if situation["id"] in assigned:
            continue
        key = (situation["case_id"], situation["case_version"])
        entry = {"position": situation["position_no"] or len(rows) + 1, "case_id": key[0], "case_version": key[1]}
        rows.extend(_route_entries(entry, key, [situation], traces, inputs, route_meta))
    return rows


def _route_entries(entry, key, attempts, traces, inputs, route_meta):
    rows = []
    for situation in attempts or [None]:
        entry_traces = [e for e in traces if _case_event_matches(e, key, situation)]
        entry_inputs = [e for e in inputs if _case_event_matches(e, key, situation)]
        if situation:
            status = situation["status"] if situation["presented_at"] else "unconfirmed"
        else:
            status = "not_presented" if entry_inputs else "not_reached"
        payload = situation["participant_payload"] if situation else {}
        title = ((payload or {}).get("title") or entry.get("title") or (route_meta.get(key) or {}).get("title") or key[0])
        ident = anchor("situation", situation["assessment_situation_id"] if situation else
                       f'{entry["position"]}:{key[0]}:{key[1]}')
        rows.append(dict(entry, situation=situation, traces=entry_traces, inputs=entry_inputs, title=title,
                         status=status, ident=ident))
    return rows


def _case_event_matches(event, key, situation):
    scope = event["scope"]
    if str(scope.get("assessment_situation_id") or ""):
        return bool(situation and str(scope["assessment_situation_id"]) == str(situation["assessment_situation_id"]))
    if (scope.get("case_id"), scope.get("case_version")) != key:
        return False
    return (not situation or not scope.get("decision_id") or
            str(scope["decision_id"]) == str(situation["decision_id"]))


def _case_calls(case, calls):
    key = (case["case_id"], case["case_version"])
    return [call for call in calls if _case_event_matches(call[0], key, case["situation"])]


def _raw_messages(snapshot):
    contents = snapshot["message_content"]
    cards = []
    for sha, message in contents.items():
        cards.append(detail(f"Сообщение {sha[:12]}", pre(message), ident=anchor("message", sha)))
    return "".join(cards)


def _turn_links(binding, turns):
    evidence = binding["evidence"]
    ia = binding["ia"]
    refs = ia.get("refs") or []
    ids = {ref["id"] for ref in refs if ref.get("kind") == "evidence"}
    bundles = {ref["id"] for ref in refs if ref.get("kind") == "bundle"}
    for bundle in evidence.get("bundles") or []:
        if bundle["indicator_id"] == binding["indicator_id"] and bundle["indicator_id"] in bundles:
            ids.update(bundle["evidence_ids"])
    sources = [item for item in evidence.get("evidence") or [] if item["id"] in ids]
    fragments = {item["id"]: item for item in evidence.get("fragments") or []}
    paragraphs = [f'<p>{link(anchor("turn", ref["id"]), "Исходная реплика")}</p>'
                  for ref in refs if ref.get("kind") == "turn" and ref["id"] in turns]
    for item in sources:
        refs = []
        for fragment_id in item.get("fragment_ids") or []:
            fragment = fragments.get(fragment_id)
            if not fragment:
                continue
            turn_id = str(fragment.get("turn_id"))
            text = fragment.get("quote") or fragment.get("text") or fragment_id
            refs.append(f'<blockquote>{h(text)}</blockquote>' +
                        (link(anchor("turn", turn_id), "Исходная реплика") if turn_id in turns
                         else "<p>Реплика по сохранённой ссылке недоступна.</p>"))
        paragraphs.append(detail(f'Свидетельство {item.get("id") or item.get("evidence_id")} · {item.get("type") or item.get("evidence_type", "")}',
                                 "".join(refs) + detail("Сохранённые поля", pre(item))))
    return "".join(paragraphs) or "<p>Свидетельства по сохранённому указателю недоступны.</p>"


def _score(skill):
    return (skill.get("score") or {}).get("value")


def _skill_name(skill):
    return skill.get("skill_name") or skill["skill_id"]


def _radar(competency, skills):
    if not skills:
        return ""
    points = []
    labels = []
    numeric = []
    for index, skill in enumerate(skills):
        angle = -math.pi / 2 + index * 2 * math.pi / len(skills)
        vector = (math.cos(angle), math.sin(angle))

        def position(radius):
            return 132 + vector[0] * radius, 130 + vector[1] * radius

        x, y = position(90)
        label_x, label_y = position(109)
        target = anchor("skill", skill["skill_id"])
        value = _score(skill)
        name = _skill_name(skill)
        score = value if value is not None else "Нет показателя"
        points.append(f'<line class="axis" x1="132" y1="130" x2="{x:.2f}" y2="{y:.2f}"/>')
        points.append(f'<a href="#{target}" aria-label="{h(name)} · {h(score)}">'
                      f'<text x="{label_x:.2f}" y="{label_y + 4:.2f}" text-anchor="middle">{index + 1}</text></a>')
        if value is not None:
            dot_x, dot_y = position(float(value) * 30)
            numeric.append(((f"{dot_x:.2f}", f"{dot_y:.2f}"), skill))
        labels.append(f'<li>{link(target, name)} · {h(score)}</li>')
    rings = "".join(f'<circle class="grid" cx="132" cy="130" r="{level * 30}"/>' for level in range(1, 4))
    polygon = ""
    if len(numeric) == len(skills) and len(numeric) > 2:
        joined = " ".join(",".join(point) for point, _ in numeric)
        polygon = f'<polygon class="polygon" points="{joined}"/>'
    by_position = defaultdict(list)
    for position, skill in numeric:
        by_position[position].append(skill)
    dots = []
    choices = []
    for (x, y), coincident in by_position.items():
        if len(coincident) == 1:
            skill = coincident[0]
            target = anchor("skill", skill["skill_id"])
            caption = f'{_skill_name(skill)} · {_score(skill)} из 3'
            css = "point"
        else:
            ids = tuple(skill["skill_id"] for skill in coincident)
            target = anchor("radar-options", (competency.get("competency_id"), ids))
            caption = f'Общая точка · выбрать навык из {len(coincident)}'
            css = "point shared-point"
            entries = "".join(f'<li>{link(anchor("skill", skill["skill_id"]), _skill_name(skill))}'
                              f' · {h(_score(skill))}</li>' for skill in coincident)
            choices.append(detail(caption, f"<ul>{entries}</ul>", ident=target))
        dots.append(f'<a href="#{target}" aria-label="{h(caption)}"><title>{h(caption)}</title>'
                    f'<circle class="hit" cx="{x}" cy="{y}" r="11"/>'
                    f'<circle class="{css}" cx="{x}" cy="{y}" r="5.5"/></a>')
    title = competency.get("competency_name") or "Группа навыков"
    return (f'<figure><figcaption><strong>{h(title)}</strong></figcaption>'
            f'<svg viewBox="0 0 264 260" role="group" aria-label="{h(title)}. Шкала от 0 до 3">'
            f'{rings}{"".join(points)}{polygon}{"".join(dots)}</svg>'
            f'{"".join(choices)}<ol>{"".join(labels)}</ol></figure>')


def _stored_texts(values):
    messages = [item.get("message") if isinstance(item, dict) else item for item in values]
    return [text for text in dict.fromkeys(item for item in messages if isinstance(item, str)) if text.strip()]


def _text_list(values):
    messages = _stored_texts(values)
    return "<ul>" + "".join(f"<li>{h(text)}</li>" for text in messages) + "</ul>" if messages else ""


def _description_claims(claims):
    labels = {
        "observation": "Наблюдавшееся действие", "explanation": "Что означает результат",
        "context": "Связь с работой участника", "quote": "Ответ участника", "limitation": "Ограничение вывода",
    }
    groups = defaultdict(list)
    for claim in claims:
        if claim.get("text"):
            groups[claim.get("kind")].append(claim["text"])
    parts = []
    for kind, messages in groups.items():
        label = labels.get(kind, "Описание результата")
        if kind == "quote":
            text = "".join(f"<blockquote>{h(message)}</blockquote>" for message in _stored_texts(messages))
        else:
            text = "".join(_prose(message) for message in _stored_texts(messages))
        parts.append(f'<p><strong>{label}</strong></p>{text}')
    return "".join(parts)


def _participant_report(c67, skills):
    skill_map = {skill["skill_id"]: skill for skill in skills}
    descriptive = c67.get("descriptive") or {}
    claims = descriptive.get("claims") or []
    summary = "".join(_prose(item) for item in _stored_texts(descriptive.get("summary") or []))
    overall_claims = [claim for claim in claims if not any(key in skill_map for key in claim.get("skill_ids") or [])]
    summary += _description_claims(overall_claims)
    partial = c67.get("partial_result") or {}
    limits = _text_list([*(c67.get("limitations") or []), *(partial.get("limitation_reasons") or []),
                         *(text for claim in overall_claims for text in claim.get("limitations") or [])])
    outcomes = {
        "full_score": "Результат по полному составу навыка",
        "partial_score": "Результат по части навыка",
        "result_without_score": "Есть наблюдения без общего балла по навыку",
        "no_result": "Недостаточно оснований для результата",
    }
    skill_cards = {}
    for skill in skills:
        skill_id = skill["skill_id"]
        score = _score(skill)
        score = "Нет показателя" if score is None else str(score)
        presentation = skill.get("presentation") or {}
        label = presentation.get("label") or outcomes.get(skill.get("outcome"))
        related = [claim for claim in claims if skill_id in (claim.get("skill_ids") or [])]
        content = _prose(skill["skill_description"]) if skill.get("skill_description") else ""
        if label:
            content += f'<p>{h(label)}</p>'
        content += _description_claims(related)
        reasons = _text_list([*(presentation.get("reasons") or []), *(skill.get("limitations") or []),
                              *(text for claim in related for text in claim.get("limitations") or [])])
        if reasons:
            content += f'<p><strong>Ограничения и основания представления результата</strong></p>{reasons}'
        content += f'<p>{link(anchor("skill", skill_id), "Показатель, вклады и свидетельства")}</p>'
        skill_cards[skill_id] = detail(f'{_skill_name(skill)} · {score}', content)
    sections = []
    for competency in c67.get("competencies") or []:
        cards = "".join(skill_cards.pop(skill_id, "") for skill_id in competency["skill_ids"])
        if cards:
            sections.append(detail(competency.get("competency_name") or "Группа навыков", cards, opened=True))
    sections.extend(skill_cards.values())
    recommendations = []
    for recommendation in c67.get("recommendations") or []:
        fields = {"practice": "Практика", "progress_signal": "Как отслеживать прогресс",
                  "application_context": "Где применить"}
        body = "".join(f'<p><strong>{caption}</strong></p>{_prose(recommendation[key])}'
                       for key, caption in fields.items() if recommendation.get(key))
        body += _text_list(recommendation.get("limitations") or [])
        recommendations.append(detail(recommendation.get("goal") or "Рекомендация", body))
    if recommendations:
        sections.append(detail("Сохранённые рекомендации", "".join(recommendations)))
    notices = _text_list(c67.get("recommendation_notices") or [])
    return (summary + (f"<h4>Ограничения результата</h4>{limits}" if limits else "")
            + "".join(sections) + notices + detail("Полный сохранённый результат", pre(c67)))


def _result(snapshot, route):
    report = snapshot["report"]
    if not report:
        state = snapshot["state"]
        return (f'<p>Отчёт участника и радар недоступны. Сохранённое состояние · {h(state.get("step"))} '
                f'{h(state.get("reason"))}</p>' + (detail("Сохранённый расчёт", pre(snapshot["calculation"]))
                    if snapshot["calculation"] else ""))
    c67 = report["c67"]
    calculation = snapshot["calculation"] or {}
    c56 = calculation.get("c56_json") or {}
    by_indicator = defaultdict(list)
    for evidence in snapshot["assessment_evidence"]:
        if evidence["in_calculation"]:
            by_indicator[evidence["indicator_id"]].append(evidence)
    contributions = {item["indicator_id"]: item for item in (calculation.get("result_json") or {}).get("indicator_contributions", [])}
    admission = {item["indicator_id"]: item for item in c56.get("admissions", [])}
    planned = {item["indicator_id"] for item in c56.get("planned_target_set", [])}
    turns = {str(t["turn_id"]) for row in route if row["situation"] for t in row["situation"]["turns"]}
    skills = c67.get("skills") or []
    skill_map = {s["skill_id"]: s for s in skills}
    calculation_skills = {s["skill_id"]: s for s in c56.get("skill_outcomes") or []}
    chart = "".join(_radar(item, [skill_map[key] for key in item["skill_ids"] if key in skill_map])
                    for item in c67.get("competencies") or [])
    foundations = []
    for skill in skills:
        skill_id = skill["skill_id"]
        value = _score(skill)
        score = value if value is not None else "Нет показателя"
        presentation = skill.get("presentation") or {}
        reasons = _text_list(presentation.get("reasons") or [])
        components = calculation_skills.get(skill_id, skill).get("components") or []
        indicator_ids = list(dict.fromkeys(indicator_id for component in components
                                         for indicator_id in component["required_indicator_ids"]))
        indicators = []
        for indicator_id in indicator_ids:
            decision = admission.get(indicator_id)
            contribution = contributions.get(indicator_id)
            if contribution:
                outcome = f'Вклад · {h((contribution.get("score") or {}).get("value"))}'
            elif indicator_id not in planned:
                outcome = "Индикатор не вошёл в маршрут"
            else:
                outcome = "Числовой вклад отсутствует"
            evidence = by_indicator[indicator_id]
            counted = set((contribution or {}).get("included_revision_ids") or [])
            evidence_cards = "".join(detail(
                f'IA {item["ia_id"]} · {item["ia"].get("outcome") or item["ia"].get("status")}'
                + (" · Вошла в числовой вклад" if item["ia_id"] in counted else ""),
                detail("Сохранённая оценка индикатора", pre(item["ia"])) + _turn_links(item, turns),
                ident=anchor("ia", (skill_id, indicator_id, item["ia_id"]))) for item in evidence)
            indicators.append(detail(f"{indicator_id} · {outcome}",
                (detail("Решение о вкладе", pre(decision)) if decision else "") + evidence_cards))
        outcome = presentation.get("label")
        status = f'<p>{h(outcome)}</p>' if outcome else ""
        foundations.append(detail(f'{_skill_name(skill)} · {score}', status + reasons + "".join(indicators),
                                  ident=anchor("skill", skill_id)))
    revision = f'<p>Отчёт M8 {h(report["id"])} · Ревизия результата {h(report["results_revision_id"])}</p>'
    return (revision + '<div class="radars">' + chart + "</div>" +
            detail("Основания расчёта", detail("Правило агрегации и охват", pre({
                "algorithm": c56.get("algorithm"), "coverage": c56.get("coverage"),
                "calculation_ref": c56.get("calculation_ref"),
            })) + "".join(foundations), ident="radar-basis")
            + detail("Сохранённый отчёт участника", _participant_report(c67, skills), ident="m8", opened=True))


def render(snapshot, *, version):
    calls = _model_calls(snapshot)
    connections = _call_connections(calls)
    dialogue = _dialogue_history(snapshot, calls)
    route = _route(snapshot)
    preparation_links = _preparation_links(snapshot, route, calls)
    summary_rows = []
    review_rows = []
    case_rows = []
    operations = {op["operation_id"]: op for op in snapshot["operations"]}
    shown_calls = set()
    for case in route:
        situation = case["situation"]
        ident = case["ident"]
        status = STATE.get(case["status"], case["status"])
        ordinal = f' · прохождение {situation["ordinal"]}' if situation and (situation["ordinal"] or 0) > 1 else ""
        label = f'{case["position"]}. {case["title"]} · {case["case_id"]} · {case["case_version"]}{ordinal}'
        case_calls = _case_calls(case, calls)
        if (any(call[0]["scope"].get("role") in {"tester", "challenger", "context_review"} for call in case_calls)
                or any((trace["body"].get("tester") or {}).get("independent_checks") for trace in case["traces"])):
            review_rows.append(f'<li>{link(anchor("review-case", ident), label)}</li>')
        shown_calls.update(event["id"] for event, _, _ in case_calls)
        refs = []
        for entry in case["inputs"]:
            operation = operations.get(entry["scope"].get("operation_id"))
            if operation:
                refs.append(operation["reference"])
        verdicts = [e["body"].get("admission_decision", {}).get("actual", {}).get("reason") for e in case["traces"]]
        summary_rows.append(f'<tr><td>{link(ident, label)}</td><td>{h(status)}</td>'
                            f'<td>{h(" · ".join(v for v in verdicts if v))}</td>'
                            f'<td>{h(" · ".join(dict.fromkeys(refs)))}</td></tr>')
        original = _event_log([e for e in snapshot["events"]
                               if e["kind"] in {"as_input", "as_candidate", "as_repair"}
                               and _case_event_matches(e, (case["case_id"], case["case_version"]), situation)])
        original += "".join(_call_card(*call, connections, preparation_links.get(call[0]["id"], ())) for call in case_calls)
        if situation:
            original += _other_turns(situation)
            original += detail("Порядок событий и правила выполнения", pre(situation["events"]) + pre(situation["decisions"]))
        attempts = dialogue.get(str(situation["assessment_situation_id"])) if situation else None
        case_rows.append(detail(f"{label} · {status}",
            detail("Ситуация и диалог", _dialogue(situation, attempts), opened=True)
            + detail("Обмен при подготовке", _preparation(snapshot, case, case_calls))
            + detail("Исходные данные", original or "<p>Исходные записи отсутствуют.</p>"),
            ident=ident, css="case"))
    state = snapshot["state"]
    registration = snapshot["registration"]
    cycle = snapshot["cycle"] or {}
    plan = snapshot["plan"] or {}
    program = (plan.get("pilot_plan_binding") or {}).get("program_ref") or {}
    catalog = cycle.get("catalog_ref_json") or {}
    mode = registration["review_rule"]
    report = snapshot.get("report")
    header = (f'<header><p>4К · Служебный доступ</p><h1>Служебный отчёт прогона</h1>'
              f'<p><strong>{h(snapshot["run_no"])}</strong> · Файл {h(version)} · Форма {VERSION}</p>'
              f'<p>{h(STATE[state["status"]])} · {h(state["step"])}'
              f'{(" · " + h(state["reason"])) if state.get("reason") else ""}</p>'
              f'<p>Назначение {h(registration["assignment"]["id"])} · Cycle {h(cycle.get("cycle_id") or "ещё не создан")}</p>'
              f'<p>Приложение {h(registration["release"])} · Программа {h(program.get("code") or "версия недоступна")}'
              f' {h(program.get("version"))} · Каталог {h(catalog.get("version") or "версия недоступна")}</p>'
              f'<p>Режим {h(mode["mode"])} · Правило {h(mode["version"])}</p></header>')
    anchors = [("summary", "Сводка и маршрут"), ("inputs", "Что поступило на вход"), ("assessment", "Оценка целиком"),
               ("review", "Сопоставление проверок"), ("data", "Исходные карточки")]
    if report:
        anchors += [("results", "Радар"), ("radar-basis", "Основания расчёта"), ("m8", "Отчёт участника")]
    nav = '<nav aria-label="Оглавление">' + "".join(link(key, label) for key, label in anchors) + "</nav>"
    last = f'<p>Последняя сохранённая стадия · {h(state["step"])}. {h(state.get("reason"))}</p>'
    if state.get("explanation"):
        last += _prose(state["explanation"])
    completed = next((case for case in reversed(route) if case["status"] == "closed"), None)
    if completed:
        last += f'<p>Последняя завершённая ситуация · {link(completed["ident"], completed["title"])}</p>'
    if state.get("preparation_reference"):
        last += f'<p>Номер подготовки · {h(state["preparation_reference"])}</p>'
    stop_refs = (("operation_id", "Операция"), ("operation_attempt", "Попытка"),
                 ("attempt_token", "Токен попытки"), ("turn_id", "Ход диалога"))
    refs = [f'{label} <code>{h(state[field])}</code>' for field, label in stop_refs if state.get(field) is not None]
    if refs:
        last += "<p>" + " · ".join(refs) + "</p>"
    if state.get("late_source_read"):
        last += "<p>Причина и граница событий сохранены при остановке. Часть источников прочитана позднее.</p>"
    table = ('<div class="scroll"><table><thead><tr><th>Ситуация</th><th>Состояние</th>'
             '<th>Действие сервера</th><th>Номер подготовки</th></tr></thead><tbody>'
             + "".join(summary_rows) + "</tbody></table></div>") if route else "<p>Маршрут пока не сохранён.</p>"
    comparison = "<ul>" + "".join(review_rows) + "</ul>" if review_rows else "<p>Сопоставимых проверок пока нет.</p>"
    service = "".join(_call_card(*call, connections, preparation_links.get(call[0]["id"], ())) for call in calls if call[0]["id"] not in shown_calls)
    case_refs = "".join(f'<li>{link(anchor("call", e["id"]), _call_caption(e, exchanges))}</li>'
                        for e, exchanges, _ in calls if e["id"] in shown_calls)
    data = service + (detail("Карточки вызовов по ситуациям", f"<ul>{case_refs}</ul>") if case_refs else "")
    data += detail("Сообщения по контрольной сумме", _raw_messages(snapshot))
    data += _event_log([e for e in snapshot["events"] if e["kind"] not in {"acquaintance", "profile_resolved", "as_input",
                                                                     "as_prepared", "as_candidate", "as_repair",
                                                                     "context_review_selection"}])
    data += detail("Операции подготовки", pre(snapshot["operations"]))
    data += detail("Факты выбора маршрута", pre(snapshot["route_decisions"]))
    sections = [
        ("summary", "Сводка и маршрут", last + table),
        ("inputs", "Что поступило на вход", detail("Исходный контекст", _documents_and_profile(snapshot, calls), opened=True)),
        ("assessment", "Оценка целиком", detail("Знакомство", _acquaintance(snapshot)) + "".join(case_rows)),
        ("review", "Сопоставление проверок", comparison),
        ("results", "Отчёт участника и радар", _result(snapshot, route)),
        ("data", "Исходные карточки", data),
    ]
    content = "".join(f'<section id="{ident}"><h2>{title}</h2>{body}</section>' for ident, title, body in sections)
    script_hash = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()
    csp = f"default-src 'none'; script-src 'sha256-{script_hash}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    return ('<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
            f'<title>Служебный отчёт 4К · {h(snapshot["run_no"])}</title><style>{_STYLE}</style></head>'
            f'<body><main>{header}{nav}{content}</main><script>{_SCRIPT}</script></body></html>').encode()
