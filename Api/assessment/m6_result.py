"""Единственный результат AS×Indicator. Только техническая проверка фактов."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from Api.assessment.validation import require
from Api.assessment import m6_fragments
from Api.assessment.text_span import extract

class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

class Opportunity(Record):
    status: Literal['present','absent','unknown']
    basis: str = Field(min_length=1)
    history_ids: list[str]

class Fragment(Record):
    turn_id: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: str = Field(min_length=1)

class Result(Record):
    indicator_id: str
    m2_version: str
    outcome: Literal['level','no_opportunity','insufficient_data','technical_failure']
    level: Literal['L0','L1','L2','L3'] | None
    opportunity: Opportunity
    fragments: list[Fragment]
    rationale: str = Field(min_length=1)


def validate(value, source):
    result = Result.model_validate(value)
    target = source['target']
    require(result.indicator_id == target['indicator_id'] and result.m2_version == target['m2_version'], 'M6_TARGET_IDENTITY_MISMATCH')
    recording = source['as']['recording']
    history = {h['id']: h for h in recording['history']}
    refs = result.opportunity.history_ids
    require(len(refs) == len(set(refs)) and all(ref in history for ref in refs), 'M6_OPPORTUNITY_REFERENCE_INVALID')
    conditional = source.get('observation', {}).get('conditional')
    if conditional:
        status = conditional['status']
        candidates = conditional['candidate_history_ids']
        if result.outcome == 'level' and (status != 'evidence_available' or not set(refs).intersection(candidates)):
            raise ResponseIssue('M6_CONDITIONAL_OPPORTUNITY_NOT_ESTABLISHED', ['opportunity', 'history_ids'],
                                'reassess availability from the linked facts before choosing any level',
                                allowed_refs=candidates)
        if result.outcome == 'no_opportunity':
            if status in {'unresolved', 'interrupted'}:
                raise ResponseIssue('M6_CONDITIONAL_OPPORTUNITY_UNRESOLVED', ['opportunity', 'status'],
                                    'distinguish incomplete evidence from an established absent opportunity')
            boundary = source['observation']['boundary_history_id']
            if status == 'absent' and boundary not in refs:
                raise ResponseIssue('M6_CONDITIONAL_OPPORTUNITY_NOT_ESTABLISHED', ['opportunity', 'history_ids'],
                                    'reference the boundary of the closed episode', allowed_refs=[boundary])
    if source.get('schema_version') in (2, 3) and result.outcome in {'level', 'no_opportunity'}:
        require(not source['as']['recording']['opening_delivery']['unconfirmed_material_ids'],
                'M6_OPENING_DELIVERY_UNCONFIRMED')
        require(bool(refs), 'M6_OPPORTUNITY_REFERENCE_INVALID')
    if source.get('schema_version') == 3 and result.outcome == 'level':
        # Повторный расчёт применяет ту же проверку, что и приём ответа.
        require(source['as']['recording']['submission'], 'M6_INTERRUPTED_EPISODE')
        require(any(history[ref]['kind'] == 'material' for ref in refs), 'M6_OPPORTUNITY_REFERENCE_INVALID')
    seen = set()
    for fragment in result.fragments:
        h = history.get(fragment.turn_id)
        require(h is not None and h['kind'] == 'turn' and h['author'] == 'participant', 'M6_FRAGMENT_NOT_PARTICIPANT_TURN')
        require(extract(h['text'], fragment.start, fragment.end) == fragment.quote, 'M6_FRAGMENT_QUOTE_MISMATCH')
        key = (fragment.turn_id,fragment.start,fragment.end)
        require(key not in seen, 'M6_FRAGMENT_DUPLICATE')
        seen.add(key)
    require(bool(result.opportunity.basis.strip()) and bool(result.rationale.strip()), 'M6_RATIONALE_REQUIRED')
    if result.outcome == 'technical_failure':
        raise ValueError('M6_RECORDING_OR_PROCESSING_INCOMPLETE')
    if result.outcome == 'level':
        require(result.level is not None and result.opportunity.status == 'present', 'M6_LEVEL_REQUIRES_OPPORTUNITY')
        require(bool(result.fragments) or result.level == 'L0', 'M6_LEVEL_REQUIRES_FRAGMENTS')
        require(bool(result.fragments) or any(history[ref]['kind'] in {'turn','material','event','opened'} for ref in refs), 'M6_EMPTY_L0_REQUIRES_EPISODE')
    else:
        require(result.level is None, 'M6_ABSENCE_HAS_LEVEL')
        if result.outcome == 'no_opportunity':
            require(result.opportunity.status == 'absent', 'M6_NO_OPPORTUNITY_INCONSISTENT')
        else:
            require(bool(result.fragments) and result.opportunity.status != 'absent', 'M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS')
            if source.get('mechanism', {}).get('ref', {}).get('version') == ONE_REPLY_OPPORTUNITY_VERSION:
                boundary = source['observation']['boundary_history_id']
                require(recording['submission'] and recording['has_text']
                        and not recording['opening_delivery']['unconfirmed_material_ids'],
                        'M6_RECORDING_OR_PROCESSING_INCOMPLETE')
                require(all(fragment.turn_id == boundary and fragment.quote.strip() for fragment in result.fragments),
                        'M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS')
                materials = [item['history_id'] for item in source['observation']['receipts']
                             if item['kind'] == 'material']
                if result.opportunity.status != 'present' or not set(refs).intersection(materials):
                    raise ResponseIssue('M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN', ['opportunity'],
                                        'establish present opportunity from delivered material and explain its relevance',
                                        allowed_refs=materials)
    output = result.model_dump()
    output['fragments'].sort(key=lambda f:(history[f['turn_id']]['sequence_no'],f['start'],f['end']))
    return output


def align_fragments(value,source):
    """Mechanical Unicode offsets only; never change a quote, author, level or ID.

    Incorrect offsets can be resolved only by a unique exact occurrence in the
    referenced actual participant turn. Ambiguity/foreign text stays an error.
    """
    from copy import deepcopy
    output=deepcopy(value);alignment=[]
    history={h['id']:h for h in source['as']['recording']['history']}
    for index,f in enumerate(output.get('fragments',[]) if isinstance(output,dict) else []):
        if not isinstance(f,dict):continue
        h=history.get(f.get('turn_id'));quote=f.get('quote');start=f.get('start');end=f.get('end')
        if not h or h['kind']!='turn' or h['author']!='participant' or not isinstance(quote,str) or not quote:continue
        if type(start) is not int or type(end) is not int:continue
        text=h['text']
        if 0<=start<end<=len(text) and text[start:end]==quote:continue
        first=text.find(quote)
        require(first>=0 and text.find(quote,first+1)<0,'M6_FRAGMENT_QUOTE_MISMATCH')
        alignment.append({'fragment_index':index,'turn_id':f['turn_id'],'strategy':'unique_exact_quote',
                          'provider_start':start,'provider_end':end,'start':first,'end':first+len(quote)})
        f.update(start=first,end=first+len(quote))
    return output,alignment


class Quote(Record):
    turn_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class WireResult(Record):
    outcome: Literal['level', 'no_opportunity', 'insufficient_data', 'technical_failure']
    level: Literal['L0', 'L1', 'L2', 'L3'] | None
    opportunity: Opportunity
    fragments: list[Quote]
    rationale: str = Field(min_length=1)


ACTION_PROOF_VERSION = '3.4.0'
MANIFESTATION_VERSION = '3.5.0'
EPISODE_DECISION_VERSION = '3.6.0'
EPISODE_ANCHOR_VERSION = '3.6.1'
PROJECTED_WIRE_VERSION = '3.7.0'
IDENTICAL_KEYS_VERSION = '3.7.1'
FRAGMENT_REFERENCE_VERSION = '3.8.0'
FRAGMENT_DECISION_VERSION = '3.8.1'
FRAGMENT_RANGE_VERSION = '3.8.2'
WIRE_RECOVERY_VERSION = '3.8.3'
ONE_REPLY_VERSION = '3.9.0'
ONE_REPLY_OPPORTUNITY_VERSION = '3.10.0'
ONE_REPLY_VERSIONS = {ONE_REPLY_VERSION, ONE_REPLY_OPPORTUNITY_VERSION}
RECOVERY_VERSIONS = {WIRE_RECOVERY_VERSION, *ONE_REPLY_VERSIONS}
RANGE_VERSIONS = {FRAGMENT_RANGE_VERSION, *RECOVERY_VERSIONS}
DECISION_VERSIONS = {FRAGMENT_DECISION_VERSION, *RANGE_VERSIONS}


class Manifestation(Record):
    manifestation: Literal['none', 'intention', 'description', 'partial', 'performed']


class ActionProof(Manifestation):
    object_quote: str | None


class ActionWireResult(WireResult):
    action_proof: ActionProof


class ConcreteManifestation(Manifestation):
    object_identified: bool


class ManifestationWireResult(WireResult):
    action_proof: ConcreteManifestation


class EpisodeManifestation(ConcreteManifestation):
    manifestation: Literal['none', 'intention', 'description', 'partial', 'performed',
                           'absent_in_complete_episode']


class EpisodeWireResult(WireResult):
    action_proof: EpisodeManifestation


class EvidenceReference(Record):
    fragment_id: str = Field(min_length=1)
    last_fragment_id: str | None = None


class ReferencedEpisodeWireResult(EpisodeWireResult):
    fragments: list[EvidenceReference]


class ReferencedDecisionWireResult(Record):
    decision: Literal['L0', 'L1', 'L2', 'L3', 'no_opportunity', 'insufficient_data', 'technical_failure']
    opportunity: Opportunity
    fragments: list[EvidenceReference]
    rationale: str = Field(min_length=1)
    action_proof: EpisodeManifestation


def decision_fields(decision):
    if decision in {'L0','L1','L2','L3'}:
        return {'outcome':'level','level':decision}
    return {'outcome':decision,'level':None}


def episode_fragments(result, source, index):
    turns = _participant_turns(source)
    fragments = []
    mixed = source['mechanism']['ref']['version'] in RANGE_VERSIONS
    for n, item in enumerate(result):
        located = m6_fragments.resolve(index, item.fragment_id, item.last_fragment_id,mixed=mixed)
        if not located:
            raise ResponseIssue('M6_FRAGMENT_REFERENCE_INVALID', ['fragments', n],
                                ('select two ordered IDs of the same participant turn' if mixed else
                                 'a range uses two word IDs in the same participant turn'))
        turn = located['turn_id']
        start, end = located['start'], located['end']
        fragments.append({'turn_id': turn, 'start': start, 'end': end, 'quote': extract(turns[turn],start,end)})
    return fragments


class VerifiedRepairDecision(dict):
    """Серверная опора для repair, проверенная по исходному ответу."""


class ResponseIssue(ValueError):
    def __init__(self, code, path, expected, *, allowed_refs=None):
        super().__init__(code)
        self.issue = {'code': code, 'path': path, 'expected': expected}
        if allowed_refs is not None:
            self.issue['allowed_refs'] = allowed_refs


def _coordinates(text, quote):
    start = text.find(quote)
    if start < 0:
        return None
    return (start, start + len(quote)) if text.find(quote, start + 1) < 0 else ()


def _participant_turns(source):
    return {entry['id']: entry['text'] for entry in source['as']['recording']['history']
            if entry['kind'] == 'turn' and entry['author'] == 'participant'}


def apply_episode_decision(result, source, *, allow_opportunity_anchors):
    manifestation = result.action_proof.manifestation
    if manifestation == 'absent_in_complete_episode':
        if source.get('schema_version') == 3:
            if result.level != 'L0':
                raise ResponseIssue('M6_EPISODE_DECISION_CONFLICT', ['decision'],
                                    'reassess a decision that conflicts with certified complete absence')
            if result.fragments:
                raise ResponseIssue('M6_EPISODE_DECISION_CONFLICT', ['fragments'],
                                    'reassess the evidence; certified complete absence requires an empty evidence array')
        extra_ids = {fragment.turn_id for fragment in result.fragments}
        anchors_only = allow_opportunity_anchors and extra_ids <= set(result.opportunity.history_ids)
        if (result.opportunity.status != 'present' or (extra_ids and not anchors_only)
                or result.action_proof.object_identified
                or result.outcome not in {'level', 'insufficient_data'}
                or result.level not in (None, 'L0')):
            raise ResponseIssue('M6_EPISODE_DECISION_CONFLICT', ['action_proof', 'manifestation'],
                                'certify absence only with present opportunity, zero relevant fragments and L0')
        opening = source['as']['recording']['opening_delivery']
        require(not opening['unconfirmed_material_ids'], 'M6_OPENING_DELIVERY_UNCONFIRMED')
        return result.model_copy(update={'outcome': 'level', 'level': 'L0'})
    if ((result.outcome == 'level' and result.level == 'L0' and not result.fragments)
            or (result.outcome == 'insufficient_data' and manifestation == 'none')):
        raise ResponseIssue('M6_EPISODE_DECISION_CONFLICT', ['action_proof', 'manifestation'],
                            'distinguish a complete observed absence from an ambiguous relevant action')
    return result


def canonicalize(value, source, previous=None):
    """Convert wire v2 into the existing canonical storage/calculation contract."""
    version = source['mechanism']['ref']['version']
    wire = {ACTION_PROOF_VERSION: ActionWireResult,
            MANIFESTATION_VERSION: ManifestationWireResult,
            EPISODE_DECISION_VERSION: EpisodeWireResult,
            EPISODE_ANCHOR_VERSION: EpisodeWireResult,
            PROJECTED_WIRE_VERSION: EpisodeWireResult,
            IDENTICAL_KEYS_VERSION: EpisodeWireResult,
            FRAGMENT_REFERENCE_VERSION: ReferencedEpisodeWireResult,
            FRAGMENT_DECISION_VERSION: ReferencedDecisionWireResult,
            **dict.fromkeys(RANGE_VERSIONS, ReferencedDecisionWireResult)}.get(version, WireResult)
    result = wire.model_validate(value)
    if version in DECISION_VERSIONS:
        result = ReferencedEpisodeWireResult.model_validate({
            **result.model_dump(exclude={'decision'}), **decision_fields(result.decision)})
    require(result.outcome != "technical_failure", "M6_RECORDING_OR_PROCESSING_INCOMPLETE")
    if wire is not WireResult and result.outcome=='level' and result.level!='L0':
        proof = result.action_proof
        if proof.manifestation not in {'partial','performed'}:
            raise ResponseIssue('M6_ACTION_UNSUPPORTED', ['action_proof','manifestation'],
                                'L1–L3 require at least a partial performance as defined by this indicator')
        if version in {MANIFESTATION_VERSION, EPISODE_DECISION_VERSION, EPISODE_ANCHOR_VERSION, PROJECTED_WIRE_VERSION, IDENTICAL_KEYS_VERSION, FRAGMENT_REFERENCE_VERSION, *DECISION_VERSIONS} and not proof.object_identified:
            raise ResponseIssue('M6_ACTION_OBJECT_UNIDENTIFIED', ['action_proof','object_identified'],
                                'show that a concrete object is actually identified in the participant evidence or reassess the outcome')
        if version==ACTION_PROOF_VERSION and not (proof.object_quote and proof.object_quote.strip()
                and any(proof.object_quote in fragment.quote for fragment in result.fragments)):
            raise ResponseIssue('M6_ACTION_OBJECT_UNSUPPORTED', ['action_proof','object_quote'],
                                'cite the concrete object from an exact participant fragment or reassess the outcome')
    turns = _participant_turns(source)
    linked = version in {FRAGMENT_REFERENCE_VERSION, *DECISION_VERSIONS}
    references = m6_fragments.catalog(source)[0] if linked else {}
    fragments = episode_fragments(result.fragments,source,references) if linked else []
    used = set()
    for index, item in enumerate(() if linked else result.fragments):
        path = ['fragments', index]
        if item.turn_id not in turns:
            raise ResponseIssue('M6_FRAGMENT_NOT_PARTICIPANT_TURN', path + ['turn_id'],
                                'refer to an actual participant turn in this AS', allowed_refs=list(turns))
        text = turns[item.turn_id]
        location = _coordinates(text, item.quote) if item.quote.strip() else None
        if location is None:
            raise ResponseIssue('M6_FRAGMENT_QUOTE_MISMATCH', path + ['quote'],
                                'copy a non-empty exact substring from the specified turn')
        if not location:
            raise ResponseIssue('M6_FRAGMENT_QUOTE_AMBIGUOUS', path + ['quote'],
                                'extend the exact quote until it occurs once in this turn')
        key = (item.turn_id, item.quote)
        if key in used:
            raise ResponseIssue('M6_FRAGMENT_DUPLICATE', path, 'include each confirmed fragment once')
        used.add(key)
        start, end = location
        fragments.append({**item.model_dump(), 'start': start, 'end': end})
    if isinstance(previous, dict):
        prior = (previous.get('outcome'), previous.get('level'))
        if prior[0] == 'level' and prior[1] in ('L0', 'L1', 'L2', 'L3') and prior != (result.outcome, result.level):
            raise ResponseIssue('M6_REPAIR_CHANGED_LEVEL', ['level'], 'preserve the original level claim during technical repair')
        if isinstance(previous, VerifiedRepairDecision) and 'action_proof' in previous:
            absent = 'absent_in_complete_episode'
            prior_absent = previous['action_proof']['manifestation'] == absent
            if prior_absent != (result.action_proof.manifestation == absent):
                raise ResponseIssue('M6_REPAIR_CHANGED_L0_BASIS', ['action_proof', 'manifestation'],
                                    'preserve whether the verified L0 is based on complete absence of action')
        prior_fragments = previous.get('fragments')
        if linked and isinstance(prior_fragments,list):
            old_refs = [EvidenceReference.model_validate(item) for item in prior_fragments]
            old = episode_fragments(old_refs,source,references)
            if any(fragment not in fragments for fragment in old):
                raise ResponseIssue('M6_REPAIR_DROPPED_FRAGMENT', ['fragments'], 'preserve previously resolved evidence')
        for fragment in prior_fragments if not linked and isinstance(prior_fragments, list) else ():
            try:
                # The old response may contain unsupported coordinates/extra fields.
                old = Quote.model_validate({k: fragment[k] for k in ('turn_id', 'quote')})
            except (TypeError, KeyError, ValidationError):
                continue
            if old.turn_id not in turns or not old.quote.strip():
                continue
            location = _coordinates(turns[old.turn_id], old.quote)
            if location is None:
                continue
            retained = ((old.turn_id, old.quote) in used if location else
                        any(old.turn_id == turn_id and old.quote in quote for turn_id, quote in used))
            if not retained:
                raise ResponseIssue('M6_REPAIR_DROPPED_FRAGMENT', ['fragments'],
                                    'preserve exact prior evidence and extend ambiguous quotes to resolve them')
    if linked:
        # The existing M6.3 rule reads the source turn of each opportunity anchor.
        result = EpisodeWireResult.model_validate({**result.model_dump(exclude={'fragments'}),
            'fragments': [{'turn_id': f['turn_id'], 'quote': f['quote']} for f in fragments]})
    if version in {EPISODE_DECISION_VERSION, EPISODE_ANCHOR_VERSION, PROJECTED_WIRE_VERSION, IDENTICAL_KEYS_VERSION, FRAGMENT_REFERENCE_VERSION, *DECISION_VERSIONS}:
        result = apply_episode_decision(result, source, allow_opportunity_anchors=version != EPISODE_DECISION_VERSION)
        if result.action_proof.manifestation == 'absent_in_complete_episode':
            fragments = []
    history = source['as']['recording']['history']
    if result.outcome == 'no_opportunity' and (not result.opportunity.history_ids or fragments):
        raise ResponseIssue('M6_NO_OPPORTUNITY_INCONSISTENT', ['opportunity', 'history_ids'],
                            'cite checked events and use an empty fragments array', allowed_refs=[h['id'] for h in history])
    try:
        accepted = validate({**result.model_dump(exclude={'action_proof'}), 'fragments': fragments,
                             **{k: source['target'][k] for k in ('indicator_id', 'm2_version')}}, source)
    except ValueError as exc:
        fields = {
            'M6_OPPORTUNITY_REFERENCE_INVALID': (['opportunity', 'history_ids'], 'use unique event IDs from this AS'),
            'M6_FRAGMENT_DUPLICATE': (['fragments'], 'include each resolved fragment once'),
            'M6_RATIONALE_REQUIRED': (['rationale'], 'provide non-blank rationale and opportunity basis'),
            'M6_LEVEL_REQUIRES_OPPORTUNITY': (['opportunity'], 'provide present opportunity and its level'),
            'M6_LEVEL_REQUIRES_FRAGMENTS': (['fragments'], 'provide at least one confirmed quote for L1–L3'),
            'M6_EMPTY_L0_REQUIRES_EPISODE': (['opportunity', 'history_ids'], 'reference the observed opportunity for empty L0'),
            'M6_ABSENCE_HAS_LEVEL': (['level'], 'use null for an outcome without a level'),
            'M6_NO_OPPORTUNITY_INCONSISTENT': (['opportunity', 'status'], 'record absent opportunity and its basis'),
            'M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS': (['fragments'], 'provide disputed quotes and explain uncertainty'),
        }
        code = str(exc)
        if code not in fields:
            raise
        path, expected = fields[code]
        refs = [h['id'] for h in history] if path == ['opportunity', 'history_ids'] else None
        raise ResponseIssue(code, path, expected, allowed_refs=refs) from exc
    if isinstance(previous, VerifiedRepairDecision):
        old_ids = set(previous['opportunity']['history_ids'])
        if not old_ids.issubset(accepted['opportunity']['history_ids']):
            raise ResponseIssue('M6_REPAIR_DROPPED_OPPORTUNITY_REFERENCE', ['opportunity', 'history_ids'],
                                'preserve all verified opportunity references during technical repair')
    return accepted
