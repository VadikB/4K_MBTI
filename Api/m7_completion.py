from __future__ import annotations
from datetime import datetime,timedelta,timezone
import json
from uuid import UUID,uuid4

from Api.m5_case_runtime import checksum
from Api import m5_scenario_runtime
from Api import m5_cycle_runtime
from Api.m5_cycle_runtime import read_cycle
from Api import m7_completion_repository as repo
from Api.participant_dashboard import saved_cycle_plan

TERMINAL_CYCLE={'collection_closed','calculation_pending','calculated','failed'}

def _cycle(connection,cycle_id,lock=True):
    row=connection.execute('SELECT * FROM m5_cycles WHERE cycle_id=%s'+(' FOR UPDATE' if lock else ''),(UUID(str(cycle_id)),)).fetchone()
    if not row:raise ValueError('M7_CYCLE_NOT_FOUND')
    return dict(row)

def _effective_limit(connection,cycle):
    # One observation after the Cycle lock also bounds every open interval.
    observed_at=connection.execute('SELECT clock_timestamp() AS value').fetchone()['value']
    deadline=(cycle['started_at']+timedelta(seconds=int(cycle['calendar_window_seconds']))
              if cycle['started_at'] else None)
    budget_at=None;remaining=timedelta(seconds=int(cycle['time_budget_seconds']))
    rows=connection.execute("SELECT started_at,COALESCE(ended_at,%s) AS ended_at FROM m5_cycle_time_intervals WHERE cycle_db_id=%s AND interval_type='collecting' ORDER BY started_at,id",(observed_at,cycle['id'])).fetchall()
    for row in rows:
        duration=max(timedelta(0),row['ended_at']-row['started_at'])
        if duration>=remaining:
            budget_at=row['started_at']+remaining
            break
        remaining-=duration
    # Preserve the existing calendar priority only when both boundaries coincide.
    if deadline and observed_at>=deadline and (budget_at is None or deadline<=budget_at):
        return 'calendar_deadline',deadline
    if budget_at is not None:return 'time_budget',budget_at
    return None,None

def _finalize_as(connection,row,reason,key):
    status=row['status'];as_id=str(row['assessment_situation_id'])
    if status in {'closed','rejected'}:return None
    if status in {'prepared','admitted'}:
        m5_scenario_runtime.append_event(connection,as_db_id=row['id'],event_type='assessment_situation_not_presented',
            event_key=f'completion-not-presented:{key}',cause={'reason':reason,'from':status},payload={'status':'closed'})
        connection.execute("UPDATE m5_assessment_situations SET status='closed',closed_at=NOW() WHERE id=%s",(row['id'],))
        m5_scenario_runtime.append_event(connection,as_db_id=row['id'],event_type='assessment_situation_closed',
            event_key=f'completion-close:{key}',cause={'reason':reason,'from':status},payload={'status':'closed','presented':False})
        return None
    if status in {'active','paused'}:
        m5_scenario_runtime.transition(connection,assessment_situation_id=as_id,action='terminate',reason=reason,request_id=f'{key}:terminate')
        status='terminated'
    if status in {'terminated','scenario_ended'}:
        m5_scenario_runtime.transition(connection,assessment_situation_id=as_id,action='close',reason=reason,request_id=f'{key}:close')
    handoff=m5_scenario_runtime.build_c45(connection,as_id,mode='final')
    connection.execute("""INSERT INTO m7_finalization_outbox(assessment_situation_db_id,handoff_id,status)
        VALUES(%s,%s,'pending') ON CONFLICT(assessment_situation_db_id) DO NOTHING""",(row['id'],handoff['handoff_id']))
    return handoff


