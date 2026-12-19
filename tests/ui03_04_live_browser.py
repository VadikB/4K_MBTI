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


def check_live_written_browser(s, tmp_path, *, marker):
    """Проверить кабинет и ленту через настоящий HTTP-код сессии s.owner."""
    assert isinstance(marker, str) and marker, "Для проверки утечки нужна контрольная фраза W02"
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
    access = token_urlsafe()
    reads = []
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
                response = s.owner.get(self.path, follow_redirects=False)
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
                ["node", str(Path(__file__).with_suffix(".mjs"))],
                cwd=web_root.parent,
                env=browser_env,
                input=json.dumps({
                    "port": server.server_port,
                    "access": access,
                    "participant": s.participant,
                    "assessment": s.identity,
                    "assignment": s.assignment,
                    "marker": marker,
                }),
                encoding="utf-8",
                stdout=subprocess.PIPE,
                timeout=90,
                check=True,
            )
        finally:
            server.shutdown()
            thread.join()
    assert reads.count(("restore", 200)) >= 2
    assert reads.count(("runtime", 200)) >= 2
    receipt = {**json.loads(completed.stdout), "owner_http": reads}
    (tmp_path / "live-written-browser.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return receipt
