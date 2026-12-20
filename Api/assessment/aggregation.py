"""Точные средние нового М6. Предметная политика — во frozen rules."""
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from Api.assessment.validation import require

PACKAGE=Path(__file__).resolve().parents[2]/'assessment_definitions/aggregation/assessment_total/v1'


def load_package(package=PACKAGE):
    manifest=json.loads((package/'manifest.json').read_bytes())
    raw=(package/'rules.json').read_bytes()
    require(manifest['id']=='assessment_total' and manifest['version']=='1.0.0', 'TOTAL_RULE_VERSION_INVALID')
    require(manifest['artifacts']==[{'name':'rules.json','sha256':hashlib.sha256(raw).hexdigest()}], 'TOTAL_RULE_CHECKSUM_MISMATCH')
    return {'ref':{'id':manifest['id'],'version':manifest['version'],'checksum':hashlib.sha256(raw).hexdigest()},
            'manifest':manifest,'rules':json.loads(raw)}


def _score(value):
    return {'value':float(value),'numerator':value.numerator,'denominator':value.denominator}


def _coverage(required,present,reasons,version):
    included=sorted(required & present);missing=sorted(required-present)
    return {'numerator':len(included),'denominator':len(required),'ratio':len(included)/len(required) if required else None,
            'included_ids':included,'missing_ids':missing,'missing_reasons':{x:reasons.get(x,'NOT_PRESENTED') for x in missing},
            'composition_version':version}


def calculate(*,hierarchy,observations,planned_indicator_ids,composition_version,package,unassessed=None):
    rules=package['rules'];levels=rules['level_values']
    require(rules['formulas']=={'indicator':'arithmetic_mean_of_all_accepted_level_results',
        'component':'arithmetic_mean_of_available_indicator_contributions',
        'skill':'equal_weight_arithmetic_mean_of_available_component_scores'} and rules['rounding']=='none'
        and not rules['confidence_weighting'], 'TOTAL_RULE_UNSUPPORTED')
    unassessed = unassessed or {}
    all_indicators={i for s in hierarchy for c in s['components'] for i in c['indicator_ids']}
    require(len(all_indicators)==sum(len(c['indicator_ids']) for s in hierarchy for c in s['components']), 'TOTAL_DUPLICATE_INDICATOR')
    identities=[(x['indicator_id'],x['assessment_situation_id']) for x in observations]
    require(len(identities)==len(set(identities)), 'TOTAL_DUPLICATE_OBSERVATION')
    require((set(planned_indicator_ids)|{x['indicator_id'] for x in observations})<=all_indicators,'TOTAL_TARGET_SET_MISMATCH')
    contributions={};interpreted=set();opportunities=set();reasons={};opportunity_reasons={};non_numeric=[]
    for indicator in sorted(all_indicators):
        rows=[x for x in observations if x['indicator_id']==indicator]
        numeric=[]
        for row in rows:
            if row['opportunity']=='present':opportunities.add(indicator)
            if row['outcome']==rules['numeric_outcome']:
                require(row['level'] in levels, 'TOTAL_LEVEL_INVALID');numeric.append(row)
            else:
                require(row['outcome'] in rules['non_numeric_outcomes'] and row['level'] is None,'TOTAL_OUTCOME_INVALID')
                non_numeric.append(row)
        if numeric:
            interpreted.add(indicator);values=[levels[x['level']] for x in numeric]
            contributions[indicator]={'indicator_id':indicator,'score':_score(Fraction(sum(values),len(values))),
                'included_revision_ids':sorted(x['revision_id'] for x in numeric),'as_count':len(numeric),
                'minimum':min(values),'maximum':max(values),'spread':max(values)-min(values)}
        else:
            # Все причины сохраняются в observations; агрегат не заменяет их уровнем.
            missing = {x['outcome'] for x in rows} | set(unassessed.get(indicator, ()))
            reasons[indicator]=','.join(sorted(missing)) if missing else 'NOT_PRESENTED'
            opportunity_reasons[indicator]=reasons[indicator]

    skill_results, components_with_score, complete_components = [], set(), set()
    for skill in hierarchy:
        component_results = []
        for component in skill["components"]:
            required = list(component["indicator_ids"])
            values = [Fraction(contributions[x]["score"]["numerator"], contributions[x]["score"]["denominator"])
                      for x in required if x in contributions]
            result = {"component_id": component["component_id"], "required_indicator_ids": required,
                      "included_indicator_ids": [x for x in required if x in contributions],
                      "missing_indicator_ids": [x for x in required if x not in contributions]}
            if values:
                result["score"] = _score(sum(values, Fraction()) / len(values))
                result["completeness"] = "full" if len(values) == len(required) else "partial"
                components_with_score.add(component["component_id"])
                if result["completeness"] == "full": complete_components.add(component["component_id"])
            component_results.append(result)
        scored = [x for x in component_results if "score" in x]
        has_result = any(i in interpreted for c in skill["components"] for i in c["indicator_ids"])
        value = {"skill_id": skill["skill_id"], "components": component_results}
        if scored:
            scores = [Fraction(x["score"]["numerator"], x["score"]["denominator"]) for x in scored]
            value["score"] = _score(sum(scores, Fraction()) / len(scores))
            full = len(scored) == len(component_results) and all(x["completeness"] == "full" for x in scored)
            value["outcome"] = "full_score" if full else "partial_score"
        else:
            value["outcome"] = "result_without_score" if has_result else "no_result"
        value["skill_result_exists"] = value["outcome"] != "no_result"
        skill_results.append(value)

    def coverages(indicators: set[str], label: str) -> dict:
        component_ids = {c["component_id"] for s in hierarchy for c in s["components"] if set(c["indicator_ids"]) & indicators}
        return {"scope": label,
            "opportunities": _coverage(indicators, opportunities, {**reasons, **opportunity_reasons}, composition_version),
            "indicator_assessments": _coverage(indicators, interpreted, reasons, composition_version),
            "admissible_contributions": _coverage(indicators, set(contributions), reasons, composition_version),
            "components_with_score": _coverage(component_ids, components_with_score, {}, composition_version),
            "complete_components": _coverage(component_ids, complete_components, {}, composition_version)}
    full = coverages(all_indicators, "full_m2")
    planned = coverages(set(planned_indicator_ids), "assessment_plan")
    return {"indicator_contributions": [contributions[x] for x in sorted(contributions)], "non_numeric_observations": non_numeric,
            "skill_outcomes": skill_results, "coverage": {"full_m2": full, "cycle_plan": planned}}
