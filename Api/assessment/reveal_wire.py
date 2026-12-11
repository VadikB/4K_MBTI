"""Lossless wire normalization against a frozen reveal and actual deliveries.

No event, author, audience, trigger, transfer or hidden material is inferred.
The original provider response remains in assessment_llm_attempts.
"""
from copy import deepcopy


def canonicalize(value, generated, history):
    audit=[]
    if not isinstance(value,dict) or not isinstance(value.get('events'),list):
        return value,audit
    result=deepcopy(value)
    rules={r['id']:r for r in generated['body']['events']}
    for index,event in enumerate(result['events']):
        if not isinstance(event,dict) or set(event)!={'id','author','recipients','items','basis','fragments'}:
            continue
        if not isinstance(event['id'],str):continue
        rule=rules.get(event['id'])
        if not rule or rule['kind']!='reveal':continue
        items=event['items'];fragments=event['fragments'];audience=event['recipients']
        if not (isinstance(items,list) and all(isinstance(x,str) for x in items)
                and len(set(items))==len(items) and set(items)<=set(rule['items'])
                and isinstance(fragments,dict) and set(fragments)<=set(items)
                and isinstance(audience,list) and all(isinstance(x,str) for x in audience)
                and isinstance(event['author'],str)):
            continue
        # A partial/changed fragment is never promoted to the full document.
        if any(text!=generated['items'].get(mid) for mid,text in fragments.items()):continue
        missing=set(rule['items'])-set(items)
        recipients=set(audience)|({event['author']}-{'system','participant'})
        if missing and (not recipients or any(not any(
                h['kind']=='material' and recipient in h['recipients']
                and h['payload'].get('material_id')==mid and h['payload'].get('complete',True)
                and h['payload'].get('text')==generated['items'][mid]
                for h in history) for recipient in recipients for mid in missing)):
            continue
        if items!=rule['items'] or fragments:
            audit.append({'event_index':index,'event_id':event['id'],
                'original_items':items,'canonical_items':rule['items'],
                'redundant_full_fragments':sorted(fragments),
                'already_delivered_items':sorted(missing)})
            event['items']=list(rule['items']);event['fragments']={}
    return result,audit
