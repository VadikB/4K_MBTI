from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import routes
from Api.assessment import incidents


pytestmark = pytest.mark.e2e


def test_customer_direct_report_and_pdf_recheck_access(monkeypatch):
    report_id = uuid4()
    report = {"id": str(report_id), "owner_user_id": 10, "cycle_id": str(uuid4()),
              "audience": "assessee", "c67": {"skills": [], "limitations": [], "coverage": {},
              "reliability": {}, "descriptive": {"status": "ready", "summary": []}}}
    @contextmanager
    def connection():
        yield SimpleNamespace(commit=lambda: None, transaction=nullcontext)
    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token",
                        lambda token: SimpleNamespace(id={"selected": 20, "other": 21}[token]) if token in {"selected", "other"} else None)
    monkeypatch.setattr(routes.m8_report_access, "customer_can_read_report",
                        lambda _connection, report_id, user_id: user_id == 20)
    monkeypatch.setattr(routes.assessment_results, "read_report", lambda *_: report)
    monkeypatch.setattr(routes.m8_report_access, "customer_projection",
                        lambda value: {**value, "audience": "customer"})
    monkeypatch.setattr(incidents, "report_delivery", lambda *_args: None)
    monkeypatch.setattr(routes.m8_report_access, "record_access", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(routes.m8_results, "render_pdf", lambda value, *, audience: b"%PDF-synthetic")
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as client:
        url = f"/users/admin/m8-access/reports/{report_id}"
        assert client.get(url).status_code == 401
        client.cookies.set(routes.SESSION_COOKIE_NAME, "other")
        denied = client.get(url)
        assert denied.status_code == 403 and "skills" not in denied.text
        assert client.get(url + "/pdf").status_code == 403
        client.cookies.set(routes.SESSION_COOKIE_NAME, "selected")
        assert client.get(url).json()["audience"] == "customer"
        pdf = client.get(url + "/pdf")
        assert pdf.status_code == 200 and pdf.content == b"%PDF-synthetic"


def test_customer_list_parameters_and_retired_routes(monkeypatch):
    calls = []
    @contextmanager
    def connection():
        yield object()
    monkeypatch.setattr(routes, 'get_connection', connection)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token',
                        lambda token: SimpleNamespace(id=20) if token == 'admin' else None)
    def page(_connection, **kwargs):
        calls.append(kwargs)
        if kwargs['organization_id'] == 99:
            raise PermissionError('forbidden')
        return {'items': [], 'total': 0, 'page': kwargs['page'], 'page_size': kwargs['page_size'],
                'organization_id': 1, 'organizations': [{'id': 1, 'name': 'Организация'}], 'programs': []}
    monkeypatch.setattr(routes.m8_report_access, 'page_customer_reports', page)
    monkeypatch.setattr(routes, '_require_matching_session_user', lambda *_args: None)
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as client:
        url = '/users/admin/m8-access/reports'
        assert client.get(url).status_code == 401
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'admin')
        response = client.get(url, params={'organization_id': 1, 'query': 'Иван',
                                           'program': 'Пилот', 'status': 'ready', 'page': 2, 'page_size': 10})
        assert response.status_code == 200 and response.json()['total'] == 0
        assert calls[-1] == {'user_id': 20, 'organization_id': 1, 'query': 'Иван',
                             'program': 'Пилот', 'program_definition_id': None,
                             'status': 'ready', 'page': 2, 'page_size': 10}
        exact = client.get(url, params={'organization_id': 1, 'program_definition_id': 72})
        assert exact.status_code == 200 and exact.json()['organization_id'] == 1
        assert calls[-1]['program_definition_id'] == 72 and calls[-1]['program'] == ''
        assert client.get(url, params={'program_definition_id': 0}).status_code == 422
        assert client.get(url, params={'organization_id': 99}).status_code == 403
        assert client.get(url, params={'page': 0}).status_code == 422
        for path in ('/users/admin/reports', '/users/admin/reports.pdf',
                     '/users/admin/reports/123', '/users/admin/reports/123/expert.pdf'):
            assert client.get(path).status_code == 410
        assert client.post('/users/admin/reports/expert-group.zip').status_code == 410
        assert client.get('/users/20/assessment/123/report.pdf').status_code == 410