def finish_availability(connection, situation: dict) -> dict:
    """Ordinary Finish needs a permitting M7 decision for the last material.

    A delivered M7 question is not new assessee material. An accepted answer is;
    its interim must complete M6/M7 again. No persisted schema/state is added.
    """
    def result(allowed,reason):return {'allowed':allowed,'reason':reason}
    if situation['status']!='scenario_ended':return result(False,'SCENARIO_NOT_COMPLETED')
    as_db=situation['id']
    material=m5_scenario_runtime.latest_material_sequence(connection,as_db)
    handoff=connection.execute("""SELECT * FROM m5_c45_handoffs
        WHERE assessment_situation_db_id=%s AND mode='interim'
        ORDER BY boundary_sequence DESC,created_at DESC LIMIT 1""",(as_db,)).fetchone()
    if not handoff or handoff['boundary_sequence']<material:return result(False,'INTERIM_PENDING')
    decision=connection.execute("""SELECT d.status,d.input_json,d.explanation_json,q.question_turn_id,r.outcome AS response_outcome,
            c.payload_json,c.payload_hash,c.handoff_id,h.boundary_sequence,h.envelope_checksum
        FROM m7_clarification_decisions d
        JOIN m6_c54_revisions c ON c.id=d.c54_revision_id AND c.as_db_id=d.assessment_situation_db_id
        JOIN m5_c45_handoffs h ON h.handoff_id=c.handoff_id
        LEFT JOIN m7_clarification_responses r ON r.decision_id=d.id
        LEFT JOIN m7_clarification_deliveries q ON q.decision_id=d.id
        WHERE d.assessment_situation_db_id=%s AND c.mode='interim'
          AND c.id=(SELECT id FROM m6_c54_revisions WHERE as_db_id=%s AND mode='interim'
                    ORDER BY created_at DESC,id DESC LIMIT 1)
        ORDER BY h.boundary_sequence DESC,d.created_at DESC LIMIT 1""",(as_db,as_db)).fetchone()
    if not decision:return result(False,'INTERIM_PENDING')
    if (decision['handoff_id']!=handoff['handoff_id'] or decision['boundary_sequence']<material
            or decision['input_json'].get('handoff_id')!=str(handoff['handoff_id'])
            or decision['input_json'].get('boundary_sequence')!=handoff['boundary_sequence']):
        return result(False,'DECISION_STALE')
    from Api.assessment_configuration import definition_checksum
    if (checksum(handoff['envelope_json'])!=handoff['envelope_checksum']
            or definition_checksum(decision['payload_json'])!=decision['payload_hash']):
        return result(False,'ANALYSIS_FAILED')
    if decision['status']=='WAIT_TECHNICAL':return result(False,'WAIT_TECHNICAL')
    if decision['status']=='ASK':
        if not decision['question_turn_id']:return result(False,'QUESTION_PENDING')
        return result(decision['response_outcome'] in {'no_answer','refused'},
                      'CURRENT_DECISION' if decision['response_outcome'] in {'no_answer','refused'} else 'OPEN_ASK')
    permitting=(decision['status'] in {'NO_QUESTION','NEW_AS'} or
        (decision['status']=='STOP' and decision['explanation_json'].get('code')=='M7_CLARIFICATION_TIME_UNAVAILABLE'))
    return result(permitting,'CURRENT_DECISION' if permitting else 'DECISION_STOP')


def finish_current_situation(connection, *, cycle_id: str, key: str, initiated_by: int) -> dict:
    """Close one completed AS without closing its Cycle (W02 inter-case boundary)."""
    cycle = _cycle(connection, cycle_id)
    request_checksum=checksum({'action':'finish_situation'})
    prior=repo.existing(connection,cycle['id'],key,request_checksum)
    if prior:return {**prior,'idempotent':True}
    if cycle['status'] not in {'active', 'paused'}:
        raise ValueError('M7_CYCLE_NOT_ACTIVE')
    row = connection.execute(
        """SELECT s.* FROM m5_assessment_situations s
           JOIN m7_route_positions p ON p.current_as_db_id=s.id
           WHERE s.cycle_db_id=%s AND p.state='in_progress'
           ORDER BY p.position_no LIMIT 1 FOR UPDATE OF s""",
        (cycle['id'],),
    ).fetchone()
    if row is None:
        raise ValueError('M7_CURRENT_AS_NOT_FOUND')
    if row['status'] == 'closed':
        handoff = connection.execute(
            "SELECT handoff_id FROM m5_c45_handoffs WHERE assessment_situation_db_id=%s AND mode='final' ORDER BY created_at DESC LIMIT 1",
            (row['id'],),
        ).fetchone()
        result={"status": "between_situations", "assessment_situation_id": str(row['assessment_situation_id']),
                "handoff_id": str(handoff['handoff_id']) if handoff else None, "idempotent": True}
        connection.execute('INSERT INTO m7_completion_commands VALUES(%s,%s,%s,%s::jsonb,NOW())',
            (cycle['id'],key,request_checksum,json.dumps(result)))
        return result
    if cycle['status'] != 'active':
        raise ValueError('M7_CYCLE_NOT_ACTIVE')
    if row['status'] != 'scenario_ended':
        raise ValueError('M7_SCENARIO_NOT_COMPLETED')
    from Api.m7_clarification import _assert_answer_collection
    _assert_answer_collection(connection,dict(row))
    availability=finish_availability(connection,dict(row))
    if not availability['allowed']:
        raise ValueError('M7_CLARIFICATION_PENDING:'+availability['reason'])
    handoff = _finalize_as(connection, dict(row), 'user_finished_situation', key)
    session = connection.execute(
        "SELECT session_id FROM m5_cycle_sessions WHERE cycle_db_id=%s AND status='active' ORDER BY ordinal DESC LIMIT 1",
        (cycle['id'],),
    ).fetchone()
    if session:
        m5_cycle_runtime.transition_session(connection, session_id=str(session['session_id']),
                                            action='pause', reason='between_situations')
    result={"status": "between_situations", "assessment_situation_id": str(row['assessment_situation_id']),
            "handoff_id": str(handoff['handoff_id']) if handoff else None, "idempotent": False,
            "initiated_by": initiated_by}
    connection.execute('INSERT INTO m7_completion_commands VALUES(%s,%s,%s,%s::jsonb,NOW())',
        (cycle['id'],key,request_checksum,json.dumps(result)))
    return result

