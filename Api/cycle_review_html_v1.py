"""Version 1 of the standalone internal review. All captured content is escaped."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections import defaultdict
from html import escape

from Api.cycle_review_store import digest

VERSION = "1"
MISSING = "Исходный текст не сохранён."
ROLE = {
    "generator": "Генератор", "tester": "Tester", "challenger": "Challenger",
    "repair": "Генератор · исправление", "context_review": "Проверка соответствия контексту",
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
    "preparation_request": "Запрос подготовки и замороженные параметры",
    "dialogue_input": "Контекст хода диалога", "evaluation_input": "Вход оценивания",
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
svg{display:block;width:min(100%,320px);height:auto;margin:auto}figure ul{text-align:left}
.grid,.axis{stroke:#aabed0;fill:none}.point{fill:#174e83;stroke:white;stroke-width:1.5}.polygon{fill:#a8c9e380;stroke:#174e83;stroke-width:2}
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


def detail(title, body, *, ident=None, opened=False, css=None):
    attrs = (f' id="{h(ident)}"' if ident else "") + (" open" if opened else "")
    attrs += f' class="{h(css)}"' if css else ""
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
    for event in snapshot["events"]:
        scope = event["scope"]
        if event["kind"] == "request_prepared":
            prepared.append(event)
        elif scope.get("attempt_id"):
            associated[scope["attempt_id"]].append(event)
        elif event["kind"] == "model_validation":
            validations[(scope.get("operation_id"), scope.get("request_key"))].append(event["body"])
    return [(event, associated[event["id"]],
             validations[(event["scope"].get("operation_id"), event["scope"].get("request_key"))])
            for event in prepared]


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


def _call_caption(event, exchanges):
    scope = event["scope"]
    role = ROLE.get(scope["role"], scope["role"])
    result = next((item["body"] for item in exchanges if item["kind"] == "provider_result"), {})
    model = (result.get("provider") or {}).get("model") or result.get("model") or event["body"].get("model")
    status = result.get("status", "Ответ не зафиксирован")
    if status == "received":
        status = "Ответ получен"
    return f'{role} · попытка {scope.get("call_attempt") or 1} · {model or "модель не указана"} · {status}'


def _call_card(event, exchanges, validations, call_index):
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
    retry = call_index.get((scope.get("operation_id"), scope.get("retry_of"))) if scope.get("retry_of") else None
    relation = f'<p>{link(anchor("call", retry), "Предыдущая попытка")}</p>' if retry else ""
    metadata = {key: value for key, value in scope.items() if key != "messages"}
    if result:
        metadata["provider_result"] = {key: value for key, value in result["body"].items() if key != "response_content"}
    notes = pre(validations) if validations else "<p>См. решение и сохранённый результат обработки в соответствующем шаге.</p>"
    version = scope.get("candidate_checksum") or scope.get("case_version") or "Нет ссылки в записи"
    content = (f'<p class="meta">Запись {event["id"]} · {h(event["recorded_at"])} · Версия входа {h(version)}'
               f' · {link("inputs", "Что поступило на вход")}</p>{relation}'
               + detail("Что отправлено", sent_markup + built)
               + detail("Что вернулось дословно", original)
               + detail("Как обработано", notes + pre(metadata)))
    return detail(_call_caption(event, exchanges), content, ident=anchor("call", event["id"]))


def _event_log(events):
    return "".join(detail(EVENT[e["kind"]], pre(e["body"]), ident=anchor("event", e["id"]))
                   for e in events if e["kind"] in EVENT)


def _documents_and_profile(snapshot, calls):
    context = snapshot["context"]
    registration = snapshot["registration"]
    profile = context["profile"] or {}
    docs = "".join(detail(doc["name"], _prose(doc["text"]) +
        (f'<p class="meta">Граница текста · {h(doc["boundary"])}</p>' if doc.get("boundary") else ""))
        for doc in registration["documents"])
    if not docs:
        docs = "<p>Исходные документы не приложены. Доступны записи ввода в продукт.</p>"
    questionnaire = context["questionnaire"] or registration.get("binding")
    source_rows = [
        ("Анкета организации", questionnaire),
        ("Организация в профиле", profile.get("organization")),
        ("Должность и рабочие сведения участника", profile.get("participant")),
        ("Назначенная роль", profile.get("role")),
        ("Персонализированный профиль", profile.get("content_json")),
    ]
    blocks = "".join(detail(label, pre(value) if value else f"<p>{MISSING}</p>",
                            ident=anchor("source", label)) for label, value in source_rows)
    comparison = _provenance(snapshot, calls)
    scope = snapshot["cycle"] or {}
    manifest = scope.get("execution_manifest_json") or {}
    return (detail("Документы заказчика", docs, opened=True) + blocks + comparison +
            detail("Программа, контракты и версии источников", pre(manifest) if manifest else f"<p>{MISSING}</p>"))


def _provenance(snapshot, calls):
    profile = snapshot["context"]["profile"] or {}
    by_role = [(event, _verified_messages(exchanges)) for event, exchanges, _ in calls
               if event["scope"].get("role") in {"generator", "tester", "challenger"}]
    texts = snapshot["message_content"]

    def leaves(value, path=""):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from leaves(item, f"{path}/{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from leaves(item, f"{path}/{index}")
        elif isinstance(value, str) and len(value.strip()) >= 8:
            yield path, value

    sections = [
        ("Организация в профиле", (profile.get("organization") or {}).get("definition")),
        ("Должность и рабочие сведения участника", (profile.get("participant") or {}).get("professional")),
        ("Назначенная роль", (profile.get("role") or {}).get("definition")),
    ]
    rows = []
    for label, data in sections:
        if not data:
            continue
        for path, value in leaves(data):
            if len(value) > 12000:
                continue
            hits = []
            for event, refs in by_role:
                if refs is None:
                    continue
                scopes = event["scope"]
                encoded_value = json.dumps(value, ensure_ascii=False)[1:-1]
                for ref in refs:
                    text = texts.get(ref.get("content_sha256"))
                    if isinstance(text, str) and (value in text or encoded_value in text):
                        hits.append(link(anchor("call", event["id"]), f'{ROLE[scopes["role"]]} · {scopes.get("case_id", "")}'))
                        break
            matches = " · ".join(hits) if hits else "Дословное значение не найдено. Передачу установить нельзя."
            rows.append(f'<tr><td>{link(anchor("source", label), label)}<br>{h(path)}</td>'
                        f'<td>{_text(value)}</td><td>{matches}</td></tr>')
    if not rows:
        return ""
    return detail("Связи полей с сообщениями", '<p>Переходы ведут к попыткам, где найдено то же значение '
                  'в подтверждённом запросе. Ссылки преобразований и отбора доступны во входах подготовки AS и маршруте.</p>'
                  '<div class="scroll"><table><thead><tr><th>Источник</th><th>Значение</th><th>Подтверждённое сообщение</th>'
                  '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div>")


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
                               "".join(rows) + detail("Полная запись", pre(item)), opened=item is confirmations[-1]))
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


def _dialogue(situation):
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
    audiences = situation["audiences"] or {}
    for turn in situation["turns"]:
        ident = str(turn["turn_id"])
        recipients = audiences.get(ident, [])
        if turn["speaker_type"] == "character" and recipients and "assessee" not in recipients:
            continue
        author = authors.get(turn["speaker_id"], turn["speaker_id"])
        recipient = " · " + ", ".join(authors.get(key, key) for key in recipients) if recipients else ""
        visible.append((turn["sequence_no"], f'<div class="reading" id="{anchor("turn", ident)}">'
                        f'<p><strong>{h(author)}</strong>{h(recipient)}</p>{_prose(turn["content_text"])}</div>'))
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
    return (f'<p class="meta">Открыта {h(situation["presented_at"])} · AS {h(situation["assessment_situation_id"])}</p>'
            f'{opening_markup}' + "".join(row[1] for row in sorted(visible)) +
            detail("Сохранённая карточка участника", pre(payload)))


def _checks(tested):
    found = defaultdict(dict)
    for role, checks in (tested.get("independent_checks") or {}).items():
        for check in checks:
            found[check.get("check_id")][role] = check
    return found


def _review_results(tested):
    parts = []
    for check_id, results in _checks(tested).items():
        roles = []
        for role, check in results.items():
            findings = check.get("findings") or []
            basis = check.get("basis") or check.get("requirement_ref")
            body = f'<p><strong>Заключение</strong> {h(check.get("status"))}</p>'
            if check.get("reason") or check.get("explanation"):
                body += f'<p><strong>Объяснение</strong></p>{_text(check.get("reason") or check.get("explanation"))}'
            body += ("<p><strong>Основание</strong></p>" + pre(basis or findings) if basis or findings
                     else "<p>Основание отсутствует в обработанной записи.</p>")
            if check.get("protocol_errors"):
                body += pre(check["protocol_errors"])
            roles.append(f'<div class="card"><strong>{h(ROLE.get(role, role))}</strong>{body}</div>')
        parts.append(detail(check_id or "Проверка без идентификатора",
                            '<div class="cols">' + "".join(roles) + "</div>"))
    return "".join(parts)


def _request_payloads(snapshot, exchanges):
    refs = _verified_messages(exchanges) or []
    for ref in refs:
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


def _review_source(check, payloads):
    check_id = check.get("check_id")
    raw_findings = check.get("findings")
    findings = [item for item in raw_findings if isinstance(item, dict)] if isinstance(raw_findings, list) else []
    path_fields = [check.get("evidence_paths"), *(item.get("paths") for item in findings)]
    paths = dict.fromkeys(path for field in path_fields if isinstance(field, list)
                         for path in field if isinstance(path, str))
    rows = []
    for payload in payloads:
        plan = payload.get("applicability_plan")
        definitions = plan.get("required_checks") if isinstance(plan, dict) else None
        for definition in definitions if isinstance(definitions, list) else []:
            if isinstance(definition, dict) and definition.get("check_id") == check_id:
                label = definition.get("requirement") or definition.get("statement") or definition.get("name")
                rows.append(detail("Фактическое задание рецензенту", _prose(label) if label else pre(definition)))
        for path in paths:
            value = _pointer(payload, path)
            if value is not None:
                rows.append(detail(path, _prose(value) if isinstance(value, str) else pre(value)))
    return "".join(rows) or "<p>Ссылка на точный фрагмент входа отсутствует или не разрешается.</p>"


def _raw_reviews(snapshot, calls):
    roles = []
    for event, exchanges, _ in calls:
        role = event["scope"]["role"]
        if role not in {"tester", "challenger", "repair", "generator", "context_review"}:
            continue
        _, result = _receipts(exchanges)
        content = (result["body"].get("response_content") if result else None)
        note = None
        try:
            payload = json.loads(content) if content is not None else None
        except json.JSONDecodeError:
            note = "Ответ не разобран"
            payload = None
        responses = []
        payloads = list(_request_payloads(snapshot, exchanges))
        if isinstance(payload, dict) and isinstance(payload.get("checks"), list):
            for check in payload["checks"]:
                if not isinstance(check, dict):
                    continue
                basis = check.get("findings") or check.get("requirement_ref") or check.get("basis")
                responses.append(f'<div class="reading"><strong>{h(check.get("check_id"))} · Заключение</strong> '
                                 f'{h(check.get("status"))}<p><strong>Объяснение</strong></p>'
                                 f'{_text(check.get("reason") or check.get("explanation") or "Объяснение отсутствует.")}'
                                 f'<p><strong>Основание</strong></p>{pre(basis) if basis else "<p>Основание отсутствует.</p>"}'
                                 f'{_review_source(check, payloads)}</div>')
        body = ("".join(responses) if responses else
                (pre(content) if note and content is not None else "<p>См. точные сообщения в исходнике вызова.</p>"))
        roles.append(detail(_call_caption(event, exchanges) + (f" · {note}" if note else ""),
                            f'<p>{link(anchor("call", event["id"]), "Открыть исходник вызова")}</p>{body}'))
    return "".join(roles)


def _preparation(snapshot, case, calls):
    traces = case.get("traces") or []
    situation = case.get("situation")
    accepted_trace = (situation or {}).get("preparation")
    rows = []
    for trace_event in traces:
        trace = trace_event["body"]
        decision = trace.get("admission_decision") or {}
        repair = trace.get("repair") or {}
        standard = decision.get("standard") or {}
        actual = decision.get("actual") or {}
        result = (f'<p>Штатный вердикт <strong>{h(standard.get("review_status"))}</strong> · '
                  f'Действие сервера <strong>{h(actual.get("reason"))}</strong></p>'
                  f'<p>Проверенная версия · {h(trace.get("candidate_checksum"))}</p>')
        result += detail("Применённое правило и самостоятельные проверки", pre(decision))
        if repair:
            result += _review_results(repair.get("original_tester") or {})
            result += detail(f'Исправление · {repair.get("outcome", "")}', pre({
                "original_candidate_checksum": repair.get("original_candidate_checksum"),
                "outcome": repair.get("outcome"), "calls": (repair.get("repair_generation_operation") or {}).get("calls"),
            }))
            if repair.get("original_candidate_as"):
                result += detail("Исходная версия ситуации", pre(repair["original_candidate_as"]))
        result += _review_results(trace.get("tester") or {})
        if trace.get("candidate_as"):
            result += detail("Собранный текст ситуации", pre(trace["candidate_as"]))
        rows.append(detail(f'Операция подготовки · попытка {trace_event["scope"].get("operation_attempt") or 1}',
                           result, opened=True))
    if not rows and accepted_trace:
        rows.append(detail("Сохранённая запись подготовки", pre(accepted_trace), opened=True))
    if accepted_trace and situation.get("presented_at"):
        rows.append(f'<p>Предъявление · {h(situation["assessment_situation_id"])} · {h(situation["presented_at"])} '
                    f'· {h(accepted_trace.get("candidate_checksum"))}</p>')
    rows.append(_raw_reviews(snapshot, calls))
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
        skill_id = skill["skill_id"]
        target = anchor("skill", skill_id)
        value = _score(skill)
        points.append(f'<line class="axis" x1="132" y1="130" x2="{x:.2f}" y2="{y:.2f}"/>')
        points.append(f'<a href="#{target}" aria-label="{h(skill["skill_name"])}">'
                      f'<text x="{label_x:.2f}" y="{label_y + 4:.2f}" text-anchor="middle">{index + 1}</text></a>')
        if value is not None:
            dot_x, dot_y = position(float(value) * 30)
            numeric.append((dot_x, dot_y, target, str(value)))
        labels.append(f'<li>{link(target, skill["skill_name"])} · {h(value if value is not None else "Нет показателя")}</li>')
    rings = "".join(f'<circle class="grid" cx="132" cy="130" r="{level * 30}"/>' for level in range(1, 4))
    polygon = ""
    if len(numeric) == len(skills) and len(numeric) > 2:
        joined = " ".join(f"{x:.2f},{y:.2f}" for x, y, _, _ in numeric)
        polygon = f'<polygon class="polygon" points="{joined}"/>'
    dots = "".join(f'<a href="#{target}"><title>{h(value)} из 3</title>'
                   f'<circle class="point" cx="{x:.2f}" cy="{y:.2f}" r="5.5"/></a>'
                   for x, y, target, value in numeric)
    title = competency["competency_name"]
    return (f'<figure><figcaption><strong>{h(title)}</strong></figcaption>'
            f'<svg viewBox="0 0 264 260" role="img" aria-label="{h(title)}. Шкала от 0 до 3">'
            f'{rings}{"".join(points)}{polygon}{dots}</svg><ol>{"".join(labels)}</ol></figure>')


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
        reasons = "".join(f'<li>{h(reason.get("message"))}</li>' for reason in presentation.get("reasons") or [])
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
                ident=anchor("ia", item["ia_id"])) for item in evidence)
            indicators.append(detail(f"{indicator_id} · {outcome}",
                (detail("Решение о вкладе", pre(decision)) if decision else "") + evidence_cards))
        foundations.append(detail(f'{skill["skill_name"]} · {score}', f"<ul>{reasons}</ul>" + "".join(indicators),
                                  ident=anchor("skill", skill_id)))
    descriptive = c67.get("descriptive") or {}
    summary = "".join(_material(item) for item in descriptive.get("summary", []))
    revision = f'<p>Отчёт M8 {h(report["id"])} · Ревизия результата {h(report["results_revision_id"])}</p>'
    return (revision + '<div class="radars">' + chart + "</div>" +
            detail("Основания расчёта", detail("Правило агрегации и охват", pre({
                "algorithm": c56.get("algorithm"), "coverage": c56.get("coverage"),
                "calculation_ref": c56.get("calculation_ref"),
            })) + "".join(foundations), ident="radar-basis")
            + detail("Сохранённый отчёт участника", summary + detail("Полный сохранённый результат", pre(c67)), ident="m8"))


def render(snapshot, *, version):
    calls = _model_calls(snapshot)
    call_index = {(event["scope"].get("operation_id"), event["scope"].get("request_key")): event["id"]
                  for event, _, _ in calls}
    route = _route(snapshot)
    summary_rows = []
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
        original += "".join(_call_card(*call, call_index) for call in case_calls)
        if situation:
            original += detail("Порядок событий и правила выполнения", pre(situation["events"]) + pre(situation["decisions"]))
        case_rows.append(detail(f"{label} · {status}",
            detail("Ситуация и диалог", _dialogue(situation), opened=True)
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
    completed = next((case for case in reversed(route) if case["status"] == "closed"), None)
    if completed:
        last += f'<p>Последняя завершённая ситуация · {link(completed["ident"], completed["title"])}</p>'
    if state.get("preparation_reference"):
        last += f'<p>Номер подготовки · {h(state["preparation_reference"])}</p>'
    table = ('<div class="scroll"><table><thead><tr><th>Ситуация</th><th>Состояние</th>'
             '<th>Действие сервера</th><th>Номер подготовки</th></tr></thead><tbody>'
             + "".join(summary_rows) + "</tbody></table></div>") if route else "<p>Маршрут пока не сохранён.</p>"
    comparison = "".join(f'<p>{link(case["ident"], case["title"])}</p>'
                         + _review_results(case["traces"][-1]["body"].get("tester") or {})
                         for case in route if case["traces"]) or "<p>Сопоставимых проверок пока нет.</p>"
    service = "".join(_call_card(*call, call_index) for call in calls if call[0]["id"] not in shown_calls)
    case_refs = "".join(f'<li>{link(anchor("call", e["id"]), _call_caption(e, exchanges))}</li>'
                        for e, exchanges, _ in calls if e["id"] in shown_calls)
    data = service + (detail("Карточки вызовов по ситуациям", f"<ul>{case_refs}</ul>") if case_refs else "")
    data += detail("Сообщения по контрольной сумме", _raw_messages(snapshot))
    data += _event_log([e for e in snapshot["events"] if e["kind"] not in {"acquaintance", "profile_resolved", "as_input",
                                                                     "as_prepared", "as_candidate", "as_repair"}])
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
