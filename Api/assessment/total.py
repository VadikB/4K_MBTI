"""Закрытый Assessment + полный принятый М6 → одна неизменяемая ревизия M8."""
from collections import defaultdict
from copy import deepcopy
from uuid import UUID,uuid4
from Api.assessment import storage as db,m6,results,aggregation,m6_input,incidents,addressing,m6_binding,submission
from Api.assessment.validation import require
from Api.m5_case_runtime import checksum


def register(c,identity):
    row=db.assessment(c,identity)
    if results.logical(c,identity):return results.latest(c,identity)
    packet=m6.collection(c,identity)
    if not packet['ready_for_total']:return None
    require(checksum(row['collection_json'])==row['collection_checksum'],'TOTAL_COLLECTION_CHANGED')
    criteria=m6_input.resolve_criteria(c,row)
    require(bool(criteria),'TOTAL_M2_EMPTY')
    any_criterion=next(iter(criteria.values()))
    definition=c.execute('SELECT definition_json FROM assessment_methodology_versions WHERE id=%s',
                         (any_criterion['ref']['methodology_version_id'],)).fetchone()['definition_json']
    hierarchy=[];catalog={}
    for competency in definition['competencies']:
        for skill in competency['skills']:
            hierarchy.append({'skill_id':skill['id'],'components':[{'component_id':component['id'],
                'indicator_ids':[i['id'] for i in component['indicators']]} for component in skill['components']]})
            catalog[skill['id']]={'skill_name':skill.get('name') or skill['id'],
                'skill_description':skill.get('function') or skill.get('place_in_logic') or '',
                'competency_id':competency['id'],'competency_name':competency.get('name') or competency['id']}
    observations=[]
    for situation in packet['closed_as']:
        for record in situation['records']:
            pair=c.execute('SELECT * FROM assessment_m6_pairs WHERE id=%s',(UUID(record['id']),)).fetchone()
            require(checksum(pair['input_json'])==pair['input_checksum']==record['input_checksum'],'TOTAL_INPUT_CHANGED')
            source=pair['input_json'];value=record['result_json']; outcome=value['result']
            require(source['criterion']==criteria[record['indicator_id']],'TOTAL_CRITERION_CHANGED')
            m6_binding.verify_pair(c, row, pair, criterion=criteria[record['indicator_id']], accepted=record)
            from Api.assessment.m6_result import validate
            validate(outcome,source)
            observations.append({'revision_id':record['id'],'assessment_situation_id':situation['as_id'],
                'indicator_id':record['indicator_id'],'level':outcome['level'],'outcome':outcome['outcome'],
                'opportunity':outcome['opportunity']['status'],'input_checksum':record['input_checksum'],
                'result_checksum':record['result_checksum'],'source_checksum':situation['source_checksum'],
                'm6_result':value,'criterion':deepcopy(source['criterion'])})
    planned=sorted({t['indicator_id'] for item in row['plan_json']['route'] for t in item['targets']})
    package=aggregation.load_pinned(row['plan_json'])
    absence = defaultdict(set)
    for situation in packet['closed_as']:
        for target in situation.get('unassessed_targets', []):
            absence[target['indicator_id']].add(target['reason'])
    positions=c.execute('SELECT position,situation_id,state,presented_at,closed_at,close_reason FROM assessment_situations WHERE assessment_id=%s ORDER BY position',
                        (row['assessment_id'],)).fetchall()
    actual={x['position']:dict(x) for x in positions};route=[]
    for index,item in enumerate(row['plan_json']['route']):
        situation=actual.get(index,{})
        route.append({'position':index,'case':item['case'],'target_ids':[t['indicator_id'] for t in item['targets']],
            'as_id':str(situation['situation_id']) if situation else None,
            'presented_at':situation.get('presented_at'),'closed_at':situation.get('closed_at'),
            'state':situation.get('state','not_presented'),
            'reason':situation.get('close_reason') or (row['close_reason'] if not situation.get('presented_at') else None)})
    if submission.enabled(row['plan_json']):
        unassessed = {item['as_id']: item['unassessed_targets'] for item in packet['closed_as']
                      if 'unassessed_targets' in item}
        for item in route:
            if not item['presented_at']:
                item['unassessed_targets'] = [submission.unassessed(target, 'not_presented')
                                              for target in item['target_ids']]
                if package['ref']['version'] == aggregation.PROGRAM_VERSION:
                    for target in item['target_ids']:
                        absence[target].add('not_presented')
            elif item['as_id'] in unassessed:
                item['unassessed_targets'] = unassessed[item['as_id']]
    calculated=aggregation.calculate(hierarchy=hierarchy,observations=observations,
        planned_indicator_ids=planned,composition_version=any_criterion['ref']['definition_checksum'],
        package=package,unassessed=absence)
    dependencies=results.freeze_report_dependencies(row['plan_json'])
    from Api.m8_report_package import load_package
    template=load_package(results.ROOT/dependencies['paths']['report'])['template']
    partial=_partial(row,route,calculated,template)
    coverage_context = _coverage_context(criteria, planned, calculated)
    if addressing.one_reply(row['plan_json']):
        _written_scope(row['plan_json'], calculated, partial, coverage_context, catalog, packet)
    skills=[]
    for skill in calculated['skill_outcomes']:
        item={**catalog[skill['skill_id']],**skill,'comparison':{'status':'NO_TARGET_REQUIREMENT'}}
        item['presentation']=_presentation(item,planned,template,route)
        skills.append(item)
    groups=defaultdict(list)
    for skill in skills:groups[(skill['competency_id'],skill['competency_name'])].append(skill['skill_id'])
    program=c.execute('SELECT name FROM assessment_program_definitions WHERE id=%s',(row['program_definition_id'],)).fetchone()
    limitations=[x['message'] for x in partial['limitation_reasons']]
    limitations.extend(coverage_context.get('assessment_plan', {}).get('interpretation_notes', []))
    result_id,revision_id=uuid4(),uuid4()
    payload=db.encoded({'schema_version':1,'results_version':'assessment-results/1.0.0',
        'assessment_id':str(identity),'subject_user_id':row['owner_user_id'],'organization_id':row['organization_id'],
        'profile_ref':{k:row['plan_json']['profile'][k] for k in ('id','checksum')},
        'personalized_profile_snapshot':{'ref':{k:row['plan_json']['profile'][k] for k in ('id','checksum')},
                                         'content':row['plan_json']['profile']['content']},
        'display_snapshot':{'program_name':program['name']},'role_ref':row['plan_json']['role'],
        'composition_checksum':row['collection_checksum'],'plan_checksum':row['plan_checksum'],
        'plan':row['plan_json'],'collection_snapshot':row['collection_json'],'actual_route':route,
        'result_ref':{'id':str(revision_id),'assessment_id':str(identity),'rule':package['ref']},
        'goal':None,'sessions':[],'assessment_situations':packet['closed_as'],
        'time':{**row['plan_json']['timing'],'elapsed_seconds':row['elapsed_seconds']},
        'collection':{'status':'closed','reason':row['close_reason'],'closed_at':row['closed_at']},
        'full_target_set':[{'indicator_id':i} for i in criteria],'planned_target_set':[{'indicator_id':i} for i in planned],
        'assessed_skill_profile':skills,'competencies':[{'competency_id':k[0],'competency_name':k[1],
            'skill_ids':v,'score':None} for k,v in sorted(groups.items())],
        'coverage':calculated['coverage'],'coverage_context':coverage_context,
        'indicator_contributions':calculated['indicator_contributions'],'observations':observations,
        'non_numeric_observations':calculated['non_numeric_observations'],
        'confidence':{'kind':'qualitative','m6_bases_preserved':True},'reliability':{'status':'not_verified','protocol_ref':None},
        'limitations':limitations,'processing':{'status':'completed','stage':'assessment_total','message':'Обработка завершена.','allowed_actions':[]},
        'partial_result':partial,'target_profile':None,'sources':{'m2':any_criterion['ref'],'m6':'assessment-m6-result/1'},
        'algorithm':package['ref'],'calculation_rule':package,'report_dependencies':dependencies})
    c.execute('INSERT INTO m8_results(id,assessment_id) VALUES(%s,%s)',(result_id,row['assessment_id']))
    c.execute('''INSERT INTO m8_result_revisions(id,results_id,revision_no,composition_checksum,payload_json,
        payload_checksum,reason,created_by) VALUES(%s,%s,1,%s,%s::jsonb,%s,'assessment_total',%s)''',
        (revision_id,result_id,row['collection_checksum'],db.dump(payload),checksum(payload),row['owner_user_id']))
    db.enqueue(c,row,kind='report',key=f'report:{revision_id}',payload={'results_revision_id':str(revision_id)})
    incidents.transition(c,row,'calculation','total','resolved')
    return results.read(c,revision_id)