def _composition(connection,cycle):
    from Api.m7_route_replacement import replacement_metadata
    sessions=[dict(x) for x in connection.execute('SELECT * FROM m5_cycle_sessions WHERE cycle_db_id=%s ORDER BY ordinal',(cycle['id'],)).fetchall()]
    situations=[dict(x) for x in connection.execute("""SELECT s.id,s.assessment_situation_id,s.session_db_id,s.status,s.snapshot_json,s.scenario_ended_at,s.closed_at,
        h.handoff_id,h.envelope_checksum,h.boundary_sequence FROM m5_assessment_situations s
        LEFT JOIN LATERAL(SELECT * FROM m5_c45_handoffs x WHERE x.assessment_situation_db_id=s.id AND x.mode='final' ORDER BY x.created_at DESC LIMIT 1) h ON TRUE
        WHERE s.cycle_db_id=%s ORDER BY s.id""",(cycle['id'],)).fetchall()]
    replacement = replacement_metadata(connection, cycle['id'])
    dispositions = {item['assessment_situation_id']: item['disposition']
        for position in replacement['positions'] for item in position['history']}
    has_route = bool(replacement['positions'])
    for situation in situations:
        situation['route_disposition'] = dispositions.get(
            str(situation['assessment_situation_id']),
            'unattached_candidate' if has_route else 'legacy_current',
        )
    identity={'cycle_id':str(cycle['cycle_id']),'target_set_checksum':cycle['target_set_checksum'],
        'sessions':[{'session_id':str(x['session_id']),'ordinal':x['ordinal']} for x in sessions],
        'situations':[{'assessment_situation_id':str(x['assessment_situation_id']),'session_db_id':x['session_db_id'],
            'handoff_id':str(x['handoff_id']) if x['handoff_id'] else None,'handoff_checksum':x['envelope_checksum'],
            'route_disposition':x['route_disposition']} for x in situations], 'route': replacement}
    return sessions,situations,identity,checksum(identity)

