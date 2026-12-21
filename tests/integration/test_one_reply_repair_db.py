"""OR-02.4/02.6. Адресное исправление в очереди и повтор после смены процесса."""
from datetime import datetime
import json
import os
import subprocess
import sys

import psycopg
from psycopg.rows import dict_row
import pytest

from Api.assessment import one_reply, worker
from Api.m5_case_runtime import checksum
from scripts import test_stand
from tests.assessment_assignment_fixtures import payload
from tests.one_reply_stand import one_reply_ready, or_db
from tests.one_reply_support import BUNDLES, ROOT, provider_response

pytestmark = pytest.mark.integration


def _provider(request, job):
    response = provider_response(request)
    if job["kind"] == "prepare":
        if job["payload"]["generation"] == 1:
            # Сначала ошибка формы. Затем допустимое по форме значение с неверной ролью.
            response["заказчик"] = "[слот]" if job["attempt"] == 1 else "исполнитель"
    elif job["kind"] == "review" and job["payload"]["generation"] == 1:
        question, = [item for item in response["answers"] if item["id"] == "relationships"]
        question.update(result="conflict", refs=["V-заказчик", "A-P00", "P-start"],
                        reason="Указана функция исполнителя вместо должности заказчика.")
    return {"content": json.dumps(response, ensure_ascii=False)}


def _step(connect, identity, instant):
    with connect() as c:
        one_reply.require_stand(c)
        # При открытии PM-04 уже может поставить в очередь следующую позицию.
        pending = c.execute("""SELECT w.id FROM assessment_work w JOIN assessment_situations s USING(situation_id)
            WHERE w.assessment_id=%s AND w.state='queued' AND s.position=0
            AND w.kind IN ('prepare','review')""", (identity,)).fetchall()
        if not pending:
            return False
        item, = pending
        job = worker.claim(c, item["id"], at=instant)
    worker.process(connect, job, _provider, at=instant)
    return True


def _fresh_worker(s, expected):
    with s.connect() as c:
        one_reply.require_stand(c)
        env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "HOME", "TMPDIR", "STAND_ADMIN_URL",
               "GITHUB_ACTIONS", "P4K_LEGACY04_CI_CLUSTER_TOKEN",
               "AGENT4K_ISOLATED_STAND", "AGENT4K_SYNTHETIC_ONLY", "AGENT4K_STAND_MARKER") if key in os.environ}
        env.update(DB_HOST=c.info.host, DB_PORT=str(c.info.port), DB_NAME=c.info.dbname, DB_USER=c.info.user,
                   DB_POOL_MIN_SIZE="0", LOG_TO_FILE="false", PYTHONPATH=str(ROOT))
    subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "tests.integration.test_one_reply_repair_db",
                    s.identity, s.clock.now.isoformat(), str(expected)], cwd=ROOT, env=env, check=True, timeout=120)


def _snapshot(s):
    with s.connect() as c:
        case, = c.execute("""SELECT input_json,input_checksum,generated_json,generated_checksum,admission_json,
            presented_at,situation_id,revision FROM assessment_situations WHERE assessment_id=%s AND position=0""",
            (s.identity,)).fetchall()
        attempts = c.execute("""SELECT w.kind,w.payload->>'generation' AS generation,a.messages_json,
            a.error_code,a.disposition FROM assessment_llm_attempts a JOIN assessment_work w ON a.work_id=w.id
            JOIN assessment_situations s ON w.situation_id=s.situation_id
            WHERE w.assessment_id=%s AND s.position=0""", (s.identity,)).fetchall()
    return case, attempts


def test_repair_one_value_in_fresh_worker_without_regenerating_materials(one_reply_ready):
    s = one_reply_ready
    assert _step(s.connect, s.identity, s.clock.now)
    initial, attempts = _snapshot(s)
    assert len(attempts) == 1 and attempts[0]["error_code"] == "ONE_REPLY_VALUE_INVALID"
    assert initial["generated_json"] is None and initial["presented_at"] is None
    _fresh_worker(s, 5)
    case, attempts = _snapshot(s)
    assert initial["input_checksum"] == case["input_checksum"] == checksum(case["input_json"])
    assert len(attempts) == 6 and case["admission_json"]["admitted"]
    assert sum(a["error_code"] == "AS_REVIEW_SUBSTANTIVE_REASSESS" for a in attempts) == 1
    generation = [json.loads(a["messages_json"][0]["content"]) for a in attempts if a["kind"] == "prepare"]
    assert len(generation) == 3
    patches = [x for x in generation if "retained_values" in x]
    assert len(patches) == 2
    for patch in patches:
        assert patch["response_schema"]["required"] == ["заказчик"]
        assert patch["retained_values"] == {k: v for k, v in BUNDLES[0].items() if k != "заказчик"}
    saved = case["generated_json"]
    assert saved["template"]["values"] == BUNDLES[0]
    assert saved["template"]["provenance"]["заказчик"]["origin"] == "Учебный контекст"
    assert checksum(saved) == case["generated_checksum"]
    opened = payload(s.owner.post(s.url + "/runtime/commands", json={
        "kind": "start", "request_id": "start-after-repair", "expected_position": 0,
        "situation_id": str(case["situation_id"]), "expected_revision": case["revision"],
    }))["current_situation"]
    assert opened["reply_to"] == BUNDLES[0]["заказчик"]
    _fresh_worker(s, 0)
    assert payload(s.owner.get(s.url + "/runtime"))["current_situation"] == opened
    restored, after = _snapshot(s)
    assert restored["generated_checksum"] == case["generated_checksum"] and len(after) == len(attempts)


if __name__ == "__main__":
    # Только стенд родительской фикстуры. Проверка маркера выполняется до получения задания.
    params = test_stand.admin_params(os.environ["STAND_ADMIN_URL"])
    if str(params["port"]) == "55432":
        raise RuntimeError("stand refused")
    params["dbname"] = os.environ["DB_NAME"]

    def connect():
        return psycopg.connect(**params, row_factory=dict_row)

    for step in range(int(sys.argv[3])):
        if not _step(connect, sys.argv[1], datetime.fromisoformat(sys.argv[2])):
            raise AssertionError(f"В очереди нет ожидаемого шага {step + 1}")
    if _step(connect, sys.argv[1], datetime.fromisoformat(sys.argv[2])):
        raise AssertionError("Лишний вызов провайдера")