def _written_scope(plan, result, partial, context, catalog, packet):
    """Глубина и ширина наблюдения выводятся отдельно от полноты навыка."""
    scope = plan['report_scope']
    require(scope['execution'] == plan['execution']['contract'], 'TOTAL_REPORT_SCOPE_MISMATCH')
    coverage = result['coverage']
    planned = coverage['cycle_plan']['indicator_assessments']
    program = coverage['cycle_plan']
    if 'complete_skills' in program:
        scored_cut = program['skills_with_score']
        skills = set(scored_cut['included_ids']) | set(scored_cut['missing_ids'])
        scored = set(scored_cut['included_ids'])
        full = set(program['complete_skills']['included_ids'])
    else:
        ids = set(planned['included_ids']) | set(planned['missing_ids'])
        skills = {s['skill_id'] for s in result['skill_outcomes']
                  if any(ids.intersection(c['required_indicator_ids']) for c in s['components'])}
        scored = {s['skill_id'] for s in result['skill_outcomes'] if 'score' in s}
        full = {s['skill_id'] for s in result['skill_outcomes'] if s['outcome'] == 'full_score'}
    competencies = {catalog[key]['competency_id'] for key in skills}
    with_data = {catalog[key]['competency_id'] for key in scored}
    context['assessment_plan'] = {
        'planned_pairs': sum(len(entry['targets']) for entry in plan['route']),
        'expected_pairs': packet['expected_pairs'], 'accepted_pairs': packet['accepted_pairs'],
        'skills_with_score': {'numerator': len(scored), 'denominator': len(skills)},
        'skills_complete': {'numerator': len(full), 'denominator': len(skills)},
        'competencies_with_data': {'numerator': len(with_data), 'denominator': len(competencies)},
    }
    context['full_m2'] = {'skills': len(catalog), 'components': coverage['full_m2']['components_with_score']['denominator']}
    notes = [
        {'code': 'written_coverage', 'message': scope['coverage'].format(
            observed=planned['numerator'], planned=planned['denominator'],
            total=coverage['full_m2']['indicator_assessments']['denominator'])},
        {'code': 'written_scope', 'message': scope['scope']},
    ]
    if scope['competency_id'] not in with_data:
        notes.append({'code': 'written_scope_missing', 'message': scope['missing']})
    if 'complete_skills' in program:
        context['assessment_plan'].update(
            {key: {part: program[key][part] for part in ('numerator', 'denominator')}
             for key in ('indicator_assessments', 'components_with_score', 'complete_components')})
        context['assessment_plan']['interpretation_notes'] = [note['message'] for note in notes]
    else:
        partial['limitation_reasons'].extend(notes)


