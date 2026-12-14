"""Ссылки на части фактических реплик, доступные М6 без копирования текста."""
import re

from Api.assessment.text_span import extract


_TERMS = re.compile(r'\w+|[^\w\s]', re.UNICODE)
_BREAKS = re.compile(r'[.!?;…]+(?=\s|$)|\n+')


def _clauses(text):
    start = 0
    for end in [*(m.end() for m in _BREAKS.finditer(text)), len(text)]:
        part = text[start:end]
        if part.strip():
            yield start + len(part) - len(part.lstrip()), start + len(part.rstrip())
        start = end


def catalog(source):
    index = {}
    offered = []
    for entry in source['as']['recording']['history']:
        if entry['kind'] != 'turn' or entry['author'] != 'participant' or not entry['text'].strip():
            continue
        text = entry['text']
        prefix = f"T{entry['sequence_no']}"
        turn = {'turn_id': entry['id'], 'sequence_no': entry['sequence_no']}
        public = {**turn}
        for label, key, spans in (
            ('f', 'fragments', _clauses(text)),
            ('w', 'word_boundaries', ((m.start(), m.end()) for m in _TERMS.finditer(text))),
        ):
            public[key] = []
            for n, (start, end) in enumerate(spans, 1):
                ref = f'{prefix}.{label}{n}'
                quote = extract(text, start, end)
                index[ref] = {**turn, 'start': start, 'end': end, 'quote': quote, 'kind': label}
                public[key].append([ref, quote])
        offered.append(public)
    return index, offered


def resolve(index, first, last=None, *, mixed=False):
    begin = index.get(first)
    if begin is None:
        return None
    if last is None:
        return begin
    end = index.get(last)
    if (end is None or (not mixed and (begin['kind'] != 'w' or end['kind'] != 'w'))
            or end['turn_id'] != begin['turn_id'] or end['start'] < begin['start']):
        return None
    return {**begin, 'end': end['end']}
