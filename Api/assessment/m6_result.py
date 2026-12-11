"""Единственный результат AS×Indicator. Только техническая проверка фактов."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from Api.assessment.validation import require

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
    history = {h['id']: h for h in source['as']['recording']['history']}
    refs = result.opportunity.history_ids
    require(len(refs) == len(set(refs)) and all(ref in history for ref in refs), 'M6_OPPORTUNITY_REFERENCE_INVALID')
    seen = set()
    for fragment in result.fragments:
        h = history.get(fragment.turn_id)
        require(h is not None and h['kind'] == 'turn' and h['author'] == 'participant', 'M6_FRAGMENT_NOT_PARTICIPANT_TURN')
        require(fragment.start < fragment.end <= len(h['text']) and h['text'][fragment.start:fragment.end] == fragment.quote, 'M6_FRAGMENT_QUOTE_MISMATCH')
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