def _partial(row,route,result,template):
    planned=len(route);presented=sum(bool(x['presented_at']) for x in route);closed=sum(bool(x['closed_at']) for x in route)
    completed=sum(bool(x['closed_at']) and x['reason'] in db.COMPLETED_AS_REASONS for x in route)
    progress = {'completed':completed,'closed':closed,'planned':planned,'presented':presented,
                'interrupted':presented-completed,'not_presented':planned-presented,
                'formula':'submitted AS / immutable Assessment plan route'}
    if submission.enabled(row['plan_json']):
        text = sum(x['reason'] == submission.TEXT for x in route)
        empty = sum(x['reason'] == submission.EMPTY for x in route)
        skipped = sum(x['reason'] == submission.SKIPPED for x in route)
        completed = text + empty
        progress.update(completed=completed, answers_submitted=text, empty_submissions=empty,
                        skipped=skipped, interrupted=presented-completed-skipped)
    complete=planned>0 and completed==planned
    full=result['coverage']['full_m2']['indicator_assessments'];plan=result['coverage']['cycle_plan']['indicator_assessments']
    program_scope = 'complete_skills' in result['coverage']['cycle_plan']
    codes=[]
    if not program_scope and plan['denominator']<full['denominator']:codes.append('plan_scope')
    if not complete:codes.append('collection_incomplete')
    if plan['numerator']<plan['denominator']:codes.append('observation_missing')
    text=template['partial_result']
    reasons = [{'code':x,'message':text['reasons'][x]} for x in codes]
    if progress.get('empty_submissions'):
        reasons.insert(0, {'code': 'no_answer_text', 'message': submission.ABSENCE_LABELS['no_answer_text'] + '.'})
    if submission.enabled(row['plan_json']) and progress['interrupted']:
        reasons.append({'code': 'interrupted', 'message': 'Оценка по прерванным ситуациям не выставлена.'})
    if progress.get('skipped'):
        reasons.append({'code': 'skipped', 'message': 'Оценка по пропущенным ситуациям не выставлена.'})
    from Api.m8_results import PROGRAM_PARTIAL_CONTRACT
    contract = PROGRAM_PARTIAL_CONTRACT if program_scope else 'm8-partial-result/1.1.0'
    return {'contract_version':contract,'is_incomplete':not complete,'plan_completed':complete,
        'plan_scope_limited':'plan_scope' in codes,'observation_limited':'observation_missing' in codes,
        'context_limited':False,'source_limited':False,'technical_failure':False,'close_reason':row['close_reason'],
        'progress':progress,'plan_revision_id':row['plan_checksum'],'limitation_reasons':reasons,
        'messages':{'title':text.get('completed_title','Оценка завершена') if complete else text['incomplete_title'],
                    'confirmed':text['confirmed'],'not_inferred':text['not_inferred']}}


