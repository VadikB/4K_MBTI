"""Локальный проверочный мост Chromium к уже открытому назначению."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mimetypes
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
from threading import Thread
from urllib.parse import unquote, urlsplit


def check_live_written_browser(s, *, situation, markers):
    """Проверить кабинет и ленту через настоящий HTTP-код сессии s.owner."""
    assert markers and all(markers), "Для проверки выдачи нужны контрольные фразы W02"
    return _run_browser(s, script=Path(__file__).with_suffix(".mjs"), situation=situation,
                        markers=markers)


def check_live_between_browser(s, *, previous, next_case, draft_text, remaining):
    """Перезагрузить перерыв, открыть готовую AS и сохранить её черновик."""
    opening = {"kind": "next", "expected_position": next_case["position"],
               "situation_id": next_case["situation_id"], "expected_revision": next_case["revision"]}
    return _run_browser(s, script=Path(__file__).with_name("ui05_06_live_browser.mjs"),
                        opening=opening, previous=previous, draft_text=draft_text, remaining=remaining)


def check_live_final_browser(s, *, owner, final, hidden, publication=None):
    """Сверить закрытую оценку и разрешённую редакцию через настоящий GET владельца."""
    status_path = f"/users/assessment/m8/assessments/{s.identity}/status"
    final_reads = {status_path: "outcome"}
    if publication is not None:
        final_reads[f"/users/assessment/m8/reports/{publication['id']}"] = "report"
    return _run_browser(s, script=Path(__file__).with_name("ui07_final_live_browser.mjs"),
                        additional_reads=final_reads, read_owner=owner,
                        final=final, hidden=hidden, publication=publication)


def _run_browser(s, *, script, opening=None, additional_reads=None, read_owner=None, **data):
    web_root = Path(__file__).resolve().parents[1] / "web"
    person = f"/users/{s.participant}"
    runtime = s.url + "/runtime"
    owner_reads = {
        "/users/session/restore": "restore",
        "/users/version": "version",
        f"{person}/session-bootstrap": "cabinet",
        f"{person}/journey-state": "journey",
        f"{person}/profile-summary": "profile",
        f"{person}/acquaintance": "acquaintance",
        f"{person}/acquaintance/issues": "acquaintance_issues",
        runtime: "runtime",
    }
    if additional_reads:
        owner_reads.update(additional_reads)
    reader = s.owner if read_owner is None else read_owner
    access = token_urlsafe()
    reads = []
    writes = []
    draft_base = {}
    draft_path = runtime + "/" + opening["situation_id"] + "/draft" if opening else None
    browser_env = {key: value for key, value in os.environ.items()
                   if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "USERPROFILE", "APPDATA",
                                      "LOCALAPPDATA", "HOME", "PLAYWRIGHT_BROWSERS_PATH"}}

    class BrowserBridge(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("X-Test-Browser-Access") != access:
                self.send_error(403)
                return
            url = urlsplit(self.path)
            if url.scheme or url.netloc:
                self.send_error(400)
                return
            if label := owner_reads.get(url.path):
                response = reader.get(self.path, follow_redirects=False)
                reads.append((label, response.status_code))
                self.reply(response.status_code, response.headers["Content-Type"], response.content)
                return
            relative = unquote(url.path).removeprefix("/")
            if relative == "":
                relative = "index.html"
            elif relative.startswith("web/"):
                relative = relative.removeprefix("web/")
            elif not relative.startswith("favicons/"):
                self.send_error(404)
                return
            file = (web_root / relative).resolve()
            if not file.is_relative_to(web_root) or not file.is_file():
                self.send_error(404)
                return
            content_type = mimetypes.guess_type(file)[0] or "application/octet-stream"
            self.reply(200, content_type, file.read_bytes())

        def do_POST(self):
            self.forward_write(runtime + "/commands")

        def do_PUT(self):
            self.forward_write(draft_path)

        def forward_write(self, target):
            if not opening:
                self.send_error(501, f"Unsupported method ({self.command!r})")
                return
            if self.headers.get("X-Test-Browser-Access") != access:
                self.send_error(403)
                return
            if target is None or self.path != target:
                self.send_error(404)
                return
            if self.headers.get("Transfer-Encoding") is not None or self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 4096:
                    self.send_error(413)
                    return
                body = self.rfile.read(length)
                detail = json.loads(body)
            except (TypeError, ValueError):
                self.send_error(400)
                return
            if not isinstance(detail, dict):
                self.send_error(400)
                return
            if self.command == "POST":
                allowed = {key: detail.get(key) for key in opening} == opening and set(detail) == (
                    set(opening) | {"request_id"})
            else:
                allowed = set(detail) == {"text", "edit_id", "expected_revision", "expected_version"} and (
                    detail["text"] == data["draft_text"]
                    and {key: detail[key] for key in ("expected_revision", "expected_version")} == draft_base)
            if not allowed:
                self.send_error(403)
                return
            response = s.owner.request(self.command, target, content=body,
                                       headers={"Content-Type": "application/json"}, follow_redirects=False)
            projection = response.json()
            if self.command == "POST" and response.status_code == 200:
                active = projection["current_situation"]
                draft_base.update(expected_revision=active["revision"], expected_version=active["draft"]["version"])
            writes.append((self.command, response.status_code, detail, projection))
            self.reply(response.status_code, response.headers["Content-Type"], response.content)

        def reply(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), BrowserBridge) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            completed = subprocess.run(
                ["node", str(script)],
                cwd=web_root.parent,
                env=browser_env,
                input=json.dumps({
                    "port": server.server_port,
                    "access": access,
                    "participant": s.participant,
                    "assessment": s.identity,
                    "assignment": s.assignment,
                    **({"opening": opening} if opening else {}),
                    **data,
                }),
                encoding="utf-8",
                stdout=subprocess.PIPE,
                timeout=90,
                check=True,
            )
        finally:
            server.shutdown()
            thread.join()
    assert ("restore", 200) in reads and ("cabinet", 200) in reads
    assert reads.count(("runtime", 200)) >= 2
    if additional_reads:
        assert all((label, 200) in reads for label in additional_reads.values())
    receipt = json.loads(completed.stdout)
    assert all(receipt.get(key) is True for key in ("chromium", "same_assessment", "same_assignment"))
    if opening:
        assert [(verb, status) for verb, status, _, _ in writes] == [("POST", 200), ("PUT", 200)]
        receipt["open_request"] = writes[0][2]
        receipt["open_response"] = writes[0][3]
    return receipt