def _create_c46(connection,cycle):
    sessions,situations,identity,composition_checksum=_composition(connection,cycle)
    intervals=[dict(x) for x in connection.execute('SELECT * FROM m5_cycle_time_intervals WHERE cycle_db_id=%s ORDER BY started_at,id',(cycle['id'],)).fetchall()]
    plan=connection.execute("""SELECT p.id,p.full_target_set_json,p.planned_target_set_json,p.observation_requirements_json,
        r.id AS revision_id,r.content_json FROM m7_cycle_plans p
        JOIN LATERAL(SELECT * FROM m7_plan_revisions WHERE plan_id=p.id ORDER BY revision_no DESC LIMIT 1) r ON TRUE
        WHERE p.cycle_db_id=%s""",(cycle['id'],)).fetchone()
    state=read_cycle(connection,str(cycle['cycle_id']))
    route_coverage = (plan['content_json'].get('route_coverage')
                      if plan and plan['content_json'].get('specialist_preparation_policy_ref') else None)
    payload={'schema_version':1,'contract':'C-46','message_version':'1.0','owner':'PM-04','consumer':'PM-06',
        'cycle':{'id':str(cycle['cycle_id']),'owner_user_id':cycle['owner_user_id'],'profile_ref':cycle['profile_ref_json'],
            'selected_role_ref':cycle['selected_role_ref_json'],'usage_scope':cycle['usage_scope']},
        'goal':(plan['content_json']['goal'] if plan else None),'full_target_set':(plan['full_target_set_json'] if plan else cycle['target_set_json']),
        'plan':({'id':str(plan['id']),'revision_id':str(plan['revision_id']),'planned_target_set':plan['planned_target_set_json'],
            'observation_requirements':plan['observation_requirements_json'],'untraversed_route':plan['content_json'].get('route',[]),
            'return_policy_snapshot':plan['content_json'].get('return_policy_snapshot'),'requirements_state':'pending',
            **({'route_coverage': route_coverage} if route_coverage is not None else {})} if plan else None),
        'composition':identity,'composition_checksum':composition_checksum,
        'sessions':[{'session_id':str(x['session_id']),'ordinal':x['ordinal'],'status':x['status'],'started_at':x['started_at'].isoformat() if x['started_at'] else None,
            'ended_at':x['ended_at'].isoformat() if x['ended_at'] else None,'close_reason':x['close_reason']} for x in sessions],
        'assessment_situations':[{'assessment_situation_id':str(x['assessment_situation_id']),'session_db_id':x['session_db_id'],'status':x['status'],
            'case_ref':x['snapshot_json']['case_ref'],'handoff_id':str(x['handoff_id']) if x['handoff_id'] else None,
            'handoff_checksum':x['envelope_checksum'],'boundary_sequence':x['boundary_sequence'],
            'route_disposition':x['route_disposition']} for x in situations], 'route': identity['route'],
        'time':{'budget_seconds':cycle['time_budget_seconds'],'calendar_window_seconds':cycle['calendar_window_seconds'],
            'parameter_sources':cycle['parameter_sources_json'],'started_at':cycle['started_at'].isoformat() if cycle['started_at'] else None,
            'deadline':state['calendar_deadline'].isoformat() if state['calendar_deadline'] else None,'consumed_seconds':state['consumed_seconds'],
            'intervals':[{'session_db_id':x['session_db_id'],'type':x['interval_type'],'started_at':x['started_at'].isoformat(),
                'ended_at':x['ended_at'].isoformat() if x['ended_at'] else None,'reason':x['reason']} for x in intervals]},
        'collection':{'status':cycle['status'],'closed_at':cycle['collection_closed_at'].isoformat() if cycle['collection_closed_at'] else None,
            'reason':cycle['close_reason']},'calculation':{'status':'pending','revision_ref':None},
        'coverage':{'opportunities':None,'indicator_assessments':None,'admissible_contributions':None,'components_with_score':None,'complete_components':None}}
    rid=uuid4();digest=checksum(payload)
    connection.execute("""INSERT INTO m7_c46_revisions(id,cycle_db_id,revision_no,status,composition_checksum,payload_json,payload_checksum)
        VALUES(%s,%s,1,'collection_snapshot',%s,%s::jsonb,%s) ON CONFLICT(cycle_db_id,revision_no) DO NOTHING""",
        (rid,cycle['id'],composition_checksum,json.dumps(payload,ensure_ascii=False),digest))
    return repo.read_c46(connection,cycle['id'])

