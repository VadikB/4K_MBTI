"""Inventory reads only metadata and requires a decision for unfinished legacy assignments."""
from types import SimpleNamespace
from scripts.assessment_test_inventory import inventory,reference


def test_read_only_inventory_keeps_unfinished_and_unstarted_assignments_visible():
    queries=[]
    class Connection:
        def execute(self,query,params=()):
            query=' '.join(query.split());queries.append(query)
            assert query.startswith('SELECT ') and 'SELECT *' not in query
            assert all(x not in query for x in ('users','email','content_json','answers_json','history_json'))
            if 'information_schema.columns' in query:
                rows=[{'column_name':'status'}] if params[0] in {'m5_cycles','organization_assessment_assignments'} else []
            elif 'count(*)' in query:rows=[{'n':3}]
            elif 'FROM m5_cycles' in query:
                rows=[{'cycle_id':'opaque-cycle-'+str(i),'status':status,'assignment_id':i,'usage_scope':'assessment',
                    'target_set_checksum':'a'*64,'execution_manifest_checksum':'b'*64}
                    for i,status in [(1,'active'),(2,'collection_closed'),(3,'calculated')]]
            elif 'FROM organization_assessment_assignments' in query:rows=[{'id':i,'status':'active'} for i in range(1,5)]
            else:raise AssertionError(query)
            return SimpleNamespace(fetchall=lambda:rows,fetchone=lambda:rows[0] if rows else None)
    result=inventory(Connection())
    assert result['switch_gate']=='OWNER_DECISION_REQUIRED' and result['migration_applied'] is False
    assert len(result['unfinished_legacy_assessments'])==2
    assert result['unmapped_active_assignment_refs']==[reference('assignment',i) for i in (1,2,4)]
    assert result['assignments'][0]['ref']!='1'
