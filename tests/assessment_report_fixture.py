"""Controlled descriptive report transport; execution contract, not methodology acceptance."""
import json


class ControlledReportGateway:
    enabled=True

    def chat(self,messages,**kwargs):
        body=json.loads(messages[1]['content'])
        if 'candidate' in body:
            return json.dumps({kind+'_decisions':[{'index':n,'decision':'supported','reason_code':'CONTROLLED'}
                for n,_ in enumerate(body['candidate'][plural])] for kind,plural in [('claim','claims'),('summary','summary')]})
        basis=next(x for x in body['bases'] if x['fragments'])
        if 'limitation_catalog' in body:
            return json.dumps({'summary_claim_indexes': [], 'claims': [
                {'kind': 'quote', 'skill_ids': [basis['skill_id']], 'basis_refs': [basis['ref']],
                 'source_ref': basis['fragments'][0]['ref'], 'limitation_refs': [], 'context_refs': []}]},
                ensure_ascii=False)
        return json.dumps({'summary':[], 'claims':[{'kind':'quote','skill_ids':[basis['skill_id']],
            'basis_refs':[basis['ref']],'text':basis['fragments'][0]['quote'],'limitations':[],'context_refs':[]}]},ensure_ascii=False)