def complete(connection,*,cycle_id,key,action,reason,initiated_by,participant_command=False):
    cycle=_cycle(connection,cycle_id);request={'action':action,'reason':reason};request_checksum=checksum(request)
    prior=repo.existing(connection,cycle['id'],key,request_checksum)
    if prior:return prior
    if participant_command and action=='interrupt_for_continuation':
        raise ValueError('M7_PARTICIPANT_MANUAL_CONTROL_NOT_ALLOWED')
    if cycle['status'] in TERMINAL_CYCLE:raise ValueError('M7_COLLECTION_CLOSED')
    if action not in {'complete','final_refusal','interrupt_for_continuation','time_limit'}:raise ValueError('M7_COMPLETION_ACTION_INVALID')
    effective_at=datetime.now(timezone.utc);limit_kind=None
    if action=='time_limit':
        limit_kind,effective_at=_effective_limit(connection,cycle)
        if not limit_kind:raise ValueError('M7_TIME_LIMIT_NOT_REACHED')
        reason=limit_kind
    sessions=connection.execute("SELECT * FROM m5_cycle_sessions WHERE cycle_db_id=%s AND status IN('prepared','active','paused','interrupted') ORDER BY ordinal FOR UPDATE",(cycle['id'],)).fetchall()
    current=dict(sessions[-1]) if sessions else None
    before={'cycle':cycle['status'],'session':current['status'] if current else None}
    has_route=connection.execute("SELECT 1 FROM m7_route_positions WHERE cycle_db_id=%s",(cycle['id'],)).fetchone()
    situations=connection.execute("""SELECT s.* FROM m5_assessment_situations s
        WHERE s.cycle_db_id=%s AND s.status NOT IN('closed','rejected')
          AND (%s=FALSE OR EXISTS(SELECT 1 FROM m7_route_position_as_history h
              WHERE h.assessment_situation_db_id=s.id AND h.disposition='current'))
        ORDER BY s.id FOR UPDATE""",(cycle['id'],bool(has_route))).fetchall()
    handoffs=[]
    for item in situations:
        from Api.m7_route_replacement import is_excluded
        if is_excluded(connection, int(item['id'])):
            continue
        handoff=_finalize_as(connection,dict(item),reason,key)
        if handoff:handoffs.append(str(handoff['handoff_id']))
    connection.execute("""UPDATE m7_route_positions p SET state='completed',updated_at=NOW()
        FROM m5_assessment_situations s WHERE p.current_as_db_id=s.id AND p.cycle_db_id=%s
        AND s.status IN('closed','terminated')""", (cycle['id'],))
    connection.execute('UPDATE m5_cycle_time_intervals SET ended_at=clock_timestamp() WHERE cycle_db_id=%s AND ended_at IS NULL',(cycle['id'],))
    if action=='interrupt_for_continuation':
        if not current or current['status'] not in {'active','paused'}:raise ValueError('M7_CONTINUATION_NOT_INTERRUPTED')
        connection.execute("UPDATE m5_cycle_sessions SET status='interrupted',ended_at=NOW(),close_reason=%s,updated_at=NOW() WHERE id=%s",(reason,current['id']))
        connection.execute("UPDATE m5_cycles SET status='interrupted',close_reason=%s,updated_at=NOW() WHERE id=%s",(reason,cycle['id']))
        snapshot={'cycle_id':str(cycle['cycle_id']),'session_id':str(current['session_id']),'profile_ref':cycle['profile_ref_json'],
            'target_set_checksum':cycle['target_set_checksum'],'intent':'continue','remaining_at_interrupt':read_cycle(connection,str(cycle['cycle_id']))['remaining_seconds']}
        intent_id=uuid4();connection.execute("""INSERT INTO m7_continuation_intents(id,cycle_db_id,interrupted_session_db_id,status,snapshot_json,snapshot_checksum,created_by)
            VALUES(%s,%s,%s,'pending',%s::jsonb,%s,%s)""",(intent_id,cycle['id'],current['id'],json.dumps(snapshot),checksum(snapshot),initiated_by))
        c46=None;after={'cycle':'interrupted','session':'interrupted'}
    else:
        if current:connection.execute("UPDATE m5_cycle_sessions SET status='completed',ended_at=COALESCE(ended_at,NOW()),close_reason=%s,updated_at=NOW() WHERE id=%s",(reason,current['id']))
        connection.execute("UPDATE m5_cycles SET status='collection_closed',collection_closed_at=NOW(),close_reason=%s,updated_at=NOW() WHERE id=%s",(reason,cycle['id']))
        cycle=_cycle(connection,cycle_id,lock=False);c46=_create_c46(connection,cycle);intent_id=None;after={'cycle':'collection_closed','session':'completed' if current else None}
    event_id=uuid4();boundary={'handoff_ids':handoffs,'limit_kind':limit_kind}
    connection.execute("""INSERT INTO m7_transition_events(id,cycle_db_id,session_db_id,event_type,reason,initiated_by,before_json,after_json,boundary_json,effective_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s)""",(event_id,cycle['id'],current['id'] if current else None,action,reason,initiated_by,json.dumps(before),json.dumps(after),json.dumps(boundary),effective_at))
    result={'cycle_id':str(cycle['cycle_id']),'event_id':str(event_id),'action':action,'reason':reason,'states':after,
        'final_handoff_ids':handoffs,'continuation_intent_id':str(intent_id) if intent_id else None,'c46_revision_id':str(c46['id']) if c46 else None,
        'processing_status':'pending' if handoffs else 'not_required'}
    connection.execute('INSERT INTO m7_completion_commands VALUES(%s,%s,%s,%s::jsonb,NOW())',(cycle['id'],key,request_checksum,json.dumps(result)))
    if action=='interrupt_for_continuation':
        from Api import cycle_review_publication, cycle_review_store

        marked_run = cycle_review_store.for_cycle(connection, cycle['id'])
        cycle_review_publication.queue_terminal(connection, marked_run, interrupted=True)
    return result

