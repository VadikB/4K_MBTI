"""Отдельный прогон Chromium → runtime FastAPI → временная PostgreSQL 16.

Запускается явно через pytest --run-integration. Контур задан one_reply_stand.or_db.
Сокет доступен только на loopback, сессия существует только внутри TestClient.
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
from threading import Thread
from urllib.parse import urlparse

import pytest

from tests.integration.test_one_reply_runtime_db import _close_record, _open
from tests.one_reply_stand import one_reply_ready, or_db  # noqa: F401


@pytest.mark.integration
def test_chromium_to_postgresql(one_reply_ready, tmp_path):
    s = one_reply_ready
    view = _open(s, [])
    current = view["current_situation"]
    path = s.url + "/runtime"
    draft_path = path + "/" + current["situation_id"] + "/draft"
    answer = "  Срок уже подтверждён?\nПроверю и отправлю…  "
    requests = []

    class Runtime(BaseHTTPRequestHandler):
        def forward(self):
            target = urlparse(self.path).path
            if (self.command, target) not in {
                ("GET", path), ("GET", path + "/receipt"), ("PUT", draft_path), ("POST", path + "/commands")
            }:
                self.send_error(404)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            response = s.owner.request(self.command, self.path, content=body, headers={"Content-Type": "application/json"})
            requests.append((self.command, target, response.status_code))
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = do_PUT = forward

        def log_message(self, *_):
            pass

    folder = Path(os.environ["OR_EVIDENCE"]) / "runtime" if os.environ.get("OR_EVIDENCE") else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "USERPROFILE", "APPDATA",
                              "LOCALAPPDATA", "HOME", "PLAYWRIGHT_BROWSERS_PATH"}}
    with ThreadingHTTPServer(("127.0.0.1", 0), Runtime) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            script = Path(__file__).with_suffix(".mjs")
            subprocess.run(["node", str(script)], input=json.dumps({
                "port": server.server_port, "assessment": s.identity, "participant": s.participant,
                "answer": answer, "materials": current["materials"], "folder": str(folder),
            }), env=env, encoding="utf-8", check=True, timeout=160)
        finally:
            server.shutdown()
    final = _close_record(s, 0, "explicit_submission", answer)
    assert sum(method == "POST" for method, *_ in requests) == 1
    assert ("GET", path + "/receipt", 200) in requests
    (folder / "live.json").write_text(json.dumps({
        "requests": requests, "expected": answer, "stored": final["history"][-2]["text"],
        "submission": final["history"][-1]["payload"],
    }, indent=2, ensure_ascii=False), encoding="utf-8")
