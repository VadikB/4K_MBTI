"""Адресный повтор через HTTP, на изолированной PostgreSQL и без внешнего LLM."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import auth_service, questionnaire_sources, routes, specialist_publication, web_session_service as sessions
from Api.assessment import incidents, passport, routes as assessment_routes, storage, worker
from Api.config import settings
from Api.llm.contracts import LlmCapacityError, LlmGatewayError
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from scripts.student_pilot_test_bundle import load_test_release, publish_test_release
from tests.assessment_assignment_fixtures import confirm_profile, create_assignment, payload, release_db, seed_baseline
from tests.integration.test_assessment_assignment_db import ROOT, _assert_frozen_mechanism, _controlled_as
from tests.integration.test_assessment_runtime_db import drain

pytestmark = pytest.mark.integration
SUPPORT = "/users/admin/support/preparation"
ORIGINAL = "Синтетический запрос участника о материалах"
EDITOR = "Несохранённый текст редактора"


def _publish(connection, program, publisher, participant):
    if program == "student":
        return publish_test_release(connection, load_test_release(), publisher=publisher,
                                    principal="p4k-s02-owned-test")
    profile = connection.execute("""SELECT assessment_configuration_id, role_profile_version_id
        FROM assessment_personalized_profiles WHERE user_id=%s""", (participant,)).fetchone()
    catalog = load_catalog(ROOT / CATALOG_PATH)
    return specialist_publication.publish(
        connection, publisher=publisher, baseline_configuration_id=profile["assessment_configuration_id"],
        role_id=profile["role_profile_version_id"],
        route=[{"id": case, "version": version} for case, version in catalog["cases"]],
        reason="P4K-61-S02, синтетическая проверка",
    )


def _assign_student(admin, base, participant):
    form = ROOT / "assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv"
    answers = questionnaire_sources.parse_csv(form.read_text(encoding="utf-8"))["answers"]
    answers["C01"].update(name="Учебная организация", organization_type="Университет",
                          activity_description="Учебные программы и совместные проекты")
    answers.pop("C02b", None)
    draft = payload(admin.post(base + "/questionnaire/preview", json={
        "channel": "product_form", "assignment_ref": "student-pilot",
        "idempotency_key": "s02-student-draft", "answers": answers,
    }), 201)
    payload(admin.post(base + f"/questionnaire/{draft['id']}/confirm", json={}))
    assignment = payload(admin.post(base + "/assessment-assignments", json={
        "user_ids": [participant], "assignment_ref": "student-pilot", "operation_id": "s02-student-assignment",
    }))
    return assignment["items"][0]["assignment_id"]


@pytest.fixture
def s02_open_first():
    return True


@contextmanager
def recovery_scenario(release_db, monkeypatch, *, program="specialist", open_first=True, owner_role="member",
                      prepare_first=True, specialist_publisher=None):
    if program == "specialist" and specialist_publisher is None:
        from tests.historical_specialist import before_retirement

        before_retirement(monkeypatch)
    clock = SimpleNamespace(now=datetime.now(timezone.utc))
    monkeypatch.setattr(storage, "now", lambda connection: clock.now)
    monkeypatch.setattr(worker.dispatcher, "notify", lambda: None)
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    for module in (routes, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    with release_db() as connection:
        operator, participant, organization, _, _ = seed_baseline(connection)
        connection.execute("UPDATE users SET full_name='Синтетический участник' WHERE id=%s", (participant,))
        if owner_role == "admin":
            connection.execute("""UPDATE organization_memberships SET role='admin',is_participant=TRUE
                WHERE organization_id=%s AND user_id=%s""", (organization, participant))
        administrator = connection.execute("""INSERT INTO users(email)
            VALUES('s02-organization-admin@example.test') RETURNING id""").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships
            (organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, administrator))
        publish = specialist_publisher if program == "specialist" and specialist_publisher is not None else _publish
        published = publish(connection, program, operator, participant)

    with ExitStack() as stack:
        def signed_in(user):
            app = FastAPI()
            app.include_router(routes.router)
            app.include_router(assessment_routes.router)
            client = stack.enter_context(TestClient(app))
            if user is not None:
                token = sessions.web_session_service.create_session(user)
                client.cookies.set(routes.SESSION_COOKIE_NAME, token)
            return client

        admin, owner, platform = (signed_in(actor) for actor in (administrator, participant, operator))
        base = f"/users/admin/organizations/{organization}"
        payload(platform.put(base + "/assessment-program", json={
            "program_definition_id": published["program_id"], "operation_id": "s02-connect",
        }))
        if program == "student":
            assignment = _assign_student(admin, base, participant)
            profile = {"answer_5": "Стажировка в библиотеке, сверял списки."}
        else:
            assignment = create_assignment(admin, organization, participant)
            profile = {
                "answer_1": "Проверяю заявки и рекомендую способ обработки.",
                "answer_2": "Сопоставляю данные и условия работы.",
                "answer_3": "Сроки и обещания подтверждает руководитель.",
            }
        confirm_profile(owner, participant, profile)
        prepared = payload(owner.post(f"/users/assessment/assignments/{assignment}/prepare"))
        identity = prepared["assessment_id"]
        with release_db() as connection:
            _assert_frozen_mechanism(storage.assessment(connection, identity)["plan_json"])
        url = f"/users/assessment/{identity}"
        prepared = None
        if prepare_first:
            prepared = payload(owner.post(url + "/runtime/prepare"))
            assert prepared["state"] == "preparing"
        if open_first:
            assert drain(release_db, provider=_controlled_as, at=clock.now) == 2
            prepared = payload(owner.post(url + "/runtime/commands", json={
                "request_id": "s02-start", "kind": "start", "expected_position": 0,
            }))
        yield SimpleNamespace(
            connect=release_db, clock=clock, identity=identity, organization=organization,
            assignment=assignment, admin=admin, owner=owner, platform=platform, operator=operator,
            participant=participant, signed_in=signed_in, url=url, current=prepared["current_situation"] if prepared else None,
        )


@pytest.fixture
def scenario(release_db, monkeypatch, request, s02_open_first):
    with recovery_scenario(release_db, monkeypatch, program=getattr(request, "param", "specialist"),
                           open_first=s02_open_first) as assigned:
        yield assigned


def _work(scenario, position, kind):
    with scenario.connect() as connection:
        return connection.execute("""SELECT w.* FROM assessment_work w
            JOIN assessment_situations s ON s.situation_id=w.situation_id
            WHERE w.assessment_id=%s AND s.position=%s AND w.kind=%s ORDER BY w.created_at DESC LIMIT 1""",
            (scenario.identity, position, kind)).fetchone()


def _at_capacity(*_):
    raise LlmCapacityError("Синтетический временный отказ", sent={})


def _fail(scenario, work, provider=_at_capacity):
    for _ in range(3):
        job = _process(scenario, work, provider=provider)
        scenario.clock.now += timedelta(seconds=3)
        with scenario.connect() as connection:
            state = connection.execute("SELECT state FROM assessment_work WHERE id=%s", (work["id"],)).fetchone()
        if state["state"] == "failed":
            return job
    pytest.fail("Синтетическая работа не достигла терминального отказа")


def _process(scenario, work, provider=_controlled_as):
    with scenario.connect() as connection:
        job = worker.claim(connection, work["id"], at=scenario.clock.now)
    assert job is not None
    worker.process(scenario.connect, job, provider, at=scenario.clock.now)
    return job


def _accept_turn(scenario):
    situation = scenario.current
    return payload(scenario.owner.post(scenario.url + "/runtime/commands", json={
        "request_id": "s02-original-turn", "kind": "turn", "expected_position": 0,
        "situation_id": situation["situation_id"], "expected_revision": situation["revision"],
        "recipients": situation["default_recipients"] or ["participant"], "text": ORIGINAL,
    }))


def _card(scenario, work):
    items = payload(scenario.platform.get(SUPPORT, params={"organization_id": scenario.organization}))["items"]
    item, = (item for item in items if item.get("diagnosis", {}).get("work_id") == str(work["id"]))
    return payload(scenario.platform.get(SUPPORT + "/" + item["reference"]))


def _target(work):
    result = {"work_id": str(work["id"]), "situation_id": str(work["situation_id"]),
              "failure_version": work["attempt"]}
    if work["action_id"]:
        result["action_id"] = str(work["action_id"])
    return result


def _operator_request(scenario, work, request_id):
    card = _card(scenario, work)
    path = f"{scenario.url}/work/{work['id']}/retry"
    found, = (action for action in card["operator_actions"] if action["path"] == path)
    assert found["method"] == "POST"
    return path, {"problem_reference": card["reference"], **_target(work), "request_id": request_id}


def _participant_request(scenario, work, request_id, *, explicit):
    body = {"request_id": request_id, "kind": "retry", "expected_position": 0,
            "expected_revision": scenario.current["revision"] + 1,
            "situation_id": scenario.current["situation_id"], "turn_id": str(uuid4()),
            "text": EDITOR, "recipients": ["participant"]}
    if explicit:
        body.update(_target(work))
    return scenario.url + "/runtime/commands", body


def _current_snapshot(scenario):
    with scenario.connect() as connection:
        row = storage.assessment(connection, scenario.identity)
        current = storage.current(connection, row)
        history = storage.history(connection, current["situation_id"])
        intervals = connection.execute("""SELECT * FROM assessment_clock_intervals
            WHERE assessment_id=%s ORDER BY id""", (scenario.identity,)).fetchall()
        actions = connection.execute("""SELECT id,state,request_json FROM assessment_actions
            WHERE assessment_id=%s ORDER BY id""", (scenario.identity,)).fetchall()
        return row, current, history, intervals, actions


@pytest.mark.parametrize("scenario,foreground_first", [
    ("specialist", False), ("specialist", True), ("student", False), ("student", True),
], indirect=["scenario"])
def test_current_and_background_work_recover_independently(scenario, foreground_first):
    accepted = _accept_turn(scenario)
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    _process(scenario, _work(scenario, 1, "prepare"))
    background = _fail(scenario, _work(scenario, 1, "review"))
    current_path, current_body = _participant_request(scenario, current, "s02-current", explicit=foreground_first)
    next_path, next_body = _operator_request(scenario, background, "s02-background")
    first, second = (current, background) if foreground_first else (background, current)

    for work in (first, second):
        before = _current_snapshot(scenario)
        if work is background:
            receipt = payload(scenario.platform.post(next_path, json=next_body))["recovery_receipt"]
            assert receipt["work_id"] == str(background["id"]) and receipt["status"] == "queued"
            assert _current_snapshot(scenario) == before
            assert _card(scenario, background)["recovery"]["label"] == "Повтор поставлен"
            with scenario.connect() as connection:
                job = worker.claim(connection, background["id"], at=scenario.clock.now)
            assert job["attempt"] == background["attempt"] + 1
            assert _card(scenario, background)["recovery"]["label"] == "Выполняется"
            worker.process(scenario.connect, job, _controlled_as, at=scenario.clock.now)
            assert _current_snapshot(scenario) == before
            restored = payload(scenario.platform.get(SUPPORT + "/" + next_body["problem_reference"]))
            assert restored["recovery"]["label"] == "Восстановлено"
        else:
            response = payload(scenario.owner.post(current_path, json=current_body))
            assert response["recovery_receipt"]["work_id"] == str(current["id"])
            assert response["pending_action"]["id"] == accepted["action_id"]
            _process(scenario, current)
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)

    row, situation, history, _, actions = _current_snapshot(scenario)
    assert row["position"] == 0 and situation["state"] == "active"
    original, = (entry for entry in history if entry["kind"] == "turn" and entry["author"] == "participant")
    assert original["text"] == ORIGINAL and original["recipients"] == current["payload"]["recipients"]
    original_action, = (entry for entry in actions if str(entry["id"]) == accepted["action_id"])
    assert original_action["state"] == "completed" and original_action["request_json"]["text"] == ORIGINAL
    assert EDITOR not in str(history)
    initial_materials = [entry for entry in scenario.current["history"] if entry["kind"] == "material"]
    participant_materials = [entry for entry in history
                             if entry["kind"] == "material" and "participant" in entry["recipients"]]
    assert [entry["id"] for entry in participant_materials] == [entry["id"] for entry in initial_materials]
    assert _work(scenario, 1, "review")["state"] == "completed"
    with scenario.connect() as connection:
        assert connection.execute("""SELECT state,presented_at FROM assessment_situations
            WHERE situation_id=%s""", (background["situation_id"],)).fetchone() == {"state": "ready", "presented_at": None}


@pytest.mark.parametrize("mixed_roles", [False, True])
def test_concurrent_retries_keep_one_restart_safe_receipt_per_terminal_failure(scenario, mixed_roles):
    accepted = _accept_turn(scenario)
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    op_path, op_body = _operator_request(scenario, current, "s02-race-operator")
    if mixed_roles:
        other_client, other_user = scenario.owner, scenario.participant
        other_path, other_body = _participant_request(scenario, current, "s02-race-owner", explicit=True)
    else:
        other_user = scenario.operator
        other_client = scenario.signed_in(other_user)
        other_path, other_body = op_path, {**op_body, "request_id": "s02-other-tab"}
    calls = [(scenario.platform, scenario.operator, op_path, op_body),
             (other_client, other_user, other_path, other_body)]
    start = Barrier(2, timeout=10)

    def send(call):
        client, _, path, body = call
        start.wait()
        return client.post(path, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, calls))
    assert sorted(response.status_code for response in responses) == [200, 409]
    index = next(i for i, response in enumerate(responses) if response.status_code == 200)
    _, actor, path, body = calls[index]
    receipt = responses[index].json()["recovery_receipt"]
    restarted_client = scenario.signed_in(actor)
    assert payload(restarted_client.post(path, json=body))["recovery_receipt"] == receipt
    assert restarted_client.post(path, json={**body, "failure_version": current["attempt"] + 1}).status_code == 409

    with scenario.connect() as connection:
        queued = connection.execute("SELECT state,attempt_token FROM assessment_work WHERE id=%s",
                                    (current["id"],)).fetchone()
        assert queued == {"state": "queued", "attempt_token": None}
        assert connection.execute("SELECT count(*) AS n FROM assessment_recovery_receipts WHERE work_id=%s",
                                  (current["id"],)).fetchone()["n"] == 1
    worker.process(scenario.connect, current, _controlled_as, at=scenario.clock.now)
    assert _work(scenario, 0, "dialogue")["state"] == "queued"
    renewed = _fail(scenario, _work(scenario, 0, "dialogue"))
    assert renewed["attempt"] > current["attempt"]
    status = _card(scenario, renewed)["recovery"]
    assert status["label"] == "Новый отказ" and status["reason"]
    assert payload(restarted_client.post(path, json=body))["recovery_receipt"] == receipt
    assert scenario.platform.post(op_path, json={**op_body, "request_id": "s02-stale-terminal"}).status_code == 409
    fresh_path, fresh_body = _operator_request(scenario, renewed, "s02-new-terminal")
    assert payload(scenario.platform.post(fresh_path, json=fresh_body))["recovery_receipt"]["failure_version"] == renewed["attempt"]
    assert payload(scenario.owner.get(scenario.url + "/runtime"))["pending_action"]["id"] == accepted["action_id"]


def test_retry_rejects_stale_participant_scope_and_operator_cross_binding(scenario):
    _accept_turn(scenario)
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    background = _fail(scenario, _work(scenario, 1, "prepare"))
    op_path, op_body = _operator_request(scenario, current, "s02-mixed-target")
    before = _current_snapshot(scenario)
    assert scenario.signed_in(None).post(op_path, json=op_body).status_code == 401
    assert scenario.admin.post(op_path, json=op_body).status_code == 403
    assert scenario.owner.post(op_path, json=op_body).status_code == 403
    assert scenario.platform.post(op_path, json={
        **op_body, "problem_reference": _card(scenario, background)["reference"],
    }).status_code == 409
    assert scenario.platform.post(op_path, json={
        **op_body, "situation_id": str(background["situation_id"]),
    }).status_code == 409
    assert scenario.platform.post(op_path, json={**op_body, "action_id": str(uuid4())}).status_code == 409

    path, body = _participant_request(scenario, current, "s02-stale-owner", explicit=False)
    assert scenario.admin.post(path, json=body).status_code == 404
    for invalid in (
        {**body, "expected_position": 1},
        {**body, "expected_revision": body["expected_revision"] + 1},
        {**body, "situation_id": str(background["situation_id"])},
        {**body, **_target(background)},
    ):
        response = scenario.owner.post(path, json=invalid)
        assert response.status_code == 409, response.text
        assert response.json()["runtime"]["current_situation"]["situation_id"] == scenario.current["situation_id"]
        assert ORIGINAL not in str(response.json().get("detail")) and "attempt_token" not in response.text
    assert _current_snapshot(scenario) == before
    assert _work(scenario, 0, "dialogue")["state"] == _work(scenario, 1, "prepare")["state"] == "failed"
    payload(scenario.owner.post(path, json=body))
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    assert scenario.owner.post(path, json={**body, "request_id": "s02-background-only"}).status_code == 409
    assert _work(scenario, 1, "prepare")["state"] == "failed"


def test_retry_with_two_current_failed_works_is_ambiguous(scenario):
    _accept_turn(scenario)
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    with scenario.connect() as connection:
        row = storage.assessment(connection, scenario.identity)
        work = storage.enqueue(connection, row, kind="dialogue", key="s02-fixture-second-current-work",
                               payload=current["payload"], situation_id=current["situation_id"],
                               action_id=current["action_id"])
    second = _fail(scenario, work)
    before = _current_snapshot(scenario)
    path, body = _participant_request(scenario, current, "s02-ambiguous-owner", explicit=False)
    response = scenario.owner.post(path, json=body)
    assert response.status_code == 409, response.text
    assert response.json()["runtime"]["current_situation"]["situation_id"] == scenario.current["situation_id"]
    assert _current_snapshot(scenario) == before
    with scenario.connect() as connection:
        states = connection.execute("SELECT state FROM assessment_work WHERE id=ANY(%s)",
                                    ([current["id"], second["id"]],)).fetchall()
        assert states == [{"state": "failed"}, {"state": "failed"}]


@pytest.mark.parametrize("reason", ["expired", "revoked", "closed", "missing_source", "missing_package"])
def test_operator_cannot_recover_unavailable_work(scenario, monkeypatch, tmp_path, reason):
    _accept_turn(scenario)
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    path, body = _operator_request(scenario, current, "s02-unavailable")
    if reason == "expired":
        scenario.clock.now += timedelta(days=4)
    elif reason == "revoked":
        with scenario.connect() as connection:
            connection.execute("""UPDATE organization_assessment_assignments
                SET status='revoked',revoked_at=%s WHERE id=%s""",
                (scenario.clock.now, scenario.assignment))
    elif reason == "closed":
        payload(scenario.owner.post(scenario.url + "/runtime/commands", json={
            "request_id": "s02-finish", "kind": "finish", "expected_position": 0,
        }))
    elif reason == "missing_source":
        with scenario.connect() as connection:
            connection.execute("UPDATE assessment_work SET payload=payload-'text' WHERE id=%s", (current["id"],))
    else:
        monkeypatch.setattr(passport, "PACKAGE", tmp_path / "missing" / passport.PACKAGE.name)
    before = _current_snapshot(scenario)
    previous_state = _work(scenario, 0, "dialogue")["state"]
    response = scenario.platform.post(path, json=body)
    assert response.status_code == 409, response.text
    assert ORIGINAL not in response.text and "attempt_token" not in response.text
    assert _current_snapshot(scenario) == before
    assert _work(scenario, 0, "dialogue")["state"] == previous_state
    if reason == "expired":
        ended = payload(scenario.owner.get(scenario.url + "/runtime"))
        assert ended["waiting_for_result"] and ended["close_reason"] == "calendar_deadline"


def test_character_recovery_only_runs_missing_response(scenario):
    accepted = _accept_turn(scenario)
    dialogue = _work(scenario, 0, "dialogue")
    _process(scenario, dialogue)
    character = _fail(scenario, _work(scenario, 0, "character"))
    before = _current_snapshot(scenario)
    path, body = _operator_request(scenario, character, "s02-character")
    receipt = payload(scenario.platform.post(path, json=body))["recovery_receipt"]
    assert receipt["action_id"] == accepted["action_id"]
    _process(scenario, character)
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    _, _, history, _, _ = _current_snapshot(scenario)
    added = history[len(before[2]):]
    reply, = (entry for entry in added if entry["kind"] == "turn")
    assert reply["author"] == character["payload"]["actor"]
    assert reply["text"] == "Управляемая реплика для проверки диалога."
    assert not [entry for entry in added if entry["kind"] == "material"]
    with scenario.connect() as connection:
        source = connection.execute("SELECT attempt,state FROM assessment_work WHERE id=%s",
                                    (dialogue["id"],)).fetchone()
        assert source == {"attempt": 1, "state": "completed"}


def test_participant_receipt_requires_active_assignment(scenario):
    _accept_turn(scenario)
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    path, body = _participant_request(scenario, current, "s02-before-revoke", explicit=True)
    assert payload(scenario.owner.post(path, json=body))["recovery_receipt"]["request_id"] == body["request_id"]
    with scenario.connect() as connection:
        connection.execute("""UPDATE organization_assessment_assignments
            SET status='revoked',revoked_at=%s WHERE id=%s""", (scenario.clock.now, scenario.assignment))
    for request in (body, {**body, "request_id": "s02-after-revoke"}):
        response = scenario.owner.post(path, json=request)
        assert response.status_code == 404, response.text
        assert "recovery_receipt" not in response.json()


def test_new_failure_shows_new_safe_reason_and_preserves_original_diagnosis(scenario):
    _process(scenario, _work(scenario, 1, "prepare"))
    original = _fail(scenario, _work(scenario, 1, "review"))
    original_card = _card(scenario, original)
    assert original_card["diagnosis"]["error_code"] == "AS_REVIEW_PROVIDER_TEMPORARY"
    path, body = _operator_request(scenario, original, "s02-distinct-failure")
    payload(scenario.platform.post(path, json=body))

    def malformed_review(messages, job):
        response = _controlled_as(messages, job)
        return {**response, "content": "Синтетический неразбираемый ответ рецензента"}

    renewed = _fail(scenario, _work(scenario, 1, "review"), provider=malformed_review)
    updated = _card(scenario, renewed)
    latest = updated["history"][-1]["diagnosis"]
    assert latest["error_code"] == "AS_REVIEW_JSON_INVALID"
    assert updated["diagnosis"] == original_card["diagnosis"]
    assert latest["reason"] != updated["diagnosis"]["reason"]
    assert updated["recovery"]["label"] == "Новый отказ"
    assert updated["recovery"]["reason"] == latest["reason"]
    assert "Синтетический неразбираемый ответ рецензента" not in str(updated)


def test_retry_failure_reports_its_own_reason_before_diagnostic_delivery(scenario, monkeypatch):
    def denied(*_):
        raise LlmGatewayError("Синтетический отказ в доступе", sent={}, provider={"http_status": 403})

    def malformed_review(messages, job):
        response = _controlled_as(messages, job)
        return {**response, "content": "Синтетический неразбираемый ответ рецензента"}

    _process(scenario, _work(scenario, 1, "prepare"))
    original = _fail(scenario, _work(scenario, 1, "review"), provider=denied)
    original_card = _card(scenario, original)
    assert original_card["diagnosis"]["error_code"] == "AS_REVIEW_PROVIDER_FAILED"
    assert original_card["diagnosis"]["http_status"] == 403
    assert "отказ в доступе" in original_card["operator_actions"][0]["warning"]
    path, body = _operator_request(scenario, original, "s02-delayed-diagnostic")
    card_path = SUPPORT + "/" + original_card["reference"]

    with monkeypatch.context() as delayed_delivery:
        delayed_delivery.setattr(incidents, "deliver", lambda connection: None)
        receipt = payload(scenario.platform.post(path, json=body))["recovery_receipt"]
        renewed = _fail(scenario, _work(scenario, 1, "review"), provider=malformed_review)
        assert renewed["attempt"] > receipt["failure_version"]
        stale = payload(scenario.platform.get(card_path))

    assert stale["diagnosis"] == original_card["diagnosis"]
    assert stale["history"] == original_card["history"]
    assert stale["recovery"]["state"] == "failed_again"
    assert stale["recovery"]["reason"] == "Заключение рецензента не удалось прочитать в формате JSON"
    action, = stale["operator_actions"]
    assert action["target"]["failure_version"] == renewed["attempt"]
    assert "warning" not in action

    with scenario.connect() as connection:
        incidents.deliver(connection)
    delivered = payload(scenario.platform.get(card_path))
    assert delivered["diagnosis"] == original_card["diagnosis"]
    assert [event["outcome"] for event in delivered["history"]] == ["failed", "recovering", "failed"]
    latest = delivered["history"][-1]["diagnosis"]
    assert latest["error_code"] == "AS_REVIEW_JSON_INVALID"
    assert delivered["recovery"]["reason"] == stale["recovery"]["reason"] == latest["reason"]
    assert "Синтетический неразбираемый ответ рецензента" not in str(delivered)


def test_revocation_during_provider_call_discards_retry_result(scenario):
    _accept_turn(scenario)
    _process(scenario, _work(scenario, 0, "dialogue"))
    failed = _fail(scenario, _work(scenario, 0, "character"))
    path, body = _operator_request(scenario, failed, "s02-revoke-during-provider")
    payload(scenario.platform.post(path, json=body))
    before = _current_snapshot(scenario)[2]

    def revoke_during_response(messages, job):
        # A legacy revocation can still be present when an in-flight response is applied.
        with scenario.connect() as connection:
            connection.execute("""
                UPDATE organization_assessment_assignments
                SET status='revoked', revoked_at=(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
                WHERE id=%s AND organization_id=%s
            """, (scenario.assignment, scenario.organization))
        return _controlled_as(messages, job)

    job = _process(scenario, failed, provider=revoke_during_response)
    after = _current_snapshot(scenario)[2]
    assert [entry for entry in after if entry["kind"] in {"turn", "opened"}] == [
        entry for entry in before if entry["kind"] in {"turn", "opened"}
    ]
    with scenario.connect() as connection:
        attempt = connection.execute("""SELECT disposition FROM assessment_llm_attempts
            WHERE work_id=%s AND attempt_token=%s""", (job["id"], job["attempt_token"])).fetchone()
        assert attempt["disposition"] == "discarded"
        next_case = connection.execute("""SELECT presented_at FROM assessment_situations
            WHERE assessment_id=%s AND position=1""", (scenario.identity,)).fetchone()
        assert next_case["presented_at"] is None
