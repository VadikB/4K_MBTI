"""Deterministic claim context for literal source binding and repair continuity."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


_LIMITS = {
    "at_most": r"позже|позднее|чаще|более|больше|выше|дольше|дальше",
    "at_least": r"раньше|ранее|реже|менее|меньше|ниже|короче|ближе",
}
_COMPARATIVE = "(?:" + "|".join(_LIMITS.values()) + ")"
_LIMIT_DIRECTION = {word: direction for direction, alternatives in _LIMITS.items() for word in alternatives.split("|")}
CLAUSE_BOUNDARY = re.compile(rf"[\n;!?]+|\.(?=\s|$)|,\s*(?=(?:но|однако|зато)\b(?!\s+не\s+{_COMPARATIVE}\b))", re.I)
_AUTHORIZATION_EVENT = r"(?:одобрен|согласован|разрешен|утвержден|подтвержден|визирован|санкционирован|согласи|допуск|авторизаци)\w*"
_AUTHORIZATION = re.compile(rf"\b{_AUTHORIZATION_EVENT}\b", re.I)
_ATTACHED_CONDITION = (
    rf"(?:не\s+{_COMPARATIVE}\b|(?:{_COMPARATIVE}|до|к)\s+(?=[+-]?\d)|"
    r"(?:только|лишь|исключительно)\s+(?:до|к|после|перед|если|при|без|с|в|по)\b|"
    rf"(?:после|до|перед|без|с|по)\s+{_AUTHORIZATION_EVENT}\b(?=(?:\s+\w+)?\s*(?:$|[.,!?;])))"
)
_BOUND_CLAUSE_BOUNDARY = re.compile(
    rf"[\n;!?]+|\.(?=\s|$)|,\s*(?=(?:но|однако|зато)\b(?!\s+{_ATTACHED_CONDITION}))", re.I,
)
_BOUND_COORDINATION = re.compile(rf",\s*(?:но|однако|зато)\s+(?={_ATTACHED_CONDITION})", re.I)
_NOT = rf"не(?!\s+(?:только|{_COMPARATIVE})\b)"
_PREPOSED_NOT = re.compile(rf"\b(?:{_NOT}|ни|нет)(?:\s+\w+){{0,3}}\s*$", re.I)
_POSTPOSED_NOT = re.compile(rf"^\s+(?:\w+\s+){{0,2}}{_NOT}\s+\w", re.I)
_PROHIBITION = re.compile(
    r"\b(?:нельзя|запрещ\w*|не\s+(?:\w+\s+){0,2}(?:вправе|мог\w*|мож\w*|име\w*|положено|дозвол\w*|разреш\w*))\b", re.I,
)
_INDEPENDENT_CLAUSE = re.compile(r",\s*(?=(?:а|но|тогда\s+как|котор\w*|хотя)\b)", re.I)
_FACT_COORDINATION = re.compile(r",\s*(?=(?:а|и|тогда\s+как)\b)", re.I)
_CONTRASTED_ACTION = re.compile(r",\s*а\s+только\s+", re.I)
_TERM = re.compile(r"[^\W\d_]{3,}")
_FACT_TOKEN = re.compile(r"[+-]?\d+(?:[.,:]\d+)*|[^\W\d_]+|[%‰°№+=<>≤≥±/]")
_VERB_INFLECTION = re.compile(
    r"^([а-я]{4,}?)(?:яете|яешь|яют|яем|яет|яю|яйте|яй|аете|аешь|ают|аем|ает|аю|айте|ай|ьтесь|ьте|ать|ять)$",
)
_INFLECTION = re.compile(r"^([а-я]{4,}?)(?:иями|ами|ями|ыми|ими|ого|его|ому|ему|ою|ею|ов|ев|ам|ям|ах|ях|ой|ей|[аеиоуыюяь])$")
_NAMED_REFERENT = re.compile(
    r"\b(?i:проект\w*|договор\w*|заказ\w*|контракт\w*|заявк\w*|объект\w*|систем\w*|подразделени\w*|"
    r"команд\w*|клиент\w*|поставщик\w*|участ\w*|офис\w*|склад\w*|маршрут\w*|программ\w*|"
    r"площадк\w*|направлени\w*|сервис\w*|имени)\s+(?:№\s*(?P<number>[\w-]+)|"
    r"[«\"“](?P<label>[^»\"”\n]+)[»\"”]|(?P<name>[A-ZА-ЯЁ][\w-]*))",
)
_SCOPE_NOISE = frozenset({
    "без", "беру", "будет", "было", "была", "был", "более", "включая", "вновь", "где", "для", "другое", "еще", "задан",
    "задаче", "задано", "здесь", "или", "используем", "используется", "использую", "как", "когда", "контрольный", "между",
    "менее", "можно", "можете", "могу", "над", "необходимо", "нужно", "однако", "перед", "под", "после", "плановый", "пока",
    "полагается", "при", "пример", "проекту", "проект", "рамках", "сейчас", "следует", "совместно", "составляет",
    "сравнения", "среди", "срок", "также", "таким", "тогда", "только", "требуется", "уже", "условие", "установлен", "учебное",
    "хотя", "через", "что", "чтобы", "это", "этой", "этот", "принят", "принято",
})
_QUALIFIER = re.compile(
    rf"\bне\s+(?P<compare>{_COMPARATIVE})\s+(?P<value>\d{{1,2}}:\d{{2}}|\d+(?:[.,]\d+)*(?:\s+\w+)?)", re.I,
)
_PARTICIPANT_SUBJECT = re.compile(r"\b(?:вы|ты|участник|участница|оцениваемый|оцениваемая)\b", re.I)
_PARTICIPANT_BENEFICIARY = r"(?:вам|тебе|участнику|участнице|оцениваемому|оцениваемой)"
_PARTICIPANT_HOLDER = r"(?:вами|тобой|участником|участницей|оцениваемым|оцениваемой)"
_PROFILE_SUBJECT = re.compile(r"\bя\b", re.I)
_PROFILE_GOVERNOR = re.compile(
    r"\b(?:могу|имею\s+право|я\s+вправе)\s+(?:(?:самостоятельно|лично|сам|сама)\s+)*$", re.I,
)
_DECISION_OBJECTS = r"решени\w*|полномочи\w*|подписани\w*|утверждени\w*"
_DECISION = re.compile(rf"\b(?:{_DECISION_OBJECTS}|право|права)\b", re.I)
_NOMINAL_MANDATE = re.compile(r"\b(?:(?P<direct>имеете|имеешь|имею)\s+право|име\w*\s+право|вправе|уполномоч\w*|надел[её]н\w*)\b", re.I)
_MANDATE_TARGET = rf"(?:(?:самостоятельн\w*|окончательн\w*|личн\w*|приняти\w*)\s+)*(?:{_DECISION_OBJECTS})\b"
_MANDATE_OBJECT = re.compile(rf"^\s+(?:на\s+)?{_MANDATE_TARGET}", re.I)
_FRONTED_MANDATE_OBJECT = re.compile(rf"(?:^|:)\s*на\s+{_MANDATE_TARGET}", re.I)
_APPROVAL = (
    r"утвержда(?:ю|ем|ешь|ете|ет|ют|й|йте|ть)|утверд(?:и|ишь|ите|ит|ят|ить)|утвержу|"
    r"подписыва(?:ю|ем|ешь|ете|ет|ют|й|йте|ть)|подпиш(?:и|ишь|ите|ет|ут|у)|подписать"
)
_DECIDE = r"реша(?:ю|ем|ешь|ете|ет|ют|й|йте|ть)|реш(?:и|ишь|ите|ит|ат|ить|у)"
_ACCEPT = r"принима(?:ю|ем|ешь|ете|ет|ют|й|йте|ть)|прим(?:и|ешь|ите|ет|ут|у)|принять"
_HIRE = r"нанима(?:ю|ем|ешь|ете|ет|ют|й|йте|ть)|наня(?:л|ла|ли|ть)|найм(?:и|ите|у|[её]м|[её]шь|[её]те|[её]т|ут)"
_DECISION_ACTION = re.compile(rf"\b(?:{_APPROVAL}|(?P<decide>{_DECIDE})|(?P<accept>{_ACCEPT})|(?P<hire>{_HIRE}))\b", re.I)
_DIRECT_ACTION = re.compile(r"(?:[её]те|ите|[её]шь|ишь|йте|й|^(?:прими|реши|утверди|подпиши|найми))$", re.I)
_COORDINATION = re.compile(r"\b(?:а|и|но|или|затем)\s+", re.I)
_SUBJECT_WORD = re.compile(r"[А-Яа-яЁё]+")
_QUALIFIER_LEADS = frozenset({"без", "в", "во", "до", "для", "к", "на", "по", "под", "после", "при", "с", "со", "через"})
_DECISION_OBJECT_ONLY = re.compile(r"^(?:(?:\w+(?:ое|ее|ие|ые))\s+)?(?:решени\w*|полномочи\w*|право|права)$", re.I)
_CONDITION_OBJECT = re.compile(r"\b(?:кто|кого|кому|какого|какую|какое|будет\s+ли)\b", re.I)
_DELEGATE = r"(?:разрешено|поручено|делегировано|доверено|предоставлено|передано)"
_DIRECT_GRANT = re.compile(
    rf"(?:{_NOMINAL_MANDATE.pattern}|\b(?:{_DELEGATE}|могу|можете|можешь|долж\w*)\b)"
    r"\s+(?:(?:самостоятельно|лично|сам|сама)\s+)*$", re.I,
)


def _decision_transfer(beneficiary, holder, possessive):
    return re.compile(
        rf"\b(?:(?:{_DECISION_OBJECTS}|право)\s+(?:(?:оста\w+|закрепл\w+|сохран\w+)\s+)?за\s+{holder}\b|"
        rf"{beneficiary}\s+(?:(?:самостоятельно|официально)\s+)?{_DELEGATE}\b|"
        rf"(?:принадлежит|{_DELEGATE})\s+{beneficiary}\b|"
        rf"{beneficiary}\s+принадлежит\b|"
        rf"{possessive}\s+(?:окончательное\s+)?(?:решение|право)\b)", re.I,
    )


_DECISION_TRANSFER = _decision_transfer(_PARTICIPANT_BENEFICIARY, _PARTICIPANT_HOLDER, r"(?:ваше|тво[её])")
_PROFILE_TRANSFER = _decision_transfer(r"мне", r"(?:мной|мною)", r"мо[её]")


@dataclass(frozen=True)
class _NumericCondition:
    direction: str
    value: tuple[str, ...]


@dataclass(frozen=True)
class FactScope:
    anchors: frozenset[str]
    referents: frozenset[tuple[str, ...]]
    limits: frozenset[tuple[str, tuple[str, ...]]]
    before: tuple[str | _NumericCondition, ...]
    after: tuple[str | _NumericCondition, ...]
    has_temporal_adjunct: bool


def _orthographic(text):
    return unicodedata.normalize("NFC", text).replace("ё", "е").replace("Ё", "Е").replace("−", "-")


def fact_tokens(text: str) -> tuple[str, ...]:
    """Use only for continuity. A source receipt still requires a literal quotation."""
    return tuple(word.casefold() for word in _FACT_TOKEN.findall(_orthographic(text)))


_QUANTITY_NUMBER = re.compile(
    r"[+-]?\d+(?:[.,:]\d+)*|ноль|нул[яюем]|один|одн(?:а|о|у|ой|ого)|дв(?:а|е|ух|умя)|тр(?:и|ех|емя)|"
    r"четыр(?:е|ех|ьмя)|(?:пят|шест|сем|восем|девят|десят)(?:ь|и)|"
    r"(?:один|две|три|четыр|пят|шест|сем|восем|девят)надцат(?:ь|и)|(?:два|три)дцат(?:ь|и)"
)
_QUANTITY_UNIT = tuple((name, re.compile(forms)) for name, forms in {
    "day": r"день|дн(?:я|ей|ем|ю|ями|ям|ях)", "week": r"недел(?:я|и|ь|ю|ями|ях|ям)",
    "hour": r"час(?:а|ов|ам|ами|ах)?", "minute": r"минут(?:а|ы|у|ам|ами|ах)?",
    "month": r"месяц(?:а|ев|ам|ами|ах)?", "row": r"строк(?:а|и|у|ам|ами|ах)?",
    "record": r"запис(?:ь|и|ей|ью|ям|ями|ях)", "document": r"документ(?:а|ов|ам|ами|ах)?",
    "percent": r"%|процент(?:а|ов|ам|ами|ах)?",
}.items())


def _quantity_shape(text):
    original = fact_tokens(text)
    normalized = list(original)
    for index, (quantity, unit) in enumerate(zip(original, original[1:])):
        if _QUANTITY_NUMBER.fullmatch(quantity):
            name = next((name for name, forms in _QUANTITY_UNIT if forms.fullmatch(unit)), None)
            if name is not None:
                normalized[index:index + 2] = ["<amount>", f"<{name}>"]
    return tuple(normalized)


def same_quantified_subject(previous, current):
    """Trace a changed amount in an already identified claim of a content repair."""
    subject = _quantity_shape(previous)
    return "<amount>" in subject and subject == _quantity_shape(current) and _referents(previous) == _referents(current)


def literal_spans(value, quote):
    opening = r"(?<!\w)" if re.match(r"\w", quote) else ""
    closing = r"(?!\w)" if re.search(r"\w$", quote) else ""
    return (match.span() for match in re.finditer(opening + re.escape(quote) + closing, value))


def _orthographic_spans(value, quote):
    pattern = fact_tokens(quote)
    if not pattern:
        return
    words = list(_FACT_TOKEN.finditer(value))
    terms = [word.group().casefold() for word in words]
    for index, term in enumerate(terms):
        if term == pattern[0] and tuple(terms[index:index + len(pattern)]) == pattern:
            yield words[index].start(), words[index + len(pattern) - 1].end()


def _clause_context(value, start, end, *, boundary=CLAUSE_BOUNDARY):
    before = boundary.split(value[:start])[-1]
    after = "" if value[start:end].rstrip().endswith((".", "!", "?", ";")) else boundary.split(
        value[end:], maxsplit=1)[0]
    return before, after


def _is_prohibition(text):
    return _PROHIBITION.search(text) is not None


def supported_spans(value, quote, *, orthographic=False, marker=False):
    """Do not detach a fragment from a governing denial preceding or following it."""
    if orthographic:
        value, quote = _orthographic(value), _orthographic(quote)
    spans = _orthographic_spans if orthographic else literal_spans
    for start, end in spans(value, quote):
        before, after = _clause_context(value, start, end)
        antecedent = _INDEPENDENT_CLAUSE.split(before)[-1]
        if _PREPOSED_NOT.search(antecedent) or _is_prohibition(antecedent):
            continue
        continuation = _INDEPENDENT_CLAUSE.split(after, maxsplit=1)[0]
        if _POSTPOSED_NOT.match(continuation) and (not marker or re.match(rf"^\s+{_NOT}\b", continuation, re.I)):
            continue
        if _is_prohibition(continuation) and (not marker or _PROHIBITION.match(continuation.lstrip())):
            continue
        yield (start, end), before, after


def _stem(word):
    inflection = _VERB_INFLECTION.fullmatch(word) or _INFLECTION.fullmatch(word)
    return inflection.group(1) if inflection else word


_GENERIC_STEMS = frozenset(_stem(word) for word in _SCOPE_NOISE)
_CLAIM_RELATIONS = frozenset(_stem(word) for word in {
    "без", "включая", "где", "для", "или", "как", "когда", "между", "над", "перед", "под", "после", "пока",
    "при", "совместно", "среди", "также", "только", "через", "что", "чтобы",
    "необходимо", "нужно", "полагается", "следует", "требуется",
})
_CLAIM_GRAMMAR = (_GENERIC_STEMS - _CLAIM_RELATIONS) | frozenset(_stem(word) for word in {
    "вы", "мне", "поручено", "разрешено", "самостоятельно", "я",
})
# A single event nominal with an optional genitive dependent can express ordinary sequencing.
# Coordination, source locators, propositions and dates need corroboration as part of the claim.
_TEMPORAL_ADJUNCT = re.compile(
    r"\s*(?:перед\s+[а-яё-]+(?:нием|тием|[чк]ей|[чк]ой)|после\s+[а-яё-]+(?:ния|тия|[чк]и))"
    r"(?:\s+(?![а-яё-]*(?:ли|[аиоуыя]ла)\b)[а-яё-]{2,}(?:[аяыи]|ей|ев|ов))?\s*[.!?]?\s*", re.I,
)
_NUMERIC_UNIT_BOUNDARY = "(?:" + "|".join(sorted(_QUALIFIER_LEADS | {"а", "и", "из", "или", "либо", "но", "не", "чем"})) + ")"
_NUMERIC_CONDITION = re.compile(
    rf"\b(?P<inclusive>не\s+)?(?P<compare>{_COMPARATIVE})\s+"
    rf"(?P<value>\d{{1,2}}:\d{{2}}|[+-]?\d+(?:[.,]\d+)*(?:\s*[%‰°]|\s+(?!{_NUMERIC_UNIT_BOUNDARY}\b)[^\W\d_]+)?)",
    re.I,
)


def _terms(text):
    return {_stem(word) for word in _TERM.findall(_orthographic(text).casefold())} - _GENERIC_STEMS


def _claim_terms(text):
    words = fact_tokens(text)
    terms = tuple(_stem(word) for word in words)
    # A framing preposition is neutral only with a neutral complement, as in «в задаче».
    framing = {index for index, (term, following) in enumerate(zip(terms, terms[1:]))
               if term in {"в", "во", "для"} and following in _GENERIC_STEMS and following in _CLAIM_GRAMMAR}
    # Normalize verb forms for the instruction while retaining noun cases that identify participant roles.
    return tuple(verb.group(1) if (verb := _VERB_INFLECTION.fullmatch(word)) else word
                 for index, (word, term) in enumerate(zip(words, terms))
                 if (term not in _CLAIM_GRAMMAR or word in _LIMIT_DIRECTION) and index not in framing)


def _claim_anchors(text):
    text = _orthographic(text).casefold()
    anchors = []
    end = 0
    for constraint in _NUMERIC_CONDITION.finditer(text):
        anchors.extend(_claim_terms(text[end:constraint.start()]))
        direction = _LIMIT_DIRECTION[constraint["compare"]]
        if not constraint["inclusive"]:
            direction = "greater_than" if direction == "at_most" else "less_than"
        # Keep each bound beside the surrounding action/object tokens, including repeated bounds.
        anchors.append(_NumericCondition(direction, fact_tokens(constraint["value"])))
        end = constraint.end()
    anchors.extend(_claim_terms(text[end:]))
    return tuple(anchors)


def _claim_antecedent(text):
    # «Не вправе утверждать бюджет, а только сверяю ...» contains a separate prohibition.
    clauses = _CONTRASTED_ACTION.split(text)
    return clauses[-1] if len(clauses) > 1 and _is_prohibition(clauses[-2]) else text


def _bound_context(value, start, end):
    # Keep a restrictive tail with the action it limits. Independent contrasts still end the clause.
    before, after = _clause_context(value, start, end, boundary=_BOUND_CLAUSE_BOUNDARY)
    return _claim_antecedent(_BOUND_COORDINATION.sub(" ", before)), _BOUND_COORDINATION.sub(" ", after)


def _ordinary_sequence(text):
    # Authorization changes when an action is allowed. It is part of the proof for the action.
    return _TEMPORAL_ADJUNCT.fullmatch(text) is not None and _AUTHORIZATION.search(_orthographic(text)) is None


def _referents(text):
    return frozenset(fact_tokens(next(value for value in match.groups() if value is not None))
                     for match in _NAMED_REFERENT.finditer(text))


def _limits(text):
    return frozenset((_LIMIT_DIRECTION[match["compare"].casefold()], fact_tokens(match["value"]))
                     for match in _QUALIFIER.finditer(text))


def fact_scopes(value: str, evidence: str, *, cited_text=None, orthographic=False, clause_matches=None) -> tuple[FactScope, ...]:
    """Return the concrete context of each supported occurrence in the supplied text."""
    if orthographic:
        value, evidence = _orthographic(value), _orthographic(evidence)
        if cited_text is not None:
            cited_text = _orthographic(cited_text)
    spans = _orthographic_spans if orthographic else literal_spans
    ranges = [(0, len(value))] if cited_text is None else list(spans(value, cited_text))
    shared = _terms(evidence)
    scopes = []
    for (start, end), before, after in supported_spans(value, evidence, orthographic=orthographic):
        if not any(lower <= start and end <= upper for lower, upper in ranges):
            continue
        claim_before, claim_after = _bound_context(value, start, end)
        before = _FACT_COORDINATION.split(before)[-1]
        after = _FACT_COORDINATION.split(after, maxsplit=1)[0]
        clause = before + value[start:end] + after
        if clause_matches and not clause_matches(clause):
            continue
        referents = _referents(clause)
        mentioned = {_stem(term) for referent in referents for term in referent}
        anchors = (_terms(before) | _terms(after)) - shared - mentioned
        # A qualifier limits the claim and does not become an object anchor.
        limits = _limits(clause)
        qualifiers = _terms(" ".join(match.group() for match in _QUALIFIER.finditer(clause)))
        scopes.append(FactScope(frozenset(anchors - qualifiers), referents, limits, _claim_anchors(claim_before),
                                _claim_anchors(claim_after), _ordinary_sequence(claim_after)))
    return tuple(scopes)


def _same_scope(first, second, *, allow_unmarked_referent):
    if first.referents != second.referents and (not allow_unmarked_referent or (first.referents and second.referents)):
        return False
    if first.limits and second.limits and first.limits != second.limits:
        return False
    if not first.anchors or not second.anchors:
        return True
    common = first.anchors & second.anchors
    smaller = min(len(first.anchors), len(second.anchors))
    return len(common) >= min(2, smaller) and len(common) * 2 >= smaller


def _same_bound_context(source, material, *, preserve_conditions):
    if preserve_conditions or any(isinstance(token, _NumericCondition) for token in material):
        return source == material
    return tuple(token for token in source if not isinstance(token, _NumericCondition)) == material


def _same_bound_claim(source, material, *, preserve_conditions):
    # A shared predicate or ending cannot make up for a replaced object.
    if not _same_bound_context(source.before, material.before, preserve_conditions=preserve_conditions):
        return False
    if _same_bound_context(source.after, material.after, preserve_conditions=preserve_conditions):
        return True
    return not preserve_conditions and (
        (material.has_temporal_adjunct and _same_bound_context(source.after, (), preserve_conditions=False))
        or (source.has_temporal_adjunct and not material.after)
    )


def compatible_fact_scopes(left, right, *, allow_unmarked_referent=False, same_claim=False, preserve_conditions=False) -> bool:
    """For a bound claim, left is the source and right is the material."""
    return any(_same_scope(first, second, allow_unmarked_referent=allow_unmarked_referent)
               and (not same_claim or _same_bound_claim(first, second, preserve_conditions=preserve_conditions))
               for first in left for second in right)


def _authority_statements(clause):
    for statement in clause.split(","):
        start = 0
        for boundary in _COORDINATION.finditer(statement):
            tail = statement[boundary.end():]
            # A finite predicate after an explicit noun can introduce a new subject.
            # A leading modifier or decision object does not become the acting subject.
            if not (_PARTICIPANT_SUBJECT.match(tail) or _PROFILE_SUBJECT.match(tail)):
                action = _DECISION_ACTION.search(tail)
                if not action or action.group().endswith("ть"):
                    continue
                prefix = tail[:action.start()].strip()
                words = _SUBJECT_WORD.findall(prefix.casefold())
                if (not words or words[0] in _QUALIFIER_LEADS or _DECISION_OBJECT_ONLY.fullmatch(prefix)
                        or not any(len(word) > 2 and not word.endswith(("о", "ее")) for word in words)):
                    continue
            yield statement[start:boundary.start()]
            start = boundary.end()
        yield statement[start:]


def _mentions_mandate_object(statement, match):
    return (_MANDATE_OBJECT.match(statement[match.end():]) is not None
            or _FRONTED_MANDATE_OBJECT.search(statement[:match.start()]) is not None)


def _asserts_hiring_action(statement, action):
    # An infinitive under a recommendation does not assign the act to its recommender.
    return (not action.group().casefold().endswith("ть")
            or _DIRECT_GRANT.search(statement[:action.start()]) is not None)


def assigns_participant_authority(clause: str, *, position=None, first_person=False) -> bool:
    """Distinguish the holder of a decision from a recommender or other dependent role."""
    for statement in _authority_statements(clause):
        decision = _DECISION.search(statement) is not None
        actions = [match for match in _DECISION_ACTION.finditer(statement)
                   if (decision or not match["accept"])
                   and (not match["decide"] or decision or _CONDITION_OBJECT.search(statement[match.end():]))
                   and (not match["hire"] or _asserts_hiring_action(statement, match))
                   and next(supported_spans(statement, match.group()), None) is not None]
        if not (actions or decision):
            continue
        # A dative/instrumental pronoun needs an ownership or delegation construction.
        transfers = _PROFILE_TRANSFER if first_person else _DECISION_TRANSFER
        if any(next(supported_spans(statement, match.group()), None) is not None
               for match in transfers.finditer(statement)):
            return True
        explicit_role = bool(position and next(literal_spans(_orthographic(statement).casefold(),
                                                            _orthographic(position).casefold()), None) is not None)
        holder = _PROFILE_SUBJECT.search(statement) if first_person else explicit_role or _PARTICIPANT_SUBJECT.search(statement)
        if first_person:
            if any(action.group().casefold().endswith(("ю", "у")) or (action.group().casefold().endswith("ть")
                   and _PROFILE_GOVERNOR.search(statement[:action.start()])) for action in actions):
                return True
        elif actions and (holder or any(_DIRECT_ACTION.search(action.group()) for action in actions)):
            return True
        if any(
            (holder or (match["direct"] and (match["direct"].casefold() == "имею") == first_person))
            and _mentions_mandate_object(statement, match)
            and next(supported_spans(statement, match.group()), None) is not None
            for match in _NOMINAL_MANDATE.finditer(statement)
        ):
            return True
    return False
