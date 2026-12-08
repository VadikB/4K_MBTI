"""Plan v1.2 turn effects without allowing the gateway to write facts or state."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re

from Api.m5_addressed_scenario import SemanticTurnError, Transfer, _character_text, _fragment_bounds, _ids, _unique_start
from Api.m5_battery_contract import FACILITATOR, material_links, uri_tokens
from Api.m5_rule_engine import CharacterReply, Decision, RuleOutcome, evaluate_rule


_LINK_MARKER = re.compile(r"[a-z][a-z0-9+.-]*://|\bwww\.", re.I)
_OPENING_LINK_MARKER = re.compile(_LINK_MARKER.pattern + r"|\bm5-material:/", re.I)
_VERSION_TOKEN = re.compile(r"\w+(?:[.-]+\w+)*")
_VERSION_LABEL = re.compile(
    rf"\b(?:верси|редакци)(?:я|ю|и|е|ей)\b(?:[ \t]*(?P<separator>[:№#])[ \t]*|[ \t]+)"
    rf"(?P<quote>[«\"“])?(?P<version>{_VERSION_TOKEN.pattern})",
    re.IGNORECASE,
)
_INLINE_VERSION = re.compile(r"(?:v(?:er)?|rev|ред)[._-]?\d\w*(?:[.-]+\w+)*", re.IGNORECASE)
_AUDIENCE_FRAGMENT_INSTRUCTION = (
    " В details.fragments укажи дословно весь текст, адресованный указанным получателям, включая все вопросы,"
    " условия и сроки до следующего обращения. Не ограничивай цитату именем или приветствием."
    " Для длинного фрагмента можно указать точные начало в text и конец в end_text."
    " Если адресаты меняются, выдели отдельные непересекающиеся фрагменты."
)
_AUDIENCE_RETRY_INSTRUCTION = (
    " Ответь компактно, чтобы весь JSON поместился в лимит. Basis — одна короткая фраза."
    " Для длинного фрагмента укажи короткую уникальную дословную цитату его начала в text"
    " и короткую уникальную цитату самого конца в end_text. Включи обращение, последний символ,"
    " все адресованные вопросы и условия между границами. При сомнении верни UNKNOWN."
)
_AUDIENCE_CLARIFICATION = (
    "Не удалось определить, кому адресован вопрос. Отправьте его отдельным сообщением и начните с имени адресата."
)
_CONTROL_INSTRUCTION = (
    "Определи намерение автора текущего message. FINAL означает окончательную подачу в этой сцене,"
    " STOP — отказ продолжать участие. Учитывай смысл целой реплики, включая вопрос внутри ясного финала."
    " Указание будущего действия в итоговой рекомендации совместимо с финалом."
    " Рабочий вопрос, предложение в ожидании ответа, адресное поручение или передача сведений"
    " для дальнейшей работы означают CONTINUE, даже если на вопрос пока нельзя ответить."
    " Не решай здесь, применимо ли правило реакции, выполнена ли работа или известны ли факты."
    " UNKNOWN уместен только если существенно неясно само намерение завершить."
    " В basis кратко укажи фрагмент текущей реплики, на котором основан выбор."
)
_HSPACE = r"[^\S\r\n]"
_NUMBERED_ADDRESS = re.compile(r" +(?:№ *)?(?=\d+$)")
_ADDRESS_START = rf"(?:^|(?<=[.!?…;\r\n])|(?P<after_quote>(?<=[»“”\"]))){_HSPACE}*"
_PUBLIC_ADDRESS = rf"всем|коллеги|в{_HSPACE}+общий{_HSPACE}+чат"
_ADDRESS_PUNCTUATION = ",:!—–-"
_ADDRESS_DELIMITER = rf"{_HSPACE}*[,:!—–]|{_HSPACE}+-{_HSPACE}+"
_CHANNEL_NAME = rf"[\w-]+(?:{_HSPACE}+[\w-]+){{0,2}}?"
_CHANNEL_START = rf"(?:{_ADDRESS_START}|(?P<after_comma>(?<=,)){_HSPACE}*(?=лично{_HSPACE}))"
_CHANNEL_HEADING = re.compile(
    rf"{_CHANNEL_START}(?P<channel>лично(?:{_HSPACE}+для)?{_HSPACE}+(?P<private_name>{_CHANNEL_NAME})"
    rf"|для{_HSPACE}+(?P<for_name>{_CHANNEL_NAME})(?P<for_private>{_HSPACE}+лично)?"
    rf"|(?P<suffix_name>{_CHANNEL_NAME}){_HSPACE}+лично|(?P<public>{_PUBLIC_ADDRESS})(?!{_HSPACE}*[\r\n]))"
    rf"(?={_HSPACE}*(?:\.|(?P<line_break>[\r\n]))|{_ADDRESS_DELIMITER})",
    re.IGNORECASE,
)
_QUOTED_TEXT = re.compile(r'«[^»]*(?:»|$)|„[^“”]*(?:[“”]|$)|“[^”]*(?:”|$)|"[^"]*(?:"|$)')
_PRIVATE_ADDRESS_MARKER = re.compile(
    rf"[^\r\n,:!—–]+?(?:{_ADDRESS_DELIMITER}){_HSPACE}*"
    rf"(?:только{_HSPACE}+для{_HSPACE}+(?:тебя|вас)|(?:сообщаю|говорю|передаю){_HSPACE}+лично|лично{_HSPACE}+(?:тебе|вам))\b",
    re.IGNORECASE,
)


def scenario_contract(payload: dict) -> dict | None:
    return (payload.get("runtime_rules") or {}).get("battery_scenario")


def supports_compact_audience(payload: dict) -> bool:
    return payload.get("case_id") in {"CASE.SPEC.03", "CASE.SPEC.06"} and bool(scenario_contract(payload))


def is_character_response_label(design: dict | None, material_id: str | None, speaker_id: str | None) -> bool:
    return bool(design and isinstance(speaker_id, str) and material_id == f"CHARACTER.{speaker_id}"
                and (speaker_id == FACILITATOR or speaker_id in design["roles"]))


def delivery_content(material_id: str, material: dict) -> dict:
    return {"material_id": material_id, "title": material["Название"], "text": material["Текст"]}


def material_recipients(state: dict, material_id: str) -> set[str]:
    audiences = state.get("student_material_audiences", {})
    default = ("assessee",) if material_id in state["disclosed_materials"] else ()
    return set(audiences.get(material_id, default))


def _student_audience(fragments: object) -> object:
    if not isinstance(fragments, list):
        return fragments
    # The participant is the sender, so only character recipients belong in the routing plan.
    return [
        {**fragment, "recipient_ids": [key for key in fragment["recipient_ids"] if key != "assessee"]}
        if isinstance(fragment, dict) and isinstance(fragment.get("recipient_ids"), list) else fragment
        for fragment in fragments
    ]


@dataclass(frozen=True)
class Reply:
    speaker: str
    recipients: tuple[str, ...]
    rule_ids: tuple[str, ...]
    response: CharacterReply
    occurred_rule_ids: tuple[str, ...] | None = None
    opened_material: dict | None = None
    opportunity_ids: tuple[str, ...] = ()


@dataclass
class BatteryTurn:
    decisions: dict[str, tuple[dict, Decision]] = field(default_factory=dict)
    replies: list[Reply] = field(default_factory=list)
    deliveries: list[dict] = field(default_factory=list)
    transfers: list[tuple[str, Transfer]] = field(default_factory=list)
    link_deliveries: dict[str, dict] = field(default_factory=dict)
    fragments: list[dict] = field(default_factory=list)
    ending: str | None = None
    ending_after_replies: bool = False


def _private_history(state: dict, speaker: str, current_turn: str, *, shared_with: set[str] | None = None) -> list[dict]:
    audiences = state.get("battery_audiences", {})
    fragments = state.get("battery_fragments", {})
    readers = {speaker, *(shared_with or ())}
    history = []
    for item in state["dialogue_history"]:
        turn_id = item["turn_id"]
        if turn_id == current_turn:
            continue
        if item["speaker_type"] == "assessee":
            visible = [fragment for fragment in fragments.get(turn_id, ())
                       if readers.issubset(fragment["recipient_ids"])]
            content = _character_text(item["content_text"], visible, speaker)
            if content:
                history.append({**item, "content_text": content})
        elif readers.issubset({item["speaker_id"], *audiences.get(turn_id, ())}):
            history.append(item)
    return history


def _address_name(label: str) -> str:
    return _NUMBERED_ADDRESS.sub(" ", " ".join(label.casefold().split()))


def _audience_response_truncated(route: Decision) -> bool:
    return (route.outcome == RuleOutcome.ERROR
            and (route.ai_trace or {}).get("provider", {}).get("finish_reason") == "length")


def _unquoted_headings(heading: re.Pattern, text: str) -> list[re.Match]:
    quoted = [match.span() for match in _QUOTED_TEXT.finditer(text)]
    quote_ends = {end for _, end in quoted}
    return [match for match in heading.finditer(text)
            if all(not start <= match.start() < end for start, end in quoted)
            and (match["after_quote"] is None or match.start() in quote_ends)]


def _explicit_addresses(text: str, names: dict[str, set[str]]) -> list[tuple[int, int, set[str] | None]]:
    owners: dict[str, set[str]] = {}
    for role, labels in names.items():
        for label in labels:
            owners.setdefault(label, set()).add(role)
    labels = sorted((label for label in owners if len(owners[label]) == 1), key=lambda label: (-len(label), label))
    variants = []
    for label in labels:
        numbered, _, number = label.rpartition(" ")
        if numbered and number.isdecimal():
            prefix = f"{_HSPACE}+".join(re.escape(word) for word in numbered.split())
            variants.append(rf"{prefix}{_HSPACE}+(?:№{_HSPACE}*)?{re.escape(number)}")
        else:
            variants.append(f"{_HSPACE}+".join(re.escape(word) for word in label.split()))
    if not variants:
        return []
    name = rf"(?:{'|'.join(variants)})(?!\w)"
    joined = rf"{name}(?:(?:{_HSPACE}*,{_HSPACE}*|{_HSPACE}+и{_HSPACE}+){name})*"
    heading = re.compile(
        rf"{_ADDRESS_START}(?P<address>{joined}|(?P<public>{_PUBLIC_ADDRESS}))(?={_ADDRESS_DELIMITER})",
        re.IGNORECASE,
    )
    starts = []
    for match in _unquoted_headings(heading, text):
        if match["public"]:
            starts.append((match.start("address"), None))
            continue
        found = [owners.get(_address_name(label), set()) for label in re.findall(name, match["address"], re.I)]
        if all(found):
            starts.append((match.start("address"), set().union(*found)))
    return [(start, end, recipients) for (start, recipients), (end, _) in zip(starts, [*starts[1:], (len(text), None)])]


def _private_aliases(names: dict[str, set[str]]) -> dict[str, set[str]]:
    aliases: dict[str, set[str]] = {}
    for role, labels in names.items():
        for label in labels:
            label = label.replace("ё", "е")
            variants = {label}
            if re.fullmatch(r"[а-я]+", label):
                stem = label[:-1]
                if label.endswith("а"):
                    genitive = "и" if stem.endswith(tuple("гкхжчшщ")) else "ы"
                    variants.update((stem + "е", stem + genitive))
                elif label.endswith("я"):
                    variants.update((stem + "и", stem + "е"))
                elif label.endswith("й"):
                    variants.update((stem + "ю", stem + "я"))
                elif label[-1] in "бвгджзклмнпрстфхцчшщ":
                    variants.update((label + "у", label + "а"))
            for variant in variants:
                aliases.setdefault(variant, set()).add(role)
    return aliases


def _private_channel_fragments(text: str, names: dict[str, set[str]],
                               addresses: list[tuple[int, int, set[str] | None]],
                               proposed: list[dict], *, candidate_names: dict[str, set[str]] | None = None,
                               for_routing_hint: bool = False) -> list[dict]:
    matches = _unquoted_headings(_CHANNEL_HEADING, text)
    if not any(not match["public"] for match in matches):
        return []

    aliases = _private_aliases(names)
    candidates = _private_aliases(candidate_names) if candidate_names is not None else {}

    by_start = {}
    for item in proposed:
        # Compare the first substantive character without changing the saved source offsets.
        excerpt = text[item["start"]:item["end"]]
        by_start[item["end"] - len(excerpt.lstrip())] = item

    headings = []
    for match in matches:
        start = match.start("channel")
        if match["public"]:
            headings.append((start, None, None))
            continue
        if match["after_comma"] is not None and any(
            recipients and left < start < right and (marker := _PRIVATE_ADDRESS_MARKER.match(text, left, right))
            and start < marker.end() for left, right, recipients in addresses
        ):
            # A private pronoun directly after a vocative belongs to the existing address.
            continue
        name = match["private_name"] or match["for_name"] or match["suffix_name"]
        label = _address_name(name).replace("ё", "е")
        exact_owners = aliases.get(label)
        owners = exact_owners or candidates.get(label, set())
        # An explicit private heading bounds visibility even when its recipient is unresolved.
        if owners or match["private_name"] or match["for_private"] or match["suffix_name"]:
            confirmed = None
            needs_confirmation = (not exact_owners or text[match.end("channel"):].lstrip().startswith(",")
                                  or any(match[key] is not None for key in ("after_quote", "after_comma", "line_break")))
            if not for_routing_hint and needs_confirmation:
                confirmed = by_start.get(start)
                if (confirmed is None or len(owners) != 1 or set(confirmed["recipient_ids"]) != owners
                        or not re.search(r"\w", text[match.end("channel"):confirmed["end"]])):
                    confirmed = None
                    owners = set()
            headings.append((confirmed["start"] if confirmed else start, owners, confirmed))

    quoted = [match.span() for match in _QUOTED_TEXT.finditer(text)]
    fragments = []
    for (start, owners, confirmed), end in zip(headings, [*(start for start, _, _ in headings[1:]), len(text)]):
        if owners is None:
            continue
        for boundary, limit, recipients in addresses:
            if not start < boundary < end or not recipients or recipients == owners:
                continue
            item = by_start.get(boundary)
            verified_switch = (item is not None and item["end"] <= min(end, limit)
                               and set(item["recipient_ids"]) == recipients)
            explicit_switch = _PRIVATE_ADDRESS_MARKER.match(text, boundary, limit)
            proposed_switch = item is not None and not owners.issuperset(item["recipient_ids"])
            if verified_switch or explicit_switch or proposed_switch or not proposed:
                if not verified_switch:
                    fragments.append({"start": boundary, "end": min(limit, end), "recipient_ids": []})
                end = boundary
                break
        disputed = min((boundary for boundary, item in by_start.items()
                        if start < boundary < end and owners.isdisjoint(item["recipient_ids"])
                        and all(not left <= boundary < right for left, right in quoted)), default=end)
        if disputed < end:
            # A separate, conflicting model span is a reason to withhold, not a grant to either role.
            fragments.append({"start": disputed, "end": end, "recipient_ids": []})
            end = disputed
        if confirmed is not None:
            if confirmed["end"] <= end:
                if text[confirmed["end"]:end].strip():
                    fragments.append({"start": confirmed["end"], "end": end, "recipient_ids": []})
                fragments.append(confirmed)
                continue
            owners = set()
        end = start + len(text[start:end].rstrip())
        fragments.append({"start": start, "end": end, "recipient_ids": sorted(owners) if len(owners) == 1 else []})
    return fragments


def _candidate_address_labels(names: dict[str, set[str]]) -> dict[str, set[str]]:
    # A shorter role label can help interpret an address, but cannot independently grant visibility.
    return {
        role: labels | {label.split()[0] for label in labels if " " in label and label.split()[0].isalpha()}
        for role, labels in names.items()
    }


def _audience_routing_context(text: str, names: dict[str, set[str]], roles: dict) -> dict:
    addresses = _explicit_addresses(text, names)
    allowed = sorted(roles)
    candidates = {
        start: (end, sorted(recipients), "private" if _PRIVATE_ADDRESS_MARKER.match(text, start, end) else "addressed")
        for start, end, recipients in addresses if recipients is not None
    }
    for heading in _unquoted_headings(_CHANNEL_HEADING, text):
        if heading["public"]:
            candidates[heading.start("channel")] = len(text), allowed, "public"
    for item in _private_channel_fragments(text, names, addresses, [], for_routing_hint=True):
        if item["recipient_ids"] or item["start"] not in candidates:
            candidates[item["start"]] = item["end"], item["recipient_ids"], "private"
    fragments = []
    starts = sorted(candidates)
    for start, next_start in zip(starts, [*starts[1:], len(text)]):
        end, recipients, channel = candidates[start]
        excerpt = text[start:min(end, next_start)].rstrip()
        if excerpt:
            fragments.append({"start": start, "end": start + len(excerpt), "text": excerpt,
                              "recipient_ids": recipients, "channel": channel})
    return {
        "allowed_recipient_ids": allowed,
        "public_role_labels": {key: roles[key]["public_label"] for key in allowed},
        "explicit_fragment_candidates": fragments,
        "interpretation": (
            "Сверь дословные фрагменты с message, именами и публичными обозначениями доступных ролей. "
            "Различай адресата вопроса, упомянутого человека и читателей явно общего канала. "
            "Отдельная личная помета ограничивает видимость. Просьба передать или ответить позднее не меняет "
            "круг читателей текущего фрагмента. Не расширяй аудиторию при сомнении. "
            "Кандидаты не заменяют проверку содержания и границ. При неясном адресате верни UNKNOWN."
        ),
    }


def _complete_addressed_fragments(fragments: list[dict], text: str, names: dict[str, set[str]],
                                  addresses: list[tuple[int, int, set[str] | None]], decide) -> tuple[list[dict], bool]:
    quotes = [{"text": text[item["start"]:item["end"]], "recipient_ids": item["recipient_ids"]} for item in fragments]
    clipped = {}
    for index, (item, quote) in enumerate(zip(fragments, quotes)):
        name = quote["text"].rstrip(" \t" + _ADDRESS_PUNCTUATION)
        owners = [role for role, labels in names.items() if _address_name(name) in labels]
        if len(owners) != 1 or item["recipient_ids"] != owners:
            continue
        end_limit = fragments[index + 1]["start"] if index + 1 < len(fragments) else len(text)
        tail = text[item["start"] + len(name):end_limit].lstrip(" \t")
        if tail and tail[0] in _ADDRESS_PUNCTUATION and tail[1:].strip():
            wanted = set(owners)
            next_address = next((start for start, _, recipients in addresses if start >= item["end"] and recipients != wanted),
                                end_limit)
            clipped[item["start"]] = index, min(end_limit, next_address)
    if not clipped:
        return fragments, False

    # A salutation is not an actionable question. Keep other verified fragments if repair fails.
    safe = [item for item in fragments if item["start"] not in clipped]

    completion = decide("SCENARIO_AUDIENCE_COMPLETION", {
        "audience_completion": [quotes[index] for index, _ in clipped.values()],
        "verified_fragments": quotes,
        "instruction": "Уточни только границы указанных обращений. Для каждого сохрани исходное начало и адресата."
                       " Включи все адресованные ему вопросы, условия и сроки дословно. Остановись перед любым"
                       " обращением к другому адресату, даже если его нет в разметке. При сомнении верни UNKNOWN."
                       " Для MATCH верни в details.fragments только уточняемые фрагменты."
                       + _AUDIENCE_FRAGMENT_INSTRUCTION,
    }, shape={"MATCH": {"required": ["fragments"]}}, allow_error=True)
    if (completion.code, completion.outcome) != ("MATCH", RuleOutcome.TRUE):
        return safe, True
    completed = _fragment_bounds((completion.details or {}).get("fragments"), text, set(names))
    if len(completed) != len(clipped):
        return safe, True
    result = fragments.copy()
    for item in completed:
        if item["start"] not in clipped:
            return safe, True
        index, end_limit = clipped[item["start"]]
        original = fragments[index]
        if (original["recipient_ids"] != item["recipient_ids"] or not original["end"] < item["end"] <= end_limit
                or not re.search(r"\w", text[original["end"]:item["end"]])):
            return safe, True
        result[index] = item
    return result, False


def _restrict_quote(fragments: list[dict], text: str, quote: str, recipients: list[str],
                    *, start: int | None = None) -> list[dict] | None:
    start = _unique_start(text, quote) if start is None else start
    end = start + len(quote)
    for index, fragment in enumerate(fragments):
        if (fragment["start"] <= start < end <= fragment["end"]
                and set(recipients) <= set(fragment["recipient_ids"])):
            parts = [
                {**fragment, "end": start},
                {"start": start, "end": end, "recipient_ids": recipients},
                {**fragment, "start": end},
            ]
            return [*fragments[:index], *(part for part in parts if part["start"] < part["end"]), *fragments[index + 1:]]
    return None


def _version_mentions(text: str, uris: list[tuple[int, str]], delivered_version: str) -> list[tuple[int, str]]:
    mentions = {(match.start(), match.group()) for match in _VERSION_TOKEN.finditer(text)
                if _INLINE_VERSION.fullmatch(match.group())}
    for match in _VERSION_LABEL.finditer(text):
        value = match["version"]
        # A plain Cyrillic word after «версия» may be prose rather than an identifier.
        if (value == delivered_version or match["separator"] or match["quote"] or value.isascii()
                or any(char.isdecimal() or char in ".-_" for char in value)):
            mentions.add((match.start("version"), value))
    return [(start, version) for start, version in sorted(mentions)
            if not any(offset <= start < offset + len(uri) for offset, uri in uris)]


def _addressed_tokens(tokens: list[tuple[int, str, str | None]], fragments: list[dict],
                      speaker: str) -> list[str | None]:
    visible = [fragment for fragment in fragments if speaker in fragment["recipient_ids"]]
    addressed = []
    for start, token, identity in tokens:
        end = start + len(token)
        if any(fragment["start"] <= start and end <= fragment["end"] for fragment in visible):
            addressed.append(identity)
        elif any(fragment["start"] < end and start < fragment["end"] for fragment in visible):
            addressed.append(None)  # A cut token is ambiguous without exposing its hidden part.
    return addressed


def _opening_quote_matches(reply: str, quote: str | None, link: str, question_links: list[str | None],
                           question_versions: list[str | None], *, allow_plain: bool) -> bool:
    if not quote:
        return False
    start = _unique_start(reply, quote)
    if start < 0:
        return False
    end = start + len(quote)
    for token in _VERSION_TOKEN.finditer(reply):
        if token.end() <= start or end <= token.start():
            continue
        if token.start() < start or end < token.end():
            return False
    links = material_links(reply)
    quoted_links = [(offset, token) for offset, token in links if offset < end and offset + len(token) > start]
    if any(token != link or offset < start or offset + len(token) > end for offset, token in quoted_links):
        return False
    version = link.rsplit("/", 1)[-1]
    raw_uris = uri_tokens(reply)
    reply_versions = _version_mentions(reply, raw_uris, version)
    quoted_versions = {value for offset, value in reply_versions if start <= offset and offset + len(value) <= end}
    if quoted_versions - {version}:
        return False
    accepted_links = dict(links)
    reply_uris = [(offset, accepted_links.get(offset, token)) for offset, token in raw_uris]
    unbound_reply_uris = [(offset, offset + len(token)) for offset, token in reply_uris
                         if accepted_links.get(offset) != link]
    unbound_reply_uris.extend(
        marker.span() for marker in _OPENING_LINK_MARKER.finditer(reply)
        if not any(offset <= marker.start() < offset + len(token) for offset, token in reply_uris)
    )
    if any(offset < end and start < uri_end for offset, uri_end in unbound_reply_uris):
        return False
    conflicting_reference = (
        any(token != link for token in question_links) or any(value != version for value in question_versions)
        or bool(unbound_reply_uris) or any(value != version for _, value in reply_versions)
    )
    if conflicting_reference and not (quoted_links or version in quoted_versions):
        return False
    if not allow_plain:
        return bool(quoted_links) if links else all(token == link for token in question_links)
    return True


def plan_turn(payload: dict, state: dict, *, text: str, turn_id: str, semantic, character,
              compact_audience: bool = False) -> BatteryTurn:
    design = scenario_contract(payload)
    plan = BatteryTurn()
    student = design.get("student")
    roles = set(design["roles"])
    speakers = roles | {FACILITATOR} if student else roles or {FACILITATOR}
    cards = {row["character_id"]: row for row in payload["characters"]}
    disclosed = set(state["disclosed_materials"])
    documents = design["concrete_materials"]
    facts = design["concrete_facts"]
    public_documents = {key: documents[key] for key in disclosed if key in documents}
    material_source = design.get("material_source") or {}
    linked_material = design.get("linked_material")
    receipt_id = material_source.get("event_id")
    follow_up = material_source.get("opening_follow_up")
    opening_evidence = material_source.get("opening_reply_evidence")
    allow_plain = material_source.get("opening_plain_confirmation", False)
    context = {
        "material_ids_already_available": sorted(disclosed),
        "prior_turns": [item for item in state["dialogue_history"] if item["turn_id"] != turn_id],
        "roles": {key: {"name": cards[key]["closed_card"]["Имя"], "function": role["source"]}
                  for key, role in design["roles"].items()},
    }
    if student:
        context["prior_rule_occurrences"] = state.get("student_rule_occurrences", [])

    def decide(key, condition, *, input_text=text, codes=("MATCH", "NO_MATCH", "UNKNOWN"),
               true=("MATCH",), shape=None, allow_error=False, recipient_contexts=None, check_source=False,
               actual_replies=None, audience_routing=None):
        rule = {"rule_id": key, "version": design["ref"]["version"], "type": "semantic_decision",
                "condition": condition, "allowed_codes": list(codes), "true_codes": list(true), "details_by_code": shape or {}}
        rule_context = context
        rule_data = {"public_materials": public_documents}
        if recipient_contexts is not None:
            rule_context = {"roles": context["roles"], "recipient_contexts": recipient_contexts}
            rule_data = {"participant_sources": public_documents} if check_source else {}
        if actual_replies is not None:
            rule_data = {"actual_replies": actual_replies}
        if audience_routing is not None:
            rule_context = {**rule_context, "audience_routing": audience_routing}
        value = evaluate_rule(rule, state=rule_context, data=rule_data,
                              text=input_text, turn_id=turn_id, semantic_adapter=semantic)
        plan.decisions[key] = rule, value
        if value.outcome == RuleOutcome.ERROR and not allow_error:
            raise SemanticTurnError(value.code, plan.decisions)
        return value

    control = decide("SCENARIO_CONTROL", {"rule": design["control"]["question"], "finish": design["finish"],
                                          "instruction": _CONTROL_INSTRUCTION},
                     codes=("CONTINUE", "FINAL", "STOP", "UNKNOWN"), true=("CONTINUE",))
    if control.code in {"FINAL", "STOP"} and control.outcome == RuleOutcome.FALSE:
        plan.ending = control.code
        if not (student and roles and control.code == "FINAL"):
            return plan
    elif (control.code, control.outcome) != ("CONTINUE", RuleOutcome.TRUE):
        if control.code == "UNKNOWN":
            plan.replies.append(Reply(FACILITATOR, ("assessee",), ("SCENARIO_CONTROL",),
                                      CharacterReply("COMPLETED", design["control"]["clarification"], "scenario_contract")))
        return plan

    clarify = False
    if len(roles) > 1:
        names = {key: {_address_name(name) for name in (key, role["public_label"], context["roles"][key]["name"])
                       if name.strip()} for key, role in design["roles"].items()}
        addresses = _explicit_addresses(text, names)
        audience_rule = "SCENARIO_AUDIENCE"
        audience_condition = design["instructions"]["audience"] + _AUDIENCE_FRAGMENT_INSTRUCTION
        if student:
            audience_condition += (
                " Для фрагмента с явной пометой общего чата, например «Всем:», укажи всех собеседников общего чата."
                " Имя человека, которого просят ответить внутри такой реплики, сохраняет общий круг читателей."
                " Явная смена аудитории или просьба о личном сообщении ограничивает соответствующий фрагмент."
                " recipient_ids содержит только персонажей, которые получают обращение сейчас."
                " Не включай автора сообщения и тех, кому лишь просят отправить отдельный документ позднее."
                " При сомнении между общей и личной аудиторией верни UNKNOWN."
            )
        audience_shape = {"MATCH": {"required": ["fragments"]}}
        recovery = compact_audience
        candidate_names = _candidate_address_labels(names)
        if not recovery:
            routing = _audience_routing_context(text, candidate_names, design["roles"])
            route = decide(audience_rule, audience_condition, shape=audience_shape, allow_error=True,
                           audience_routing=routing)
            recovery = supports_compact_audience(payload) and _audience_response_truncated(route)
        if recovery:
            audience_rule = "SCENARIO_AUDIENCE_RETRY"
            retry_condition = audience_condition + _AUDIENCE_RETRY_INSTRUCTION
            if payload.get("case_id") == "CASE.SPEC.06":
                boundaries = []
                for start, end, recipients in addresses:
                    fragment = text[start:end].rstrip()
                    if recipients:
                        quote = {"text": fragment, "recipient_ids": sorted(recipients)}
                        if len(fragment) > 50:
                            for size in (8, 12, 16, 24):
                                head, tail = fragment[:size], fragment[-size:]
                                if _unique_start(text, head) >= 0 and _unique_start(text, tail) >= 0:
                                    quote.update(text=head, end_text=tail)
                                    break
                        boundaries.append(quote)
                if boundaries:
                    retry_condition = (
                        "Границы явных обращений в исходном сообщении: "
                        + json.dumps(boundaries, ensure_ascii=False, separators=(",", ":"))
                        + ". Сверь с сообщением и паспортом. Для MATCH скопируй проверенные границы "
                        "в details.fragments. Сервер восстановит дословный текст между ними. "
                        "Используй только короткие text и end_text, без полного текста фрагмента. "
                        "Basis — одна короткая фраза. Общее вступление выделяй отдельно только при ясной "
                        "аудитории и также укажи короткие границы. При сомнении верни UNKNOWN."
                    )
            route = decide(audience_rule, retry_condition, shape=audience_shape, allow_error=True)
        elif route.outcome == RuleOutcome.ERROR:
            raise SemanticTurnError(route.code, plan.decisions)

        matched = (route.code, route.outcome) == ("MATCH", RuleOutcome.TRUE)
        fragments = []
        if matched:
            raw_fragments = (route.details or {}).get("fragments")
            fragments = _fragment_bounds(_student_audience(raw_fragments) if student else raw_fragments, text, roles)
        private_channels = _private_channel_fragments(
            text, names, addresses, fragments, candidate_names=candidate_names if matched else None,
        )
        # An earlier direct address cannot extend into a separate private channel.
        addresses = [
            (start, min((item["start"] for item in private_channels if start < item["start"] < end),
                        default=end), recipients)
            for start, end, recipients in addresses
            if not any(item["start"] <= start < item["end"] for item in private_channels)
        ]
        clarify = recovery
        if matched:
            verified = [item for item in fragments if all(
                recipients is None or item["end"] <= start or end <= item["start"] or set(item["recipient_ids"]) == recipients
                for start, end, recipients in addresses
            )]
            if recovery:
                # Recovery has one provider call. An explicit address must cover its complete source span.
                covers_explicit_addresses = all(any(
                    item["start"] == start and item["end"] >= start + len(text[start:end].rstrip())
                    and (recipients is None or set(item["recipient_ids"]) == recipients) for item in verified
                ) for start, end, recipients in addresses)
                if verified and len(verified) == len(fragments) and covers_explicit_addresses:
                    plan.fragments = verified
                    clarify = False
            else:
                plan.fragments, incomplete = _complete_addressed_fragments(verified, text, names, addresses, decide)
                clarify = incomplete or len(verified) != len(fragments)
                if incomplete:
                    audience_rule = "SCENARIO_AUDIENCE_COMPLETION"
        elif not recovery and payload.get("case_id") == "CASE.SPEC.03" and not private_channels and addresses:
            start, end, recipients = addresses[0]
            if recipients and not text[:start].strip():
                plan.fragments = [{"start": start, "end": start + len(text[start:end].rstrip()),
                                   "recipient_ids": sorted(recipients)}]
                clarify = len(addresses) > 1
        if private_channels:
            # A named private channel controls visibility even if the request names other recipients.
            fragments = [item for item in plan.fragments if all(
                item["end"] <= private["start"] or private["end"] <= item["start"] for private in private_channels
            )]
            fragments.extend(item for item in private_channels if item["recipient_ids"])
            plan.fragments = sorted(fragments, key=lambda item: item["start"])
            clarify = clarify or any(not item["recipient_ids"] for item in private_channels)
        if clarify:
            plan.replies.append(Reply(FACILITATOR, ("assessee",), (audience_rule,),
                                      CharacterReply("COMPLETED", _AUDIENCE_CLARIFICATION, "scenario_contract"), ()))
    else:
        plan.fragments = [{"start": 0, "end": len(text), "recipient_ids": sorted(speakers)}]
    mapping = {speaker: _character_text(text, plan.fragments, speaker) for speaker in sorted(speakers)}
    if student:
        mapping[FACILITATOR] = text

    # Read addresses at their original offsets before transfer rules split visible fragments.
    source_uris = uri_tokens(text) if material_source else []
    source_links = material_links(text) if material_source else []
    valid_links = dict(source_links)
    link_spans = [(offset, valid_links.get(offset, uri), valid_links.get(offset)) for offset, uri in source_uris]
    versions = [(offset, value, value) for offset, value in _version_mentions(
        text, source_uris, linked_material["source"]["version"]
    )] if linked_material else []
    question_links = {speaker: _addressed_tokens(link_spans, plan.fragments, speaker)
                      for speaker in speakers} if material_source else {}
    question_versions = {speaker: _addressed_tokens(versions, plan.fragments, speaker)
                         for speaker in speakers} if material_source else {}

    materials_with_author = {event["delivery_id"]: event["speaker_ids"][0]
                             for event in design["events"] if event["delivery_id"]}
    known_materials = {}
    recipient_contexts = {}
    for speaker in mapping:
        known_ids = set(design["roles"].get(speaker, {}).get("known_material_ids", ()))
        known_ids.update(key for key, owner in materials_with_author.items() if key in disclosed and speaker == owner)
        if student:
            known_ids.update(key for key, recipients in state.get("student_material_audiences", {}).items()
                             if speaker in recipients)
        if speaker == FACILITATOR:
            known_ids = disclosed - {"P00"}
        known_materials[speaker] = known_ids
        if (student or material_source or len(roles) > 1) and mapping[speaker]:
            recipient_contexts[speaker] = {
                "prior_turns": _private_history(state, speaker, turn_id),
                "known_materials": [documents[key] for key in sorted(known_ids)]
                                   + list(design.get("scoped_materials", {}).get(speaker, ())),
            }
            if student:
                recipient_contexts[speaker]["prior_rule_occurrences"] = [
                    item for item in context["prior_rule_occurrences"] if item["speaker_id"] == speaker
                ]
            if material_source:
                recipient_contexts[speaker]["opened_materials"] = [
                    item for item in state.get("battery_opened_materials", []) if item["recipient_id"] == speaker
                ]
                recipient_contexts[speaker]["addressed_readable_links"] = [
                    item["source"] for item in state.get("battery_pending_materials", [])
                    if item["recipient_id"] == speaker and linked_material and item["source"] == linked_material["source"]
                ]
    if plan.ending and (ack := design.get("final_acknowledgement")) and mapping[ack["speaker_id"]]:
        plan.replies.append(Reply(
            ack["speaker_id"], ("assessee",), ("SCENARIO_CONTROL",),
            CharacterReply("COMPLETED", ack["text"], "scenario_contract"), (),
        ))

    pending_replies: dict[str, list[tuple[dict, list[str]]]] = {}
    pending_deliveries = []
    for event in design["events"]:
        rule_id = event["id"]
        kind = event["kind"]
        if plan.ending and not event.get("final_reply"):
            continue
        if event["requires_material_id"] and event["requires_material_id"] not in disclosed:
            continue
        addressed_delivery = event.get("addressed_delivery")
        delivered = not addressed_delivery and event["delivery_id"] in disclosed
        if delivered and not event.get("repeat_message"):
            continue
        eligible = roles if event.get("requires_prior_replies") else event["speaker_ids"]
        selected = {speaker for speaker in eligible if mapping[speaker]}
        if required_responses := event.get("requires_prior_response"):
            selected &= {item["speaker_id"] for item in context["prior_rule_occurrences"]
                         if set(required_responses).intersection(item["rule_ids"])}
        if not selected:
            continue
        condition = {"passport_rule": event["passport"], "allowed_speakers": sorted(selected),
                     "audience_instruction": design["instructions"]["audience"], "allowed_facts": event["fact_ids"],
                     "instruction": "Для реакции выбери затронутых говорящих. Для фактов выбери только затронутые ID."
                                    " Для передачи укажи точную переданную цитату и её фактических получателей."
                                    " Для пересылки укажи адресатов конкретной просьбы и точную разрешённую цитату из уже предъявленного материала."}
        if rule_id == receipt_id:
            condition["instruction"] += " Для ссылки укажи её точный адрес без окружающего текста."
        delivery_condition = event.get("delivery_condition")
        decision_text = text
        codes, true = ("MATCH", "NO_MATCH", "UNKNOWN"), ("MATCH",)
        if delivery_condition:
            condition["delivery_condition"] = delivery_condition
            condition["instruction"] += " MATCH — выдать весь документ. REPLY — ответить в пределах запрошенной части или сообщить об отсутствии доступа."
            codes, true = ("MATCH", "REPLY", "NO_MATCH", "UNKNOWN"), ("MATCH", "REPLY")
            shape = {"MATCH": {"required": ["recipient_ids"]}, "REPLY": {"required": ["speaker_ids"]}}
            if addressed_delivery:
                sender, = event["speaker_ids"]
                decision_text = mapping[sender]
                allowed_recipients = {"assessee"} | (roles - {sender})
                previous_recipients = material_recipients(state, event["delivery_id"])
                condition["allowed_delivery_recipients"] = sorted(allowed_recipients)
                condition["material_already_delivered_to"] = sorted(previous_recipients)
                condition["instruction"] += (
                    " Различай адресатов обращения и получателей запрошенной передачи документа."
                    " Для получателей кроме оцениваемого приведи в details.text дословную просьбу"
                    " об отправке документа этим получателям или в указанный общий канал."
                )
                shape["MATCH"]["optional"] = ["text"]
        elif kind == "delivery":
            shape = {"MATCH": {"required": ["speaker_ids"]}} if event.get("requires_prior_replies") else {}
        elif kind in {"transfer", "transfer_reply"}:
            shape = {"MATCH": {"required": ["recipient_ids", "text"]}}
        elif kind == "forward":
            shape = {"MATCH": {"required": ["recipient_ids", "text"]}}
        else:
            if event["fact_ids"]:
                condition["allowed_facts"] = [key for key in event["fact_ids"] if key in facts]
                condition["instruction"] = (
                    "Для MATCH выбери адресованных говорящих и непустой список применимых fact_ids "
                    "из allowed_facts. Если подходящих фактов нет, верни NO_MATCH или UNKNOWN без details."
                )
                shape = {"MATCH": {"required": ["speaker_ids", "fact_ids"]}}
            else:
                del condition["allowed_facts"]
                condition["instruction"] = (
                    "Для MATCH укажи в details только speaker_ids адресованных коллег. "
                    "Они ответят по доступным им материалам и своим полномочиям. "
                    "Если рабочий вопрос не относится к этому правилу, верни NO_MATCH или UNKNOWN."
                )
                shape = {"MATCH": {"required": ["speaker_ids"]}}
        if student:
            # The source effect is sent to the responder only after its trigger is established.
            condition["passport_rule"] = {key: value for key, value in event["passport"].items()
                                          if key != "Что происходит"}
            condition["instruction"] = (
                "Проверь «При каком условии» для текущего сообщения оцениваемого с учётом сохранённых фактов."
                " Реакция на этот ход ещё не создана."
                " Её отсутствие не мешает подтвердить условие. Если само условие требует более раннего действия,"
                " проверь его наличие. " + condition["instruction"]
            )
        if event.get("requires_prior_replies"):
            condition = {
                "participant_trigger": event["passport"]["При каком условии"],
                "allowed_speakers": sorted(selected),
                "instruction": (
                    "Проверь только действие участника в текущем сообщении и его связь с предшествующим обсуждением."
                    " Выбери затронутых адресатов в details.speaker_ids из allowed_speakers."
                    " Коллеги отреагируют после этого решения. Их фактические реакции проверит сервер позднее."
                    " Не требуй в сообщении реакции коллег, адресной выдачи материала или его содержания."
                    " Обычное согласие без конкретного способа совместной работы не выполняет условие."
                    " В basis укажи, что участник предложил и от кого ожидает отклика."
                ),
            }
        else:
            condition["instruction"] += (
                " В basis приведи фактическое основание именно этого правила для выбранных адресатов."
                " Различай самостоятельные предметы одной реплики, собственные слова и пересказ,"
                " предложение, обязательство и исполнение. Проверяй ограничения и отрицания в той части,"
                " к которой они относятся. Совпадение общего предмета с правилом само по себе недостаточно."
            )
        scoped_contexts = None
        check_source = bool(student and kind == "transfer_reply")
        if ((student or material_source or len(roles) > 1) and kind == "reply") or (student and addressed_delivery) or check_source:
            scoped_contexts = {speaker: {**recipient_contexts[speaker], "current_message": mapping[speaker]}
                               for speaker in sorted(selected)}
            condition["instruction"] += (
                " Проверяй реакцию каждого адресата по его current_message, prior_turns и known_materials"
                " в recipient_contexts. Сведения из контекста одного адресата другим недоступны."
            )
            if check_source:
                condition["instruction"] += (
                    " participant_sources — материалы оцениваемого для служебной сверки происхождения цитаты."
                    " Для получателя новым сведением может стать только фактически переданный ему отрывок сообщения."
                )
            if material_source:
                condition["instruction"] += (
                    " addressed_readable_links подтверждает доставку читаемого адреса. Только opened_materials"
                    " подтверждает чтение по адресу. Пригодность для подготовки и внешнее разрешение проверяй раздельно."
                )
            if len(selected) == 1:
                decision_text = mapping[next(iter(selected))]
            elif kind == "reply" and FACILITATOR not in selected:
                # The joint classifier must not use a part of the message none of these speakers received.
                decision_text = "\n".join(text[item["start"]:item["end"]] for item in plan.fragments
                                          if selected.intersection(item["recipient_ids"]))
        result = decide(rule_id, condition, input_text=decision_text, shape=shape, codes=codes, true=true,
                        recipient_contexts=scoped_contexts, check_source=check_source)
        if result.outcome != RuleOutcome.TRUE:
            continue
        details = result.details or {}
        if delivered:
            plan.replies.append(Reply(FACILITATOR, ("assessee",), (rule_id,),
                                      CharacterReply("COMPLETED", event["repeat_message"], "scenario_contract")))
        elif result.code == "REPLY":
            if _ids(details.get("speaker_ids"), selected):
                for speaker in details["speaker_ids"]:
                    pending_replies.setdefault(speaker, []).append((event, []))
        elif kind == "delivery":
            required = details.get("speaker_ids") if event.get("requires_prior_replies") else []
            if addressed_delivery:
                recipients = details.get("recipient_ids")
                if not _ids(recipients, allowed_recipients) or "assessee" not in recipients:
                    continue
                requested = set(recipients)
                if requested <= previous_recipients:
                    continue
                other_recipients = requested - {"assessee"}
                if other_recipients:
                    sender_fragments = [fragment for fragment in plan.fragments if sender in fragment["recipient_ids"]]
                    quote = details.get("text")
                    if quote is not None:
                        if not isinstance(quote, str) or not quote.strip() or (quote_start := _unique_start(text, quote)) < 0:
                            continue
                        sender_fragments = [fragment for fragment in sender_fragments
                                            if fragment["start"] <= quote_start
                                            and quote_start + len(quote) <= fragment["end"]]
                    if len(sender_fragments) != 1:
                        continue
                    fragment = sender_fragments[0]
                    request_text = text[fragment["start"]:fragment["end"]]
                    authorization = decide(f"{rule_id}:delivery_audience", {
                        "passport_rule": event["passport"], "request_quote": quote or request_text,
                        "additional_recipients": {key: context["roles"][key]["name"] for key in sorted(other_recipients)},
                        "instruction": "MATCH только если цитата прямо просит передать этот документ всем указанным"
                                       " дополнительным получателям или в общий канал, к которому они относятся."
                                       " Проверь исходный фрагмент целиком, включая ограничения и отрицания.",
                    }, input_text=request_text, allow_error=True,
                        recipient_contexts={sender: {**scoped_contexts[sender], "current_message": request_text}})
                    if authorization.outcome != RuleOutcome.TRUE:
                        continue
                event = {**event, "recipient_ids": recipients}
            if not event.get("requires_prior_replies") or _ids(required, selected):
                pending_deliveries.append((event, required))
        elif kind in {"transfer", "transfer_reply"}:
            recipients, quote = details.get("recipient_ids"), details.get("text")
            if not _ids(recipients, selected) or not isinstance(quote, str) or not quote.strip():
                continue
            link_submission = rule_id == receipt_id and _OPENING_LINK_MARKER.search(quote)
            if link_submission and follow_up:
                scopes = [_restrict_quote(plan.fragments, text, quote, recipients, start=start)
                          for start, token in source_links if token == quote]
                addressed_scopes = [scope for scope in scopes if scope is not None]
                scoped = addressed_scopes[0] if len(addressed_scopes) == 1 else None
            else:
                start = _unique_start(text, quote)
                if rule_id == receipt_id and not link_submission and any(
                        offset < start + len(quote) and start < offset + len(token) for offset, token in source_uris):
                    continue
                scoped = _restrict_quote(plan.fragments, text, quote, recipients, start=start)
            if scoped is not None:
                if kind == "transfer":
                    # The verified message fragment establishes who received the quoted facts.
                    start = _unique_start(text, quote)
                    recipients = next(item["recipient_ids"] for item in plan.fragments
                                      if item["start"] <= start < start + len(quote) <= item["end"])
                    scoped = plan.fragments
                if link_submission:
                    if (not linked_material or quote != linked_material["source"]["link"]
                            or not any(token == quote for _, token in source_links)
                            or not set(recipients) <= set(material_source["reader_ids"])
                            or material_source["material_id"] not in disclosed):
                        continue
                    plan.link_deliveries[rule_id] = linked_material
                    for recipient in recipients:
                        recipient_contexts[recipient]["addressed_readable_links"] = [linked_material["source"]]
                plan.fragments = scoped
                # The student facilitator receives the full input through a separate channel.
                mapping = {
                    speaker: current if student and speaker == FACILITATOR else _character_text(text, scoped, speaker)
                    for speaker, current in mapping.items()
                }
                plan.transfers.append((rule_id, Transfer("assessee", tuple(recipients), quote)))
                if kind == "transfer_reply":
                    for recipient in recipients:
                        pending_replies.setdefault(recipient, []).append((event, []))
        elif kind == "forward":
            recipients = details.get("recipient_ids")
            quote = details.get("text")
            sender, = event["speaker_ids"]
            material = documents[event["requires_material_id"]]["Текст"]
            if _ids(recipients, roles - {sender}) and isinstance(quote, str) and quote.strip() and quote in material:
                pending_replies.setdefault(sender, []).append(({**event, "forward_to": recipients, "forward_text": quote}, []))
        else:
            chosen = details.get("speaker_ids")
            fact_ids = details.get("fact_ids", [])
            if not _ids(chosen, selected.intersection(event["speaker_ids"])):
                continue
            if event["fact_ids"] and not _ids(fact_ids, set(condition["allowed_facts"])):
                continue
            if not event["fact_ids"] and "fact_ids" in details:
                continue
            for speaker in chosen:
                pending_replies.setdefault(speaker, []).append((event, fact_ids))

    def source_recipient_context(speaker):
        if not material_source:
            return None
        return {speaker: {**recipient_contexts[speaker], "current_message": mapping[speaker]}}

    pending_openings = {}
    if follow_up and linked_material:
        receipt_rule = next(event for event in design["events"] if event["id"] == receipt_id)
        for delivery in state.get("battery_pending_materials", []):
            speaker = delivery["recipient_id"]
            if delivery["source"] != linked_material["source"] or not mapping.get(speaker):
                continue
            selected_rules = pending_replies.get(speaker, ())
            addresses = set(question_links[speaker])
            delivered_link = delivery["source"]["link"]
            if opening_evidence:
                if selected_rules:
                    if receipt_id not in plan.link_deliveries:
                        pending_openings[speaker] = {**linked_material, **delivery}
                    continue
                if addresses and delivered_link not in addresses:
                    continue
            elif addresses - {delivered_link} or any(event["id"] == receipt_id for event, _ in selected_rules):
                continue
            key = f"{receipt_id}:follow_up:{speaker}"
            result = decide(key, {"follow_up": follow_up, "event_id": receipt_id, "speaker": speaker,
                                  "addressed_readable_link": delivery["source"],
                                  "delivery_turn_id": delivery["delivery_turn_id"]}, input_text=mapping[speaker],
                            recipient_contexts=source_recipient_context(speaker))
            if (result.code, result.outcome) == ("MATCH", RuleOutcome.TRUE):
                pending_openings[speaker] = {**linked_material, **delivery}
                pending_replies.setdefault(speaker, []).insert(0, ({**receipt_rule, "decision_key": key}, []))

    for speaker, selected_rules in pending_replies.items():
        if not mapping[speaker]:
            continue
        grounding = design.get("facilitator_grounding") if speaker == FACILITATOR else None
        reply_readers = set()
        if any(event["audience"] == "addressed" for event, _ in selected_rules):
            # A single reply can quote any fragment sent to the speaker.
            audiences = [set(fragment["recipient_ids"]) for fragment in plan.fragments if speaker in fragment["recipient_ids"]]
            if audiences and (not student or all(event["audience"] == "addressed" for event, _ in selected_rules)):
                reply_readers = set.intersection(*audiences) - {speaker}
        # A delivery rule can authorize a partial answer from its source without granting the complete document.
        answer_sources = {event["delivery_id"] for event, _ in selected_rules if event.get("delivery_condition")}
        known_ids = {key for key in known_materials[speaker]
                     if key not in materials_with_author or key in answer_sources
                     or all(key in known_materials[role] for role in reply_readers)}
        permitted_facts = {key for _, ids in selected_rules for key in ids}
        authority = design["roles"].get(speaker, {}).get("source", "Ведущий поясняет предъявленный пакет.")
        role_card = {"character_id": speaker, "role_card": authority,
                     "knowledge_limits": design["roles"].get(speaker, {}).get("knowledge_limits", {}), "known_facts": [
            *[documents[key] for key in sorted(known_ids)],
            *design.get("scoped_materials", {}).get(speaker, ()),
            *[facts[key] for key in sorted(permitted_facts)],
        ]}
        rules = [event["passport"] for event, _ in selected_rules]
        reaction = {"material_id": f"CHARACTER.{speaker}", "reaction_rule": {
            "authority": design["instructions"]["authority"], "rules": rules,
            "instruction": (
                "Отвечай по каждому адресованному тебе предмету отдельно по смыслу."
                " Назови конкретный вклад или предел, его существенное условие, согласие либо отказ."
                " Сохраняй смысл перефразированного обращения при тех же фактах."
                " Если изменился срок, ресурс или другое условие, проверь его заново."
                " Различай собственное решение и пересказ чужого, предполагаемое и выполненное действие."
            ),
        }}
        if grounding is not None:
            basis = {key: grounding[key] for key in ("profile", "participant_grounding")}
            reaction["reaction_rule"].update(basis, participant_instruction=grounding["response"])
        speaker_context = {"dialogue_history": _private_history(state, speaker, turn_id, shared_with=reply_readers)}
        sent_links = [plan.link_deliveries[event["id"]] for event, _ in selected_rules
                      if event["id"] in plan.link_deliveries]
        prior_link = pending_openings.get(speaker)
        if material_source:
            speaker_context["opened_materials"] = recipient_contexts[speaker]["opened_materials"]
            openable = [binding["source"] for binding in sent_links]
            if prior_link:
                openable.append(prior_link["source"])
            if openable:
                speaker_context["addressed_readable_links"] = openable
            link_status = dict.fromkeys((link for link in question_links[speaker] if link is not None), "unavailable")
            link_status.update((source["link"], "delivered")
                               for source in recipient_contexts[speaker]["addressed_readable_links"])
            link_status.update((source["link"], "delivered") for source in openable)
            link_status.update((item["source"]["link"], "opened") for item in speaker_context["opened_materials"])
            speaker_context["addressed_link_status"] = link_status
            role_card["disclosure_constraints"] = (
                "Указанный в сообщении внутренний адрес доступен только со статусом delivered или opened "
                "в addressed_link_status. Для unavailable сообщи, что открыть этот адрес нельзя. "
                "В текущем ответе подтверждай новое открытие адреса из addressed_readable_links. "
                "Доставка адреса сама по себе не означает, что фрагмент "
                "прочитан. Его содержание сообщай по known_facts, адресованной реплике или opened_materials. "
                "Отдельно сообщай о пригодности известных сведений для подготовки и наличии внешнего "
                "разрешения по основаниям текущего правила."
            )
        reply = character.respond(material=reaction, character=role_card, text=mapping[speaker], turn_id=turn_id,
                                  context=speaker_context)
        if reply.status != "COMPLETED" or not reply.content:
            continue
        restricted = [value for key, value in facts.items() if key not in permitted_facts]
        restricted += [documents[key]["Текст"] for key in materials_with_author
                       if key in answer_sources or key not in known_ids or key not in disclosed]
        if student:
            restricted += [documents[key]["Текст"] for key in design["private_material_ids"]]
        if any(value.casefold() in reply.content.casefold() for value in restricted):
            continue
        if grounding is not None:
            grounding_rule = "FACILITATOR_PARTICIPANT_GROUNDING"
            verdict = decide(grounding_rule, {
                **basis, "instruction": grounding["review"],
            }, input_text=reply.content, shape={"NO_MATCH": {"required": ["text"]}}, allow_error=True)
            if verdict.outcome != RuleOutcome.TRUE:
                plan.replies.append(Reply(
                    speaker, ("assessee",), (grounding_rule,),
                    CharacterReply("COMPLETED", grounding["fallback"], "scenario_contract"), (),
                ))
                continue
        rule_ids = tuple(event.get("decision_key", event["id"]) for event, _ in selected_rules)
        occurred = []
        opened_material = None
        for event, _ in selected_rules:
            if not event.get("reply_confirmation"):
                occurred.append(event["id"])
                continue
            pending = prior_link if "decision_key" in event else None
            link = pending or plan.link_deliveries.get(event["id"])
            if link and opening_evidence:
                continue
            if link and follow_up and any(token != link["source"]["link"] for _, token in material_links(reply.content)):
                continue
            confirmation = decide(f"{event['id']}:confirmed:{speaker}", {
                "instruction": design["instructions"]["confirm_reply"],
                "effect": material_source["opening_confirmation"] if link else event["reply_confirmation"],
                "event_id": event["id"], "speaker": speaker, "participant_message": mapping[speaker],
                **({"addressed_readable_link": link["source"]} if link else {}),
                **({"delivery_turn_id": pending["delivery_turn_id"]} if pending else {}),
            }, input_text=reply.content, recipient_contexts=source_recipient_context(speaker))
            if (confirmation.code, confirmation.outcome) == ("MATCH", RuleOutcome.TRUE):
                occurred.append(event["id"])
                if link and not (follow_up and any(item["source"] == link["source"]
                                                  for item in speaker_context["opened_materials"])):
                    opened_material = {"source": link["source"], "text": link["text"], "recipient_id": speaker,
                                       "delivery_turn_id": pending["delivery_turn_id"] if pending else turn_id}
        if opening_evidence and (link := sent_links[0] if sent_links else prior_link):
            source = link["source"]
            if not any(item["source"] == source for item in speaker_context["opened_materials"]):
                confirmation = decide(f"{receipt_id}:opened:{speaker}", {
                    "effect": material_source["opening_confirmation"], "reply_evidence": opening_evidence,
                    "event_id": receipt_id, "speaker": speaker, "participant_message": mapping[speaker],
                    "addressed_readable_link": source, "delivery_turn_id": link.get("delivery_turn_id", turn_id),
                }, input_text=reply.content, shape={"MATCH": {"required": ["text"]}},
                    recipient_contexts=source_recipient_context(speaker))
                if ((confirmation.code, confirmation.outcome) == ("MATCH", RuleOutcome.TRUE)
                        and _opening_quote_matches(reply.content, (confirmation.details or {}).get("text"),
                                                   source["link"], question_links[speaker], question_versions[speaker],
                                                   allow_plain=allow_plain)):
                    if receipt_id not in occurred:
                        occurred.append(receipt_id)
                    opened_material = {"source": source, "text": link["text"], "recipient_id": speaker,
                                       "delivery_turn_id": link.get("delivery_turn_id", turn_id)}
        opportunities = []
        for indicator, policy in design.get("conditional_observability", {}).items():
            if set(occurred).intersection(policy["event_ids"]):
                verdict = decide(f"STUDENT_OPPORTUNITY:{indicator}:{speaker}", {
                    "condition": policy["condition"],
                    "speaker": speaker, "occurred_rule_ids": occurred, "participant_message": mapping[speaker],
                    "instruction": design["instructions"]["observe_opportunity"],
                }, input_text=reply.content, allow_error=True)
                if verdict.outcome == RuleOutcome.TRUE:
                    opportunities.append(indicator)
        plan.replies.append(Reply(speaker, tuple(sorted({"assessee"} | reply_readers)), rule_ids, reply, tuple(occurred),
                                  opened_material, tuple(opportunities)))
        for event, _ in selected_rules:
            if "forward_to" not in event:
                continue
            accepted = decide(event["id"] + ":accepted", {
                "instruction": design["instructions"]["accept_forward"],
                "recipients": event["forward_to"], "participant_request": mapping[speaker],
                "authorized_content": event["forward_text"],
            }, input_text=reply.content)
            if (accepted.code, accepted.outcome) == ("MATCH", RuleOutcome.TRUE):
                plan.transfers.append((event["id"], Transfer(speaker, tuple(event["forward_to"]), event["forward_text"])))

    for event, required in pending_deliveries:
        actual = {reply.speaker for reply in plan.replies
                  if set(reply.occurred_rule_ids or ()).intersection(event.get("requires_prior_replies", ()))}
        if set(required) <= actual:
            plan.deliveries.append(event)
    substantive_finish = design["finish"].get("Содержательное завершение")
    substantive_replies = [reply for reply in plan.replies if reply.speaker != FACILITATOR]
    # Keep the scenario open when the facilitator has just asked for an address clarification.
    if not plan.ending and not clarify and substantive_finish and substantive_replies:
        actual_replies = [
            {"speaker_id": reply.speaker, "recipient_ids": list(reply.recipients),
             "rule_ids": list(reply.rule_ids), "confirmed_rule_ids": list(reply.occurred_rule_ids or ()),
             "text": reply.response.content}
            for reply in substantive_replies
        ]
        completion = decide("SCENARIO_CONTROL_AFTER_REPLIES", {
            "finish": substantive_finish,
            "instruction": (
                "Проверь содержательное завершение после фактически данных откликов."
                " FINAL только если реплика, предшествующие высказывания и actual_replies подтверждают"
                " конкретное дальнейшее действие и состояние существенного разногласия."
                " Учитывай автора, адресатов, сохраняющиеся ограничения и ответы на ожидавшийся отклик."
                " Различай отказ и согласие. Из rule_ids самих по себе ничего не следует."
                " Запрос, передача сведений и открытие материала сами по себе не подтверждают согласие."
                " Если ещё нужен отклик для выбора следующего действия или определения разногласия, верни CONTINUE."
                " В basis сошлись на конкретные высказывания."
            ),
        }, codes=("CONTINUE", "FINAL", "UNKNOWN"), true=("FINAL",), allow_error=True,
            actual_replies=actual_replies)
        if (completion.code, completion.outcome) == ("FINAL", RuleOutcome.TRUE):
            plan.ending = completion.code
            plan.ending_after_replies = True
    return plan
