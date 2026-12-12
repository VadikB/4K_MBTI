"""Wire aliases cannot invent a disclosure or promote a partial transfer."""
from copy import deepcopy
import pytest
from Api.assessment.reveal_wire import canonicalize


def fixture():
 generated={'body':{'events':[{'id':'E','kind':'reveal','items':['M1','M2']}]},
            'items':{'M1':'Первый полный текст','M2':'Второй полный текст'}}
 value={'events':[{'id':'E','author':'actor','recipients':['participant'],
        'items':['M1','M2'],'fragments':{'M1':generated['items']['M1']},'basis':[{'history_id':'own'}]}]}
 history=[{'kind':'material','recipients':['participant','actor'],
           'payload':{'material_id':mid,'text':text,'complete':True}} for mid,text in generated['items'].items()]
 return value,generated,history


def test_full_text_alias_and_already_delivered_omission_are_audited_without_mutation():
 value,generated,history=fixture();value['events'][0]['items']=['M1'];original=deepcopy(value)
 result,audit=canonicalize(value,generated,history)
 assert result['events'][0]['items']==['M1','M2'] and result['events'][0]['fragments']=={}
 assert value==original and result['events'][0]['basis']==value['events'][0]['basis']
 assert audit==[{'event_index':0,'event_id':'E','original_items':['M1'],
                'canonical_items':['M1','M2'],'redundant_full_fragments':['M1'],'already_delivered_items':['M2']}]
 assert canonicalize(result,generated,history)==(result,[])


@pytest.mark.parametrize('defect',['hidden','partial_delivery','changed_delivery','partial_fragment','changed_fragment','transfer','foreign_item','duplicate_item'])
def test_unsafe_alias_is_left_for_strict_director_validation(defect):
 value,generated,history=fixture();event=value['events'][0];event['items']=['M1']
 if defect=='hidden':history[1]['recipients']=['actor']
 if defect=='partial_delivery':history[1]['payload']['complete']=False
 if defect=='changed_delivery':history[1]['payload']['text']='другой текст'
 if defect=='partial_fragment':event['fragments']['M1']='Первый'
 if defect=='changed_fragment':event['fragments']['M1']='выдумка'
 if defect=='transfer':generated['body']['events'][0]['kind']='transfer'
 if defect=='foreign_item':event['items'].append('foreign')
 if defect=='duplicate_item':event['items'].append('M1')
 assert canonicalize(value,generated,history)==(value,[])