def create_additional_session(connection,*,cycle_id,intent_id,key,created_by):
    from Api.m5_cycle_runtime import create_session
    cycle=_cycle(connection,cycle_id);request_checksum=checksum({'intent_id':intent_id})
    prior=connection.execute('SELECT * FROM m7_additional_session_keys WHERE cycle_db_id=%s AND key=%s',(cycle['id'],key)).fetchone()
    if prior:
        if prior['request_checksum']!=request_checksum:raise ValueError('IDEMPOTENCY_CONFLICT')
        return dict(connection.execute('SELECT * FROM m5_cycle_sessions WHERE id=%s',(prior['session_db_id'],)).fetchone())
    intent=connection.execute("SELECT * FROM m7_continuation_intents WHERE id=%s AND cycle_db_id=%s FOR UPDATE",(UUID(intent_id),cycle['id'])).fetchone()
    if not intent or intent['status']!='pending':raise ValueError('M7_ADDITIONAL_SESSION_NOT_ALLOWED')
    if checksum(intent['snapshot_json'])!=intent['snapshot_checksum'] or intent['snapshot_json']['profile_ref']!=cycle['profile_ref_json'] or intent['snapshot_json']['target_set_checksum']!=cycle['target_set_checksum']:raise ValueError('COMPOSITION_MISMATCH')
    if cycle['status']!='interrupted' or not _effective_limit(connection,cycle)==(None,None):raise ValueError('M7_ADDITIONAL_SESSION_NOT_ALLOWED')
    session=create_session(connection,cycle_id=str(cycle['cycle_id']),created_by=created_by)
    connection.execute("UPDATE m7_continuation_intents SET status='consumed',consumed_at=NOW() WHERE id=%s",(intent['id'],))
    connection.execute('INSERT INTO m7_additional_session_keys VALUES(%s,%s,%s,%s)',(cycle['id'],key,request_checksum,session['id']))
    return session

def assert_participant_resume(connection, *, cycle, session, situation, resume_session):
    """Recover a persisted pause; a client reason never grants a new pause.

    Caller holds the Cycle lock. Session recovery uses its saved command and
    interval; AS-only recovery uses its saved transition. Return policy remains
    a separate check and is never treated as permission to resume.
    """
    denied = 'M7_PARTICIPANT_RESUME_NOT_ALLOWED'
    expected = 'paused' if resume_session else 'active'
    if (not session or not situation or cycle['status'] != expected
            or session['status'] != expected
            or situation['status'] not in ({'paused', 'scenario_ended'} if resume_session else {'paused'})):
        raise ValueError(denied)
    current = connection.execute("""SELECT 1 FROM m7_route_positions
        WHERE cycle_db_id=%s AND current_as_db_id=%s AND state='in_progress'""",
        (cycle['id'], situation['id'])).fetchone()
    if not current:
        raise ValueError(denied)
    if _effective_limit(connection,cycle) != (None,None):
        raise ValueError('M7_TIME_LIMIT_REACHED')
    from Api.m7_return_integration import reconcile_presence
    if reconcile_presence(connection, cycle_id=str(cycle['cycle_id']), owner_user_id=int(cycle['owner_user_id'])):
        raise ValueError('M7_RETURN_EXPLICIT_CONTINUE_REQUIRED')
    intervals = connection.execute("""SELECT interval_type,reason FROM m5_cycle_time_intervals
        WHERE cycle_db_id=%s AND session_db_id=%s AND ended_at IS NULL""",
        (cycle['id'], session['id'])).fetchall()
    if resume_session:
        if len(intervals) != 1 or intervals[0]['interval_type'] != 'authorized_pause':
            raise ValueError(denied)
        pause_reason = intervals[0]['reason']
        command = connection.execute("""SELECT request_checksum,result_json FROM m7_completion_commands
            WHERE cycle_db_id=%s AND result_json->>'action'='pause'
              AND result_json->>'session_id'=%s ORDER BY created_at DESC LIMIT 1""",
            (cycle['id'], str(session['session_id']))).fetchone()
        expected_as = str(situation['assessment_situation_id']) if situation['status']=='paused' else None
        if (not command or command['request_checksum'] != checksum({'action':'pause','reason':pause_reason})
                or command['result_json'].get('assessment_situation_id') != expected_as):
            raise ValueError(denied)
    else:
        if len(intervals) != 1 or intervals[0]['interval_type'] != 'collecting':
            raise ValueError(denied)
        pause_reason = None
    if situation['status']=='paused':
        event = connection.execute("""SELECT event_type,cause_json FROM m5_scenario_events
            WHERE assessment_situation_db_id=%s AND event_type IN
              ('interaction_paused','interaction_resumed','interaction_terminated','assessment_situation_closed')
            ORDER BY sequence_no DESC LIMIT 1""", (situation['id'],)).fetchone()
        if (not event or event['event_type'] != 'interaction_paused'
                or event['cause_json'].get('from') != 'active'
                or event['cause_json'].get('to') != 'paused'
                or not event['cause_json'].get('reason')
                or (resume_session and event['cause_json']['reason'] != pause_reason)):
            raise ValueError(denied)
        pause_reason = event['cause_json']['reason']
    if pause_reason == 'between_situations':
        raise ValueError(denied)


