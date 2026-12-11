"""Compatibility for persisted calculation revisions, without collection execution."""
import json
from uuid import UUID, uuid4
from Api.m5_case_runtime import checksum
from Api import m7_completion_repository as repo
from Api.assessment.history import _composition, read_c46

def _cycle(connection,cycle_id,lock=True):
    row=connection.execute('SELECT * FROM m5_cycles WHERE cycle_id=%s'+(' FOR UPDATE' if lock else ''),(UUID(str(cycle_id)),)).fetchone()
    if not row:raise ValueError('M7_CYCLE_NOT_FOUND')
    return dict(row)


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
