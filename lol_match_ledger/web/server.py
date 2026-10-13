"""Loopback HTTP transport; every API request uses the shared application."""

import json
import secrets
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from ..app import Application
from ..config import Settings
from ..domain import record, text
from ..errors import LedgerError, error_result


STATIC = Path(__file__).with_name("static")
ASSETS = {"/static/app.js": ("app.js", "text/javascript"),
          "/static/styles.css": ("styles.css", "text/css")}
WRITE_ACTIONS = {"players", "series", "import", "reward", "delete-game", "delete-reward", "sync"}
MAX_BODY = 1024 * 1024


def create_server(settings: Settings) -> HTTPServer:
    if type(settings.port) is not int or not 0 <= settings.port <= 65535:
        raise LedgerError("端口必须在 0 到 65535 之间")
    app = Application(settings)
    token = secrets.token_urlsafe(32)
    page = (STATIC / "index.html").read_text(encoding="utf-8").replace("__LEDGER_TOKEN__", token)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments):
            pass

        def respond(self, status, value, content_type="application/json"):
            body = (json.dumps(value, ensure_ascii=False) if content_type == "application/json" else value).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", f"default-src 'none'; script-src 'nonce-{token}'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self, api=False):
            hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if host not in hosts or (origin is not None and origin != f"http://{host}"):
                self.respond(403, {"ok": False, "error": "只接受本机网页请求"})
                return False
            if api and not secrets.compare_digest(self.headers.get("X-Ledger-Token", "").encode(), token.encode()):
                self.respond(403, {"ok": False, "error": "页面凭据无效，请刷新网页"})
                return False
            return True

        def do_GET(self):
            if not self.allowed(api=self.path.startswith("/api/")):
                return
            if self.path == "/":
                self.respond(200, page, "text/html")
            elif self.path in ASSETS:
                filename, content_type = ASSETS[self.path]
                self.respond(200, (STATIC / filename).read_text(encoding="utf-8"), content_type)
            elif self.path == "/api/state":
                self.run_action("state", {})
            else:
                self.respond(404, {"ok": False, "error": "页面不存在"})

        def do_POST(self):
            if not self.allowed(api=True):
                return
            action = self.path.removeprefix("/api/")
            if not self.path.startswith("/api/") or action not in WRITE_ACTIONS:
                self.respond(404, {"ok": False, "error": "接口不存在"})
                return
            try:
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise LedgerError("请求必须使用 JSON")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    raise LedgerError("请求数据必须在 1 MB 以内")
                document = record(json.loads(self.rfile.read(length).decode("utf-8")), "请求")
            except (ValueError, UnicodeError) as error:
                self.respond(400, error_result(error))
                return
            self.run_action(action, document)

        def run_action(self, action, document):
            try:
                if action == "import" and isinstance(document.get("games"), list):
                    for game in document["games"]:
                        text(record(game, "小局").get("expected_revision"), "expected_revision（请重新载入小局）")
                elif action == "delete-game":
                    text(document.get("expected_revision"), "expected_revision（请重新载入小局）")
                elif action in ("reward", "delete-reward"):
                    text(document.get("player_id"), "人员引用（请重新选择奖金接收人）")
                    text(document.get("previous_name"), "原姓名（请重新选择奖金接收人）")
                self.respond(200, {"ok": True, **app.execute(action, document)})
            except (LedgerError, OSError, sqlite3.Error) as error:
                self.respond(400, error_result(error))

    # Browser operations are serialized; SQLite coordinates writes from other processes.
    return HTTPServer(("127.0.0.1", settings.port), Handler)


def serve(settings: Settings, open_browser: bool = True) -> int:
    with create_server(settings) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"人工录入入口：{url}\n保持此窗口打开；按 Ctrl+C 停止。", flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
