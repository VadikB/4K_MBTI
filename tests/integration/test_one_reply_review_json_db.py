"""Допуск и восстановление письменной AS на PostgreSQL 16 с подставным HTTP."""

from contextlib import contextmanager
from datetime import timedelta
import json
import os
from pathlib import Path
from threading import Event
from urllib.error import HTTPError

from psycopg.conninfo import conninfo_to_dict
import pytest

from Api import auth_service, routes, web_session_service
from Api.assessment import one_reply, one_reply_confirmation, one_reply_templates, recovery, runtime, storage, worker
from Api.config import settings
from scripts.release_specialist_test import publish_test_one_reply
from tests.assessment_assignment_fixtures import LOCAL_SUPERADMIN_EMAIL, payload, release_db  # noqa: F401
from tests.integration.test_assessment_program_installation_db import sources  # noqa: F401
from tests.integration.test_assessment_recovery_db import _card, _work
from tests.one_reply_stand import ANSWERS, issue, organization, prepare
from tests.one_reply_support import (
    FUNCTION, REVIEW_FORMAT_EXAMPLE, SPEC03_RESOURCE_ONLY, explicit_json_instruction, http_completion, provider_response,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def test_database_url(test_database_url):
    params = conninfo_to_dict(test_database_url)
    guard_socket = str(Path(os.environ.get("TMPDIR", "/tmp")) / "s")
    assert params.get("host") in ("127.0.0.1", "localhost", guard_socket)
    assert params.get("hostaddr") in (None, "127.0.0.1") and params.get("service") is None
    assert int(params.get("port", 5432)) != 55432
    return test_database_url


@pytest.fixture
def written_assignment(release_db, sources, monkeypatch):
    publisher, _, _ = sources
    with release_db() as connection:
        database_name = connection.info.dbname
        assert database_name.startswith("specialist_release_pytest_")
        assert connection.info.server_version // 10000 == 16

    def attest_fixture(connection):
        assert connection.info.dbname == database_name
        return "shared_test"

    # Подменяем аттестацию среды только для принадлежащей фикстуре базы.
    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", attest_fixture)
    monkeypatch.setattr(one_reply, "require_stand", attest_fixture)
    monkeypatch.setattr(one_reply, "synthetic", lambda: True)
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(worker.dispatcher, "notify", lambda: None)
    for field in ("deepseek_api_key", "deepseek_api_key_2", "deepseek_api_key_3"):
        monkeypatch.setattr(settings, field, "")
    monkeypatch.setattr(settings, "deepseek_api_keys_raw", "synthetic-primary,synthetic-secondary")
    release_db.publisher = publisher
    with release_db() as connection:
        program = publish_test_one_reply(connection, publisher=publisher, principal="synthetic-test")

    @contextmanager
    def assigned(*, new_w02=False):
        with organization(release_db, monkeypatch, program) as scenario:
            scenario.assignment = issue(scenario, program, scenario.participant, "review-json-assignment")
            if new_w02:
                payload(scenario.admin.post(scenario.path + "/members", json={
                    "email": "training-member@example.test", "full_name": "Синтетический участник",
                    "role_description": FUNCTION,
                }))
                path = f"/users/{scenario.participant}/acquaintance"
                initial = payload(scenario.owner.get(path))
                assert "one_reply_mandate" not in initial
                consent = initial["readiness"]["briefing"]["consent_version"]
                payload(scenario.owner.post(path + "/consent", json={"version": consent}))
                revision = payload(scenario.owner.get(path))["state"]["answers_revision"]
                payload(scenario.owner.put(path + "/answers", json={
                    "answers": ANSWERS, "confirm": True, "expected_answers_revision": revision,
                }))
                result = payload(scenario.owner.post(f"/users/assessment/assignments/{scenario.assignment}/prepare"))
                scenario.identity = result["assessment_id"]
                scenario.url = f"/users/assessment/{scenario.identity}"
                assert payload(scenario.owner.post(scenario.url + "/runtime/prepare"))["state"] == "preparing"
            else:
                # Сохраняем профиль и план в исторической форме, затем включаем штатное чтение.
                with monkeypatch.context() as legacy:
                    legacy.setattr(one_reply_confirmation, "scope", lambda *_args, **_kwargs: None)
                    prepare(scenario)
            yield scenario

    for module in (routes, auth_service, web_session_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    web_session_service.web_session_service.ensure_schema()
    return assigned


@pytest.fixture
def transport(monkeypatch):
    bodies = []

    def intercept(respond):
        def urlopen(request, timeout):
            body = json.loads(request.data)
            bodies.append(body)
            assert body["response_format"] == {"type": "json_object"}
            return respond(request.full_url, body["messages"])

        monkeypatch.setattr("Api.llm.deepseek_gateway.request.urlopen", urlopen)

    intercept(_controlled_completion)
    return intercept, bodies


def _controlled_completion(endpoint, messages):
    if not explicit_json_instruction(messages):
        raise HTTPError(endpoint, 400, "Synthetic format rejection", {}, None)
    return http_completion(json.dumps(provider_response(messages), ensure_ascii=False))


def _step(scenario, work):
    with scenario.connect() as connection:
        job = worker.claim(connection, work["id"], at=scenario.clock.now)
    assert job is not None
    worker.process(scenario.connect, job, worker.dispatcher.provider, at=scenario.clock.now)


def _run_dispatcher(work_id):
    dispatcher = worker.Dispatcher()
    finished = Event()
    run_job = dispatcher.run_job

    def observe(job):
        try:
            run_job(job)
        finally:
            if job["id"] == work_id:
                finished.set()

    dispatcher.run_job = observe
    dispatcher.start()
    try:
        assert finished.wait(15), "Обработчик не завершил адресную работу"
    finally:
        dispatcher.stop()
    assert not dispatcher.thread.is_alive()


def _snapshot(scenario):
    with scenario.connect() as connection:
        assessment = storage.assessment(connection, scenario.identity)
        situation = storage.current(connection, assessment)
        return {
            "assessment": tuple(assessment[key] for key in (
                "assessment_id", "assignment_id", "profile_id", "plan_json", "plan_checksum", "started_at",
                "elapsed_seconds",
            )),
            "situation": tuple(situation[key] for key in ("situation_id", "input_json", "input_checksum", "presented_at")),
            "history": storage.history(connection, situation["situation_id"]),
            "clock": runtime.intervals(connection, assessment),
        }


def _attempts(scenario, work):
    with scenario.connect() as connection:
        return connection.execute("""SELECT disposition, error_code, messages_json, response_json
            FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at,id""", (work["id"],)).fetchall()


def _retry_commands(scenario, work, view, card):
    target = {"work_id": str(work["id"]), "situation_id": str(work["situation_id"]),
              "failure_version": work["attempt"]}
    participant = {**target, "kind": "retry", "expected_position": view["position"],
                   "expected_revision": view["current_situation"]["revision"]}
    operator = {**target, "problem_reference": card["reference"]}
    return ((scenario.owner, scenario.url + "/runtime/commands", participant),
            (scenario.platform, f"{scenario.url}/work/{work['id']}/retry", operator))


def _assert_same_request_blocked(scenario, work, view, card):
    assert view["retry_target"] is None and "retry" not in view["allowed_actions"]
    assert not card.get("operator_actions")
    for client, url, command in _retry_commands(scenario, work, view, card):
        response = payload(client.post(url, json={**command, "request_id": "same-review"}), expected=409)
        assert response["detail"] == recovery.REVIEW_REQUEST_UNCHANGED
        assert "recovery_receipt" not in response
        assert "response_example" not in str(response) and "attempt_token" not in str(response)


def test_permanent_400_manual_series_and_restart_of_saved_review(written_assignment, transport, monkeypatch):
    _, bodies = transport
    with written_assignment() as scenario:
        _step(scenario, _work(scenario, 0, "prepare"))
        review = _work(scenario, 0, "review")
        candidate = review["payload"]["candidate"]
        before = _snapshot(scenario)
        assert before["situation"][1]["prompts"]["ref"]["version"] == "2.8.0"
        assert "one_reply_context" not in before["assessment"][3]

        original_messages = worker.messages

        def earlier_review_messages(source, kind, **kwargs):
            request = original_messages(source, kind, **kwargs)
            system = json.loads(request[0]["content"])
            system["instruction"] = source["prompts"]["texts"][kind]
            system.pop("response_example")
            request[0]["content"] = json.dumps(system, ensure_ascii=False)
            return request

        with monkeypatch.context() as earlier:
            earlier.setattr(worker, "messages", earlier_review_messages)
            _run_dispatcher(review["id"])
            failed = _work(scenario, 0, "review")
            assert (failed["id"], failed["state"], failed["attempt"]) == (review["id"], "failed", 1)
            view = payload(scenario.owner.get(scenario.url + "/runtime"))
            card = _card(scenario, failed)
            diagnosis = card["history"][-1]["diagnosis"]
            assert diagnosis["attempts"] == {"number": 1, "limit": 3}
            assert (diagnosis["http_status"], diagnosis["error_code"]) == (400, "AS_REVIEW_PROVIDER_FAILED")
            _assert_same_request_blocked(scenario, failed, view, card)
            assert _work(scenario, 0, "review") == failed
            with scenario.connect() as connection:
                assert worker.claim(connection, review["id"]) is None

        previous = _attempts(scenario, review)
        assert len(bodies) == 2 and len(previous) == 1
        assert previous[0]["disposition"] == "rejected"
        assert len(previous[0]["response_json"]["provider"]["transport_attempts"]) == 1
        assert _snapshot(scenario) == before

        view = payload(scenario.owner.get(scenario.url + "/runtime"))
        assert view["retry_target"]["work_id"] == str(review["id"])
        card = _card(scenario, failed)
        assert _work(scenario, 0, "review") == failed and len(bodies) == 2
        assert _attempts(scenario, review) == previous
        owner, operator = _retry_commands(scenario, failed, view, card)
        client, url, command = owner
        command = {**command, "request_id": "review-recovery-fixed"}
        receipt = payload(client.post(url, json=command))["recovery_receipt"]
        assert payload(client.post(url, json=command))["recovery_receipt"] == receipt
        other_client, other_url, other_command = operator
        assert other_client.post(other_url, json={**other_command, "request_id": "review-recovery-race"}).status_code == 409
        assert receipt["work_id"] == str(review["id"])
        _run_dispatcher(review["id"])
        completed = _work(scenario, 0, "review")
        assert (completed["id"], completed["state"], completed["attempt"]) == (review["id"], "completed", 2)
        assert completed["payload"]["candidate"] == candidate
        after = _attempts(scenario, review)
        assert after[:-1] == previous
        recovered = after[-1]
        assert recovered["disposition"] == "applied"
        assert explicit_json_instruction(recovered["response_json"]["sent"]["messages"])
        assert recovered["response_json"]["sent"]["messages"] == recovered["messages_json"]
        assert _snapshot(scenario) == before
        with scenario.connect() as connection:
            works = connection.execute("""SELECT kind,attempt FROM assessment_work WHERE assessment_id=%s
                ORDER BY kind""", (scenario.identity,)).fetchall()
            assert works == [{"kind": "prepare", "attempt": 1}, {"kind": "review", "attempt": 2}]
            assert connection.execute("""SELECT count(*) AS n FROM assessment_recovery_receipts
                WHERE work_id=%s""", (review["id"],)).fetchone()["n"] == 1
        for _ in range(2):
            view = payload(scenario.owner.get(scenario.url + "/runtime"))
            assert view["state"] == "ready" and view["elapsed_seconds"] == 0
            current = view["current_situation"]
            assert current["materials"] == [] and current["reply_to"] is None and "presentation" not in current
        assert _snapshot(scenario) == before
        assert len(bodies) == 3 and bodies[1] != bodies[2]


@pytest.mark.parametrize("status", [429, 503])
def test_temporary_transport_failure_has_one_delayed_retry(written_assignment, transport, status):
    intercept, bodies = transport
    with written_assignment() as scenario:
        _step(scenario, _work(scenario, 0, "prepare"))
        review = _work(scenario, 0, "review")

        def temporary_failure(endpoint, _messages):
            raise HTTPError(endpoint, status, "Synthetic temporary failure", {}, None)

        intercept(temporary_failure)
        _step(scenario, review)
        awaiting = _work(scenario, 0, "review")
        assert awaiting["state"] == "queued" and awaiting["payload"]["review_transport_retried"]
        assert awaiting["lease_until"] == scenario.clock.now + timedelta(seconds=2)
        with scenario.connect() as connection:
            assert worker.claim(connection, review["id"], at=scenario.clock.now) is None
        scenario.clock.now += timedelta(seconds=2)
        _step(scenario, review)
        terminal = _work(scenario, 0, "review")
        assert (terminal["state"], terminal["attempt"], terminal["error_code"]) == (
            "failed", 2, "AS_REVIEW_PROVIDER_TEMPORARY",
        )
        assert len(bodies) == 3


@pytest.mark.parametrize(("content", "finish_reason"), [("", "stop"), ("{", "length"), ("{", "stop")],
                         ids=["empty", "truncated", "invalid-json"])
def test_invalid_completion_has_one_json_correction(written_assignment, transport, content, finish_reason):
    intercept, _ = transport
    with written_assignment() as scenario:
        _step(scenario, _work(scenario, 0, "prepare"))
        review = _work(scenario, 0, "review")
        intercept(lambda *_: http_completion(content, finish_reason=finish_reason))
        _step(scenario, review)
        queued = _work(scenario, 0, "review")
        assert queued["state"] == "queued" and queued["payload"]["review_repair"]["class"] == "response"
        assert queued["payload"]["candidate"] == review["payload"]["candidate"]
        assert payload(scenario.owner.get(scenario.url + "/runtime"))["state"] == "preparing"

        def corrected(endpoint, messages):
            body = json.loads(messages[0]["content"])
            assert "reassess" in body
            assert body["response_example"] == REVIEW_FORMAT_EXAMPLE
            schema = body["response_schema"]["properties"]["answers"]
            assert schema["items"]["properties"]["id"]["enum"] == [
                question["id"] for question in body["questions"]
            ]
            return _controlled_completion(endpoint, messages)

        intercept(corrected)
        _step(scenario, queued)
        assert _work(scenario, 0, "review")["state"] == "completed"
        assert [row["disposition"] for row in _attempts(scenario, review)] == ["rejected", "applied"]


def test_corrective_review_400_requires_changed_request(written_assignment, transport, monkeypatch):
    intercept, bodies = transport
    with written_assignment() as scenario:
        _step(scenario, _work(scenario, 0, "prepare"))
        review = _work(scenario, 0, "review")
        before = _snapshot(scenario)
        intercept(lambda *_: http_completion("{"))
        _step(scenario, review)
        corrective = _work(scenario, 0, "review")
        stage = {key: corrective["payload"][key] for key in ("review_repair", "review_repair_attempt_token")}
        assert corrective["state"] == "queued" and stage["review_repair"]["class"] == "response"

        def reject_correction(endpoint, messages):
            assert "reassess" in json.loads(messages[0]["content"])
            raise HTTPError(endpoint, 400, "Synthetic corrective review rejection", {}, None)

        intercept(reject_correction)
        _step(scenario, corrective)
        failed = _work(scenario, 0, "review")
        assert (failed["id"], failed["state"], failed["attempt"]) == (review["id"], "failed", 2)
        previous = _attempts(scenario, review)
        assert [attempt["disposition"] for attempt in previous] == ["rejected", "rejected"]
        assert previous[-1]["error_code"] == "AS_REVIEW_PROVIDER_FAILED"
        assert len(bodies) == 3 and bodies[1] != bodies[2]

        runtime_url = scenario.url + "/runtime"
        view = payload(scenario.owner.get(runtime_url))
        card = _card(scenario, failed)
        assert card["diagnosis"]["http_status"] == 400
        _assert_same_request_blocked(scenario, failed, view, card)
        assert payload(scenario.owner.get(runtime_url))["retry_target"] is None
        assert _work(scenario, 0, "review") == failed and len(bodies) == 3
        assert _attempts(scenario, review) == previous
        with scenario.connect() as c:
            assert worker.claim(c, review["id"]) is None
            assert not c.execute("SELECT 1 FROM assessment_recovery_receipts WHERE work_id=%s", (review["id"],)).fetchone()

        original_messages = worker.messages

        def fixed_correction(source, kind, **kwargs):
            messages = original_messages(source, kind, **kwargs)
            if kind == "review" and kwargs.get("review_repair"):
                system = json.loads(messages[0]["content"])
                system["instruction"] += "\nВыведи исправленный JSON без внешней разметки."
                messages[0]["content"] = json.dumps(system, ensure_ascii=False)
            return messages

        monkeypatch.setattr(worker, "messages", fixed_correction)
        intercept(_controlled_completion)
        view = payload(scenario.owner.get(runtime_url))
        card = _card(scenario, failed)
        assert view["retry_target"]["work_id"] == str(review["id"]) and card["operator_actions"]
        (owner, url, command), (operator, operator_url, operator_command) = _retry_commands(scenario, failed, view, card)
        command = {**command, "request_id": "corrective-review-fixed"}
        receipt = payload(owner.post(url, json=command))["recovery_receipt"]
        assert payload(owner.post(url, json=command))["recovery_receipt"] == receipt
        assert operator.post(operator_url, json={**operator_command, "request_id": "corrective-review-race"}).status_code == 409
        queued = _work(scenario, 0, "review")
        assert queued["state"] == "queued" and all(queued["payload"][key] == value for key, value in stage.items())
        _step(scenario, queued)

        done = _work(scenario, 0, "review")
        assert (done["id"], done["state"], done["attempt"]) == (review["id"], "completed", 3)
        assert done["payload"]["candidate"] == review["payload"]["candidate"]
        after = _attempts(scenario, review)
        assert after[:-1] == previous and after[-1]["disposition"] == "applied"
        assert len(bodies) == 4 and bodies[-1] != bodies[2]
        rejected, accepted = (json.loads(body["messages"][0]["content"]) for body in bodies[2:])
        assert accepted["reassess"] == rejected["reassess"]
        assert accepted["response_schema"] == rejected["response_schema"]
        for _ in range(2):
            ready = payload(scenario.owner.get(runtime_url))
            assert ready["state"] == "ready" and ready["elapsed_seconds"] == 0
        assert _snapshot(scenario) == before and len(bodies) == 4
        with scenario.connect() as c:
            assert c.execute("SELECT count(*) AS n FROM assessment_recovery_receipts WHERE work_id=%s",
                             (review["id"],)).fetchone()["n"] == 1


def test_grounded_conflict_rechecks_and_repairs_only_named_value(written_assignment, transport):
    # Имя исторического сценария проверяется в JUnit через tests.w02_as_ci.
    _check_grounded_conflict(written_assignment, transport, new_w02=False)


def test_w02_grounded_conflict_repairs_only_named_value(written_assignment, transport):
    _check_grounded_conflict(written_assignment, transport, new_w02=True)


def _check_grounded_conflict(written_assignment, transport, *, new_w02):
    intercept, bodies = transport
    with written_assignment(new_w02=new_w02) as scenario:
        with scenario.connect() as connection:
            row = storage.assessment(connection, scenario.identity)
            assert row["plan_json"]["as_prompt_package"]["version"] == ("2.9.1" if new_w02 else "2.8.0")
            runtime.prepare_position(connection, row, 2, scenario.clock.now)

        def inconsistent_value(_endpoint, messages):
            values = provider_response(messages)
            values["роль_c1"] = SPEC03_RESOURCE_ONLY
            return http_completion(json.dumps(values, ensure_ascii=False))

        intercept(inconsistent_value)
        _step(scenario, _work(scenario, 2, "prepare"))
        disputed = _work(scenario, 2, "review")
        original = disputed["payload"]["candidate"]

        def find_conflict(_endpoint, messages):
            assert explicit_json_instruction(messages)
            answer = provider_response(messages)
            conflict, = [item for item in answer["answers"] if item["id"] == "relationships"]
            conflict.update(result="conflict", refs=["V-роль_c1", "P-rules", "A-M04"],
                            reason="Автор M04 должен пересчитать смету, но проверяет только доступность ресурса.")
            return http_completion(json.dumps(answer, ensure_ascii=False))

        intercept(find_conflict)
        _step(scenario, disputed)
        recheck = _work(scenario, 2, "review")
        assert recheck["state"] == "queued" and recheck["payload"]["candidate"] == original
        assert recheck["payload"]["review_repair"]["question_ids"] == ["relationships"]
        _step(scenario, recheck)
        repair = _work(scenario, 2, "prepare")
        assert set(original["template"]["values"]) - repair["payload"]["content_patch"].keys() == {"роль_c1"}
        intercept(_controlled_completion)
        _step(scenario, repair)
        actual = json.loads(bodies[-1]["messages"][0]["content"])
        assert actual["response_schema"]["required"] == ["роль_c1"]
        assert actual["retained_values"] == repair["payload"]["content_patch"]
        assert ("participant_context" in actual) is new_w02
        revised = _work(scenario, 2, "review")
        changes = {name for name, value in revised["payload"]["candidate"]["template"]["values"].items()
                   if value != original["template"]["values"][name]}
        assert changes == {"роль_c1"}
        _step(scenario, revised)
        with scenario.connect() as connection:
            situation = connection.execute("""SELECT state,presented_at,admission_json
                FROM assessment_situations WHERE situation_id=%s""", (disputed["situation_id"],)).fetchone()
        assert situation["state"] == "ready" and situation["presented_at"] is None
        assert situation["admission_json"]["admitted"]


def test_spec05_saved_w02_290_resumes_reassessment_after_upgrade(written_assignment, transport, monkeypatch):
    """Смена пакета новых планов между рецензиями не меняет сохранённую SPEC.05."""
    intercept, bodies = transport
    package = one_reply_templates.prompts("2.9.0")

    def first_pass(_endpoint, messages):
        response = provider_response(messages)
        if "answers" in response:
            answer, = [item for item in response["answers"] if item["id"] == "relationships"]
            answer.update(result="conflict", refs=["V-коллега", "P-rules", "A-M05"],
                          reason="Из-за совпадения должностей заказчик ошибочно принят за автора M05.")
        else:
            response.update(заказчик="тимлид", коллега="тимлид")
        return http_completion(json.dumps(response, ensure_ascii=False))

    intercept(first_pass)
    with monkeypatch.context() as legacy:
        legacy.setattr(one_reply_templates, "W02_VERSION", "2.9.0")
        with written_assignment(new_w02=True) as scenario:
            with scenario.connect() as connection:
                before = storage.assessment(connection, scenario.identity)
                assert before["plan_json"]["as_prompt_package"] == package["ref"]
                runtime.prepare_position(connection, before, 4, scenario.clock.now)
            _step(scenario, _work(scenario, 4, "prepare"))
            review = _work(scenario, 4, "review")
            _step(scenario, review)

            # В очереди уже лежит спорный вопрос. Новый обработчик читает его из БД.
            legacy.undo()
            assert one_reply_templates.W02_VERSION == "2.9.1"
            intercept(_controlled_completion)
            queued = _work(scenario, 4, "review")
            assert (queued["id"], queued["state"]) == (review["id"], "queued")
            assert queued["payload"]["candidate"] == review["payload"]["candidate"]
            repair = queued["payload"]["review_repair"]
            assert repair["class"] == "reassessment" and repair["question_ids"] == ["relationships"]
            assert set(repair["accepted"]) == {"forms", "conditions", "action"}
            _step(scenario, queued)

            assert len(bodies) == 3
            first, second = (json.loads(body["messages"][0]["content"]) for body in bodies[1:])
            assert first["instruction"].startswith(package["texts"]["review"])
            assert second["instruction"] == first["instruction"]
            assert second["sources"] == first["sources"]
            assert [q["id"] for q in first["questions"]] == ["forms", "relationships", "conditions", "action"]
            assert second["questions"] == [first["questions"][1]]
            assert [a["disposition"] for a in _attempts(scenario, review)] == ["rejected", "applied"]
            with scenario.connect() as connection:
                after = storage.assessment(connection, scenario.identity)
                situation = connection.execute("""SELECT state,input_json,generated_json,admission_json
                    FROM assessment_situations WHERE situation_id=%s""", (review["situation_id"],)).fetchone()
                assert connection.execute("""SELECT count(*) AS n FROM assessment_work
                    WHERE situation_id=%s AND kind='prepare'""", (review["situation_id"],)).fetchone()["n"] == 1
            assert after["plan_json"] == before["plan_json"] and after["plan_checksum"] == before["plan_checksum"]
            assert situation["input_json"]["case"]["id"] == "CASE.SPEC.05"
            assert situation["input_json"]["prompts"]["ref"] == package["ref"]
            assert situation["state"] == "ready" and situation["generated_json"] == review["payload"]["candidate"]
            decision = situation["admission_json"]
            assert decision["admitted"] and decision["catalog_checksum"] == repair["snapshot"]
            assert {k: a["result"] for k, a in decision["answers"].items()} == {
                "forms": "clear", "relationships": "clear", "conditions": "clear", "action": "clear",
            }


@pytest.mark.skipif(not hasattr(one_reply_templates, "W02_ROLE"), reason="Проверка общей копии с W02")
def test_w02_role_reaches_review_and_safe_diagnostics(written_assignment, transport, monkeypatch):
    intercept, bodies = transport
    with written_assignment(new_w02=True) as scenario:
        with scenario.connect() as connection:
            plan = storage.assessment(connection, scenario.identity)["plan_json"]
        assert one_reply_templates.assigned_role(plan) == plan["role"]["name"]
        assert plan["one_reply_context"] == one_reply_templates.W02_ROLE
        _step(scenario, _work(scenario, 0, "prepare"))
        review = _work(scenario, 0, "review")

        def failed_review(endpoint, messages):
            assert explicit_json_instruction(messages)
            raise HTTPError(endpoint, 400, "synthetic-private-diagnostic", {}, None)

        intercept(failed_review)
        _step(scenario, review)
        failed = _work(scenario, 0, "review")
        view = payload(scenario.owner.get(scenario.url + "/runtime"))
        assert view["elapsed_seconds"] == 0 and view["current_situation"]["state"] == "failed"
        assert view["status_message"]
        assert "AS_REVIEW_PROVIDER_FAILED" not in str(view) and "synthetic-private-diagnostic" not in str(view)
        card = _card(scenario, failed)
        assert card["diagnosis"]["http_status"] == 400
        assert card["diagnosis"]["error_code"] == "AS_REVIEW_PROVIDER_FAILED"
        assert "synthetic-private-diagnostic" not in str(card) and "response_example" not in str(card)
        _assert_same_request_blocked(scenario, failed, view, card)
        assert _work(scenario, 0, "review") == failed
        previous = _attempts(scenario, review)
        assert len(previous) == 1 and len(bodies) == 2

        original_messages = worker.messages

        def fixed_review_messages(source, kind, **kwargs):
            messages = original_messages(source, kind, **kwargs)
            if kind == "review":
                system = json.loads(messages[0]["content"])
                system["instruction"] += "\nВыведи JSON без внешней разметки."
                messages[0]["content"] = json.dumps(system, ensure_ascii=False)
            return messages

        monkeypatch.setattr(worker, "messages", fixed_review_messages)
        intercept(_controlled_completion)
        card = _card(scenario, failed)
        client, url, command = _retry_commands(scenario, failed, view, card)[1]
        assert [action["path"] for action in card["operator_actions"]] == [url]
        command = {**command, "request_id": "operator-review-fixed"}
        receipt = payload(client.post(url, json=command))["recovery_receipt"]
        assert payload(client.post(url, json=command))["recovery_receipt"] == receipt
        _step(scenario, failed)
        assert payload(client.post(url, json=command))["recovery_receipt"] == receipt
        completed = _work(scenario, 0, "review")
        assert (completed["id"], completed["state"], completed["attempt"]) == (failed["id"], "completed", 2)
        assert completed["payload"]["candidate"] == review["payload"]["candidate"]
        assert _attempts(scenario, review)[:-1] == previous
        assert len(bodies) == 3 and bodies[-1] != bodies[-2]
