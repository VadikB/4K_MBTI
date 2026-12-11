"""Participant-safe projections of historical plan and dialogue records."""

def participant_trace(trace: dict) -> dict:
    """Only delivered dialogue/material; no execution envelope, hidden cards or AI reasoning."""
    if trace.get('status') in {'prepared', 'admitted', 'rejected'}:
        return {'assessment_situation_id': trace['assessment_situation_id'],
                'status': trace['status'], 'turns': [], 'events': []}
    return {'assessment_situation_id':trace['assessment_situation_id'],'status':trace['status'],
        'turns':[{**{k:x[k] for k in ('turn_id','sequence_no','speaker_type','speaker_id','content_text')},
                  'speaker_name':x.get('speaker_name')} for x in trace['turns']],
        'events':[{k:x[k] for k in ('event_id','event_type','sequence_no','material_id','payload_json')}
                  for x in trace['events'] if x['event_type'] in ('material_disclosed','mandatory_update')
                  and x['material_id'] != 'P00']}


def participant_plan(plan: dict) -> dict:
    """Do not disclose the accepted design's hidden observability/source material."""
    content = dict(plan.get('plan') or {})
    binding = content.pop('pilot_plan_binding', None)
    if content.pop("specialist_preparation_policy_ref", None) is not None:
        content.pop("route_coverage", None)
        content.pop("catalog", None)
    for key in ('route', 'catalog'):
        if any('profile_fit' in row for row in content.get(key, [])):
            content[key] = [{k: v for k, v in row.items() if k != 'profile_fit'} for row in content[key]]
    if binding:
        snapshot = binding['admission_snapshot']
        content['pilot_plan_ref'] = {
            'id': snapshot['artifact_id'], 'version': snapshot['artifact_version'],
            'snapshot_checksum': snapshot['snapshot_checksum'], 'binding_checksum': binding['binding_checksum'],
            'full_target_count': len(content['full_target_set']),
            'planned_target_count': len(content['planned_target_set']),
        }
        content['participant_notice'] = snapshot['participant_notice']
    return {**plan, 'plan': content}


def participant_presentation(result: dict) -> dict:
    """Projection of a start/next response; internal execution stays server-side."""
    presentation = result.get('presentation')
    if isinstance(result.get('plan'), dict) and isinstance(result['plan'].get('plan'), dict):
        result = {**result, 'plan': participant_plan(result['plan'])}
    if not presentation:
        return result
    return {**result, 'presentation': {k: v for k, v in presentation.items()
        if k in ('assessment_situation_id', 'status', 'participant_payload', 'idempotent')}}
