"""Inventory reads only metadata and requires a decision for an unbound active assignment."""
from scripts.assessment_test_inventory import inventory, reference


def test_read_only_inventory_keeps_unbound_active_assignments_visible():
    class QueryResult(list):
        def fetchone(self):
            return self[0]

    class Connection:
        def execute(self, query, params=()):
            query = ' '.join(query.split())
            assert query.startswith('SELECT ') and 'SELECT *' not in query
            assert all(value not in query for value in (
                'm5_cycles', 'user_sessions', 'email', 'content_json', 'answers_json', 'history_json',
            ))
            if 'FROM unnest' in query:
                rows = [{'name': name} for name in params[0]]
            elif 'count(*)' in query:
                rows = [{'n': 3}]
            elif 'FROM assessments' in query:
                rows = [{'assessment_id': 'synthetic-assessment', 'assignment_id': 3, 'status': 'planned',
                         'plan_checksum': 'a' * 64, 'program_checksum': 'b' * 64}]
            elif 'FROM organization_assessment_assignments' in query:
                rows = [{'id': i, 'status': status, 'active': status == 'active'}
                        for i, status in ((1, 'active'), (2, 'active'), (3, 'active'), (4, 'archived'))]
            elif 'FROM assessment_program_definitions' in query or 'FROM organization_assessment_source_bindings' in query:
                rows = []
            else:
                raise AssertionError(query)
            return QueryResult(rows)

    result = inventory(Connection())
    assert result['switch_gate'] == 'OWNER_DECISION_REQUIRED' and result['migration_applied'] is False
    assert result['unmapped_active_assignment_refs'] == [reference('assignment', i) for i in (1, 2)]
    assert result['assessments'][0]['ref'] == reference('assessment', 'synthetic-assessment')