def control(connection,*,cycle_id,key,action,reason,initiated_by,participant_command=False):
    from Api.m5_cycle_runtime import transition_session
    cycle=_cycle(connection,cycle_id);request_checksum=checksum({'action':action,'reason':reason})
    prior=repo.existing(connection,cycle['id'],key,request_checksum)
    if prior:return prior
    if participant_command and action=='pause':
        raise ValueError('M7_PARTICIPANT_MANUAL_CONTROL_NOT_ALLOWED')
    if cycle['status'] in TERMINAL_CYCLE:raise ValueError('M7_COLLECTION_CLOSED')
    if action=='resume' and _effective_limit(connection,cycle)!=(None,None):
        # Expiry closes collection; it does not grant permission to resume.
        result=complete(connection,cycle_id=cycle_id,key=f'{key}:expiry',action='time_limit',reason='resume_after_limit',initiated_by=initiated_by)
        connection.execute('INSERT INTO m7_completion_commands VALUES(%s,%s,%s,%s::jsonb,NOW())',
            (cycle['id'],key,request_checksum,json.dumps(result)))
        return result
    session=connection.execute('SELECT * FROM m5_cycle_sessions WHERE cycle_db_id=%s ORDER BY ordinal DESC LIMIT 1 FOR UPDATE',(cycle['id'],)).fetchone()
    if not session:raise ValueError('M7_SESSION_NOT_FOUND')
    open_as=connection.execute("SELECT * FROM m5_assessment_situations WHERE session_db_id=%s AND status IN('active','paused') ORDER BY id DESC LIMIT 1 FOR UPDATE",(session['id'],)).fetchone()
    if participant_command:
        recovery_as = open_as or connection.execute("""SELECT * FROM m5_assessment_situations
            WHERE session_db_id=%s AND status='scenario_ended' ORDER BY id DESC LIMIT 1 FOR UPDATE""",
            (session['id'],)).fetchone()
        assert_participant_resume(connection,cycle=cycle,session=session,situation=recovery_as,resume_session=True)
    if open_as:
        m5_scenario_runtime.transition(connection,assessment_situation_id=str(open_as['assessment_situation_id']),action=action,reason=reason,request_id=f'{key}:{action}')
    saved=transition_session(connection,session_id=str(session['session_id']),action=action,reason=reason)
    if action=='resume':
        clarification_as=connection.execute("""SELECT * FROM m5_assessment_situations
            WHERE session_db_id=%s AND status='scenario_ended' ORDER BY id DESC LIMIT 1""",(session['id'],)).fetchone()
        if clarification_as:
            from Api.m7_clarification import sync_interim_wait
            sync_interim_wait(connection,dict(clarification_as))
    result={'cycle_id':cycle_id,'session_id':str(session['session_id']),'action':action,'cycle_status':'paused' if action=='pause' else 'active',
        'session_status':saved['status'],'assessment_situation_id':str(open_as['assessment_situation_id']) if open_as else None}
    connection.execute('INSERT INTO m7_completion_commands VALUES(%s,%s,%s,%s::jsonb,NOW())',(cycle['id'],key,request_checksum,json.dumps(result)))
    return result