def test_public_api_and_pdf_share_compatible_copy_without_rewriting_c67(monkeypatch):
    from copy import deepcopy
    from io import BytesIO
    from pypdf import PdfReader

    report_id = uuid4()
    report = {"id": str(report_id), "cycle_id": str(uuid4()), "owner_user_id": 10,
              "program_name": "Контрольная HTTP программа", "collection_closed_at": "2026-11-17",
              "c67": {"template_version": "m8-basic-report/1.5.0", "skills": [
                  {"skill_id": "S", "skill_name": "HTTP навык", "outcome": "full_score",
                   "completeness": "full", "score": {"value": 0, "numerator": 0, "denominator": 1}}],
                  "limitations": ["Skill Level is not derived from numeric Score", "Сохранённое ограничение"],
                  "descriptive": {"status": "ready", "summary": [], "claims": []}}}
    original = deepcopy(report)
    @contextmanager
    def connection():
        yield SimpleNamespace(commit=lambda: None, transaction=nullcontext)
    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes, "_owned_saved_report", lambda *_args, **_kwargs: report)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", lambda _token: SimpleNamespace(id=20))
    monkeypatch.setattr(routes.m8_report_access, "customer_can_read_report", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(routes.assessment_results, "read_report", lambda *_args: report)
    monkeypatch.setattr(incidents, "report_delivery", lambda *_args: None)
    monkeypatch.setattr(routes.m8_report_access, "record_access", lambda *_args, **_kwargs: None)
    report["correction"] = None
    original["correction"] = None
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as client:
        for prefix in ("/users/assessment/m8", "/users/admin/m8-access"):
            url = f"{prefix}/reports/{report_id}"
            response = client.get(url)
            assert response.status_code == 200
            view = response.json()["c67"]
            assert view["skills"][0]["score"]["value"] == 0
            assert "Skill Level" not in response.text
            pdf = client.get(url + "/pdf")
            assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
            assert pdf.headers["content-disposition"] == f'attachment; filename="4k-report-{report_id}.pdf"'
            text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
            for message in view["limitations"] + ["Контрольная HTTP программа", "2026-11-17"]:
                assert message in text
    assert report == original


@pytest.mark.parametrize("channel", ["api", "pdf"])
@pytest.mark.parametrize("template_version", ["m8-basic-report/1.4.1", "m8-basic-report/1.5.0"])
@pytest.mark.parametrize("review_case", ["existing", "r1-word", "r1-number", "r2-interrupted"])
def test_report_disclosure_uses_recipient_for_saved_publication(monkeypatch, channel, template_version, review_case):
    from copy import deepcopy
    from io import BytesIO

    from pypdf import PdfReader

    from Api.assessment import assignment, submission, total
    from Api.m8_report_package import load_package

    report_id, assessment_id = uuid4(), uuid4()
    quote = "Сапфировую сверку вынес в отдельный журнал"
    repeated_quote = quote.replace(" ", "\r\n\t\u00a0", 1)
    fragment = "Шафрановую ведомость сверил с архивом"
    legacy = template_version.endswith("1.4.1")
    evidence = {} if legacy else {"bases": [{"fragments": [{"quote": fragment}]}]}
    remainder = "Срок 10:00. Бюджет 120 000 рублей."
    limitation = "Нет основания для общего результата."
    contaminant = repeated_quote if legacy else fragment
    explanation = f"Участник уточнил порядок. «{contaminant}». {remainder}"
    report = {
        "id": str(report_id), "assessment_id": str(assessment_id), "owner_user_id": 10,
        "results_revision_id": "frozen-revision", "program_name": "Специалист" if legacy else "Student",
        "c67": {
            "audience": "assessee", "template_version": template_version,
            "report_revision_no": 2, "results_revision_no": 1,
            "skills": [{"skill_id": "K1.1", "skill_name": "Коммуникация", "outcome": "full_score",
                        "score": {"value": 0, "numerator": 0, "denominator": 1}}],
            "coverage": {"cycle_plan": {"indicator_assessments": {"numerator": 1, "denominator": 2}}},
            "limitations": [limitation],
            "descriptive": {
                "status": "ready", "input": evidence, "summary": [repeated_quote, explanation],
                "claims": [{"kind": "quote", "text": quote, "skill_ids": ["K1.1"]},
                           {"kind": "explanation", "text": explanation, "skill_ids": ["K1.1"],
                            "limitations": [f"{limitation} {contaminant}", f"{limitation} {repeated_quote}"]},
                           {"kind": "quote", "text": "Бюджет"},
                           {"kind": "quote", "text": "0"}],
            },
        },
    }
    c67 = report["c67"]
    descriptive = c67["descriptive"]
    if review_case in {"r1-word", "r1-number"}:
        number = "712 459 836"
        short = "ВнутреннийУникальныйМаркер" if review_case == "r1-word" else number
        if review_case == "r1-word":
            left, right = ("«", "»") if legacy else ("„", "“")
        else:
            left, right = ('"', '"') if legacy else ("“", "”")
        quoted_short = f"{left}{short}{right}"
        allowed = f"В работе 3 заявки. Срок 10:00. Бюджет {number} рублей."
        displayed_short = short.replace(" ", "\u00a0")
        echo = f"Пример реплики: {left}{displayed_short}{right}. {allowed}"
        descriptive["summary"].append(echo)
        descriptive["claims"].append({"kind": "explanation", "text": echo, "skill_ids": ["K1.1"]})
        if legacy:
            descriptive["claims"].append({"kind": "quote", "text": short, "skill_ids": ["K1.1"]})
        else:
            evidence["bases"][0]["fragments"].append({"quote": short})
    elif review_case == "r2-interrupted":
        row = {"plan_json": {"execution": {"contract": "one_reply_v1"}, **submission.freeze()},
               "close_reason": "participant_finished", "plan_checksum": "frozen-plan"}
        route = [{"presented_at": True, "closed_at": True, "reason": submission.TEXT},
                 {"presented_at": True, "closed_at": True, "reason": "participant_finished"}]
        cuts = {"indicator_assessments": {"numerator": 1, "denominator": 2}}
        result = {"coverage": {"full_m2": cuts, "cycle_plan": cuts}}
        partial = total._partial(row, route, result, load_package()["template"])
        interrupted, = [reason for reason in partial["limitation_reasons"] if reason["code"] == "interrupted"]
        message = interrupted["message"]
        assert message == "Оценка по прерванным ситуациям не выставлена."
        c67["partial_result"] = partial
        c67["limitations"] += [reason["message"] for reason in partial["limitation_reasons"]]
        descriptive["claims"].append({"kind": "quote", "text": message, "skill_ids": ["K1.1"]})
        echo = f"Фрагмент реплики: «{message}»"
        descriptive["summary"].append(echo)
        descriptive["claims"].append({"kind": "explanation", "text": echo, "skill_ids": ["K1.1"],
                                      "limitations": [message]})

    frozen = deepcopy(report)
    accesses = []

    @contextmanager
    def connection():
        yield SimpleNamespace(commit=lambda: None, transaction=nullcontext)

    monkeypatch.setattr(routes, "get_connection", connection)
    sessions = {"owner": 10, "customer": 20, "outsider": 30, "former": 40}
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token",
                        lambda token: SimpleNamespace(id=sessions[token]) if token in sessions else None)
    monkeypatch.setattr(assignment, "schema_available", lambda _: True)
    monkeypatch.setattr(routes.assessment_results, "latest_report_id", lambda *_: report_id)
    monkeypatch.setattr(routes.assessment_results, "report_scope",
                        lambda *_: {"publishable": True, "owner_user_id": 10})
    monkeypatch.setattr(routes.assessment_results, "read_report", lambda *_: report)
    monkeypatch.setattr(routes.m8_report_access, "customer_can_read_report",
                        lambda _connection, *, report_id, user_id: user_id == 20)
    monkeypatch.setattr(routes.m8_report_access, "record_access",
                        lambda _connection, **event: accesses.append(event))
    monkeypatch.setattr(incidents, "report_delivery", lambda *_: None)

    suffix = "/pdf" if channel == "pdf" else ""
    customer_path = f"/users/admin/m8-access/reports/{report_id}{suffix}"
    current_path = f"/users/admin/m8-access/assessments/{assessment_id}/reports/latest"
    owner_path = f"/users/assessment/m8/reports/{report_id}{suffix}"
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.get(customer_path).status_code == 401
        for session in ("outsider", "former"):
            client.cookies.set(routes.SESSION_COOKIE_NAME, session)
            assert client.get(customer_path).status_code == 403
            assert client.get(current_path).status_code == 403
            assert client.get(owner_path).status_code == 403
        client.cookies.set(routes.SESSION_COOKIE_NAME, "owner")
        owner = client.get(owner_path)
        assert owner.status_code == 200
        client.cookies.set(routes.SESSION_COOKIE_NAME, "customer")
        assert client.get(current_path).json() == {"assessment_id": str(assessment_id), "id": str(report_id)}
        assert client.get(owner_path).status_code == 403
        customer_reads = [client.get(customer_path, params={"audience": "assessee"}) for _ in range(2)]
        for response in customer_reads:
            assert response.status_code == 200
            if channel == "pdf":
                contents = " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
            else:
                view = response.json()
                assert view["audience"] == "customer"
                assert view["results_revision_id"] == "frozen-revision"
                assert view["c67"]["skills"][0]["score"]["value"] == 0
                assert view["c67"]["coverage"] == frozen["c67"]["coverage"]
                contents = str(view)
            normalized = " ".join(contents.split())
            assert "Сапфировую" not in normalized and "Шафрановую" not in normalized
            assert remainder in normalized
            assert limitation in normalized
            if review_case in {"r1-word", "r1-number"}:
                visible = [normalized]  # Extracted PDF text.
                if channel == "api":
                    description = view["c67"]["descriptive"]
                    visible = [description["summary"][-1], description["claims"][-1]["text"]]
                for text in visible:
                    text = " ".join(text.split())
                    assert quoted_short not in text
                    if review_case == "r1-word":
                        assert short not in text
                    assert allowed in text
            elif review_case == "r2-interrupted":
                if channel == "pdf":
                    assert normalized.count(message) == 2  # Structured reason and server limitations.
                else:
                    public = view["c67"]
                    assert interrupted in public["partial_result"]["limitation_reasons"]
                    assert message in public["limitations"]
                    assert message not in str(public["descriptive"])
        if channel == "pdf":
            owner_contents = " ".join(page.extract_text() for page in PdfReader(BytesIO(owner.content)).pages)
            assert quote in " ".join(owner_contents.split())
        else:
            owner_descriptive = owner.json()["c67"]["descriptive"]
            owner_contents = " ".join(owner_descriptive["summary"])
            assert owner_descriptive["claims"][0]["text"] == quote
            assert all(claim["kind"] != "quote" for claim in customer_reads[0].json()["c67"]["descriptive"]["claims"])
            assert customer_reads[0].json() == customer_reads[1].json()
        if review_case in {"r1-word", "r1-number"}:
            assert quoted_short in " ".join(owner_contents.split())
        elif review_case == "r2-interrupted":
            assert echo in " ".join(owner_contents.split())

    assert report == frozen
    assert accesses == [{"report_id": report_id, "user_id": 20, "channel": channel}] * 2