def _presentation(skill,planned,template,route):
    copy=template['skill_result'];required={i for c in skill['components'] for i in c['required_indicator_ids']}
    included={i for c in skill['components'] for i in c['included_indicator_ids']};codes=[]
    if required-set(planned):codes.append('plan_scope')
    if skill['outcome']=='partial_score':codes.append('partial_composition')
    if skill['outcome']=='no_result':codes.append('no_justified_result')
    return {'outcome':skill['outcome'],'label':copy['outcomes'][skill['outcome']],
        'reasons':[{'code':x,'message':copy['reasons'][x]} for x in codes],
        'source_reason_codes':[],'required_indicator_ids':sorted(required),'included_indicator_ids':sorted(included),
        'missing_indicator_ids':sorted(required-included),'planned_indicator_ids':sorted(required&set(planned)),
        'remaining_plan_relevant':bool(required & {i for position in route if not position['closed_at'] for i in position['target_ids']})}


def _coverage_context(criteria,planned,result):
    return {'contract_version':'m8-coverage-context/1.0.0','not_a_score':True,
        'cycle_plan':{'numerator':len(planned),'denominator':len(criteria),'ratio':len(planned)/len(criteria) if criteria else None},
        'actual_trajectory':result['coverage']['full_m2'],
        'result_sufficiency':{'skill_outcomes':[{'skill_id':s['skill_id'],'outcome':s['outcome']} for s in result['skill_outcomes']]}}


def pending(c):
    from Api.assessment.one_reply import permitted_sql
    rows=c.execute(f"""SELECT a.assessment_id FROM assessments a WHERE a.status='collection_closed'
        AND {permitted_sql('a')}
        AND NOT EXISTS(SELECT 1 FROM m8_results r WHERE r.assessment_id=a.assessment_id)
        AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.assessment_id=a.assessment_id
            AND w.kind IN ('m6','m6_indicator') AND w.state IN ('queued','running'))
        AND NOT EXISTS(SELECT 1 FROM assessment_result_failures f WHERE f.assessment_id=a.assessment_id AND NOT f.retry_requested)
        ORDER BY a.assessment_id""").fetchall()
    for row in rows:
        try:
            with c.transaction():register(c,row['assessment_id'])
        except (ValueError,KeyError,OSError) as exc:
            c.execute('SELECT 1 FROM assessments WHERE assessment_id=%s FOR UPDATE',(row['assessment_id'],))
            if results.logical(c,row['assessment_id']):
                continue
            code=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
            c.execute('''INSERT INTO assessment_result_failures(assessment_id,error_code,errors_json)
                VALUES(%s,%s,jsonb_build_array(jsonb_build_object('error_code',%s::text,'at',clock_timestamp())))
                ON CONFLICT(assessment_id) DO UPDATE SET error_code=EXCLUDED.error_code,retry_requested=FALSE,
                errors_json=assessment_result_failures.errors_json||EXCLUDED.errors_json,occurred_at=clock_timestamp()''',
                (row['assessment_id'],code,code))
            incidents.transition(c,incidents.assessment_scope(c,row['assessment_id']),
                                 'calculation','total','failed',code=code)


def retry(c,identity):
    row=db.assessment(c,identity)
    require(results.logical(c,identity) is None,'TOTAL_ALREADY_REGISTERED')
    changed=c.execute("UPDATE assessment_result_failures SET retry_requested=TRUE WHERE assessment_id=%s RETURNING error_code",
                      (row['assessment_id'],)).fetchone()
    require(changed is not None,'TOTAL_NOT_RETRYABLE')
    if submission.enabled(row['plan_json']) and changed['error_code'] == 'M6_ACCEPTED_RESULT_MISSING':
        m6.recover_missing_results(c, row)
    incidents.transition(c,row,'calculation','total','recovering')
    return {'queued':True,'assessment_id':str(identity)}