def read_status(connection,cycle_id):
    cycle=_cycle(connection,cycle_id,lock=False);state=read_cycle(connection,cycle_id)
    latest=connection.execute('SELECT status FROM m7_c46_revisions WHERE cycle_db_id=%s ORDER BY revision_no DESC LIMIT 1',(cycle['id'],)).fetchone()
    plan = saved_cycle_plan(connection, cycle)
    completed, total = None, None
    if plan is not None:
        _, route = plan
        total = len(route)
        completed = connection.execute("""SELECT COUNT(*) AS completed FROM m7_route_positions
            WHERE cycle_db_id=%s AND state='completed'""", (cycle['id'],)).fetchone()['completed']
    return {'cycle_id':cycle_id,'collection_status':cycle['status'],'processing_status':('processing' if cycle['status']=='collection_closed' else cycle['status']),
        'remaining_seconds':state['remaining_seconds'],'calendar_deadline':state['calendar_deadline'],'close_reason':cycle['close_reason'],
        'c46_status':latest['status'] if latest else None,'can_continue':cycle['status'] in {'active','paused','interrupted'},
        'route_progress':{'completed':completed,'total':total}}

def read_c46(connection,cycle_id):
    cycle=_cycle(connection,cycle_id,lock=False);return repo.read_c46(connection,cycle['id'])

def reconcile_c46(connection,*,cycle_id,expected_composition_checksum,calculation_ref,coverage,skill_outcomes):
    cycle=_cycle(connection,cycle_id);current=repo.read_c46(connection,cycle['id'])
    _,_,identity,actual=_composition(connection,cycle)
    if expected_composition_checksum!=current['composition_checksum'] or actual!=current['composition_checksum']:
        raise ValueError('COMPOSITION_MISMATCH')
    if str(calculation_ref.get('cycle_id'))!=str(cycle['cycle_id']) or calculation_ref.get('composition_checksum')!=actual:
        raise ValueError('COMPOSITION_MISMATCH')
    required_coverage={'opportunities','indicator_assessments','admissible_contributions','components_with_score','complete_components'}
    if set(coverage)!=required_coverage:raise ValueError('C46_COVERAGE_CONTRACT_INVALID')
    allowed_outcomes={'full_score','partial_score','result_without_score','no_result'}
    if any(x.get('outcome') not in allowed_outcomes for x in skill_outcomes):raise ValueError('C46_SKILL_OUTCOME_INVALID')
    payload=dict(current['payload_json']);payload['composition']=identity;payload['calculation']={'status':'completed','revision_ref':calculation_ref}
    payload['coverage']=coverage;payload['skill_outcomes']=skill_outcomes
    revision=current['revision_no']+1;rid=uuid4()
    connection.execute("""INSERT INTO m7_c46_revisions(id,cycle_db_id,revision_no,status,composition_checksum,payload_json,payload_checksum,calculation_ref_json)
        VALUES(%s,%s,%s,'reconciled',%s,%s::jsonb,%s,%s::jsonb)""",(rid,cycle['id'],revision,actual,json.dumps(payload,ensure_ascii=False),checksum(payload),json.dumps(calculation_ref,ensure_ascii=False)))
    connection.execute("UPDATE m5_cycles SET status='calculated',updated_at=NOW() WHERE id=%s AND status IN('collection_closed','calculation_pending')",(cycle['id'],))
    return repo.read_c46(connection,cycle['id'])

def expire_due_cycles(connection,*,initiated_by=None):
    rows=connection.execute("SELECT cycle_id FROM m5_cycles WHERE status IN('active','paused','interrupted') ORDER BY id FOR UPDATE SKIP LOCKED").fetchall();results=[]
    for row in rows:
        try:
            with connection.transaction():
                cycle=_cycle(connection,str(row['cycle_id']))
                if _effective_limit(connection,cycle)!=(None,None):
                    results.append(complete(connection,cycle_id=str(row['cycle_id']),key='automatic-expiry',action='time_limit',reason='automatic',initiated_by=initiated_by or cycle['created_by']))
        except ValueError:
            continue
    return results
