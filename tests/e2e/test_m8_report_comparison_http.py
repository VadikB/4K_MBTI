from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from Api import routes
from scripts.report_preview_fixture import saved_reports


pytestmark = pytest.mark.e2e


@pytest.fixture
def comparison_api(monkeypatch):
    owner = 18
    reports = {report['id']: report for report in saved_reports().values()}
    scopes = {
        report_id: {
            'assessment_id': report['assessment_id'], 'organization_id': 1,
            'owner_user_id': owner, 'publishable': True,
            'collection_closed_at': datetime.fromisoformat(report['collection_closed_at']),
            'report_id': report_id,
        }
        for report_id, report in reports.items()
    }
    history = []
    reads = []

    @contextmanager
    def connection():
        yield object()  # Any legacy SQL in the handler would fail against this boundary.

    def read_report(_connection, report_id):
        reads.append(str(report_id))
        return reports[str(report_id)]

    monkeypatch.setattr(routes, 'get_connection', connection)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token',
                        lambda token: SimpleNamespace(id=owner) if token == 'owner' else None)
    monkeypatch.setattr(routes.assessment_results, 'report_scope', lambda _c, report_id: scopes.get(str(report_id)))
    monkeypatch.setattr(routes.assessment_results, 'read_report', read_report)
    monkeypatch.setattr(routes.assessment_results, 'owned_history', lambda _c, _owner: history)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client, reports, scopes, history, reads


def _partial_pair(reports):
    return tuple(next(report for report in reports.values() if report['id'] == item['id'])
                 for item in (saved_reports()['partial-current'], saved_reports()['partial-previous']))


def test_exact_distinct_assessments_and_both_revision_references_in_json_and_pdf(comparison_api):
    client, reports, scopes, history, reads = comparison_api
    current, previous = _partial_pair(reports)
    before = deepcopy((current, previous))
    history.extend([scopes[current['id']], scopes[previous['id']]])
    base = f"/users/assessment/m8/reports/{current['id']}/comparison"
    suffix = f"?previous_report_id={previous['id']}"
    assert client.get(base + suffix).status_code == 401
    client.cookies.set(routes.SESSION_COOKIE_NAME, 'owner')
    response = client.get(base + suffix)
    assert response.status_code == 200
    comparison = response.json()
    assert reads == [current['id'], previous['id']]
    for key, report in [('current', current), ('previous', previous)]:
        assert comparison[key]['assessment_id'] == report['assessment_id']
        assert comparison[key]['report_id'] == report['id']
        assert comparison[key]['results_revision_id'] == report['results_revision_id']
    first = comparison['skills'][0]
    assert first['difference'] == .25
    assert first['previous_result']['outcome'] == first['current_result']['outcome'] == 'partial_score'
    assert client.get(base).json() == comparison
    reversed_response = client.get(f"/users/assessment/m8/reports/{previous['id']}/comparison",
                                   params={'previous_report_id': current['id']})
    assert reversed_response.status_code == 200
    assert reversed_response.json()['skills'][0]['difference'] == -.25
    pdf = client.get(base + '.pdf' + suffix)
    assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-')
    text = ' '.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
    assert '+0,25' in text and text.count('Результат по части навыка') == 2
    assert (current, previous) == before


@pytest.mark.parametrize(('override', 'expected'), [
    ({'owner_user_id': 92}, 403),
    ({'organization_id': 8}, 403),
    ({'publishable': False}, 403),
    (None, 404),
    ({'same_assessment': True}, 409),
])
def test_comparison_and_pdf_refuse_ineligible_pairs(comparison_api, override, expected):
    client, reports, scopes, _history, reads = comparison_api
    current, previous = _partial_pair(reports)
    if override is None:  # Legacy Report ID never reaches the Assessment reader.
        previous_id = str(uuid4())
    else:
        previous_id = previous['id']
        if 'same_assessment' in override:
            scopes[previous_id]['assessment_id'] = current['assessment_id']
        else:
            scopes[previous_id].update(override)
    client.cookies.set(routes.SESSION_COOKIE_NAME, 'owner')
    for ending in ('', '.pdf'):
        response = client.get(f"/users/assessment/m8/reports/{current['id']}/comparison{ending}",
                              params={'previous_report_id': previous_id})
        assert response.status_code == expected
        assert 'skills' not in response.json()
    assert reads == []


def test_pair_without_comparison_evidence_keeps_both_results(comparison_api):
    client, reports, _scopes, _history, _reads = comparison_api
    current, previous = _partial_pair(reports)
    current['c67']['provenance']['comparison_evidence'] = None
    previous['c67']['provenance']['comparison_evidence'] = None
    client.cookies.set(routes.SESSION_COOKIE_NAME, 'owner')
    response = client.get(f"/users/assessment/m8/reports/{current['id']}/comparison",
                          params={'previous_report_id': previous['id']})
    assert response.status_code == 200
    first = response.json()['skills'][0]
    assert first['difference'] is None
    assert first['previous'] == 1.5
    assert first['current'] == 1.75
