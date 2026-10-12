import json
import secrets
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .cli import load_document, publish
from .ledger import Ledger, LedgerError, record


def tencent_status(args):
    authorized = Path(args.credentials).is_file()
    if not Path(args.target).is_file():
        return {"configured": False, "message": "腾讯尚未接入。可以先录入，接入方法见 README。"}
    try:
        target = load_document(args.target)
        if not isinstance(target, dict) or not target.get("file_id"):
            raise ValueError()
        url = target.get("url", "")
        if not isinstance(url, str) or urlsplit(url).scheme != "https" or urlsplit(url).hostname != "docs.qq.com":
            url = ""
    except (OSError, ValueError):
        return {"configured": False, "message": "腾讯目标配置无效，请按 README 检查接入配置。"}
    message = ("腾讯接入文件已配置。录入后点击同步，以同步结果为准。" if authorized
               else "缺少腾讯授权。可以先录入，接入方法见 README。")
    return {"configured": authorized, "message": message, "url": url}


def create_server(args):
    if not 0 <= args.port <= 65535:
        raise LedgerError("端口必须在 0 到 65535 之间")
    token = secrets.token_urlsafe(32)
    page = Path(__file__).with_name("web.html").read_text(encoding="utf-8").replace("__LEDGER_TOKEN__", token)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments):
            pass

        def respond(self, status, value, html=False):
            body = value.encode("utf-8") if html else json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", f"default-src 'none'; script-src 'nonce-{token}'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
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
                self.respond(200, page, html=True)
            elif self.path == "/api/state":
                self.run_action("state", {})
            else:
                self.respond(404, {"ok": False, "error": "页面不存在"})

        def do_POST(self):
            if not self.allowed(api=True):
                return
            try:
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise LedgerError("请求必须使用 JSON")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024 * 1024:
                    raise LedgerError("请求数据必须在 1 MB 以内")
                document = record(json.loads(self.rfile.read(length).decode("utf-8")), "请求")
            except (ValueError, UnicodeError) as error:
                self.respond(400, {"ok": False, "error": str(error)})
                return
            self.run_action(self.path.removeprefix("/api/"), document)

        def run_action(self, action, document):
            ledger = None
            try:
                ledger = Ledger(args.db)
                if action == "state":
                    result = {"report": ledger.report(), "tencent": tencent_status(args)}
                elif action == "players":
                    result = ledger.import_players(document)
                elif action == "series":
                    result = ledger.add_series(document)
                elif action == "import":
                    replace = document.get("replace", False)
                    if type(replace) is not bool:
                        raise LedgerError("replace 必须是布尔值")
                    result = ledger.import_games(document.get("games"), replace=replace)
                elif action == "reward":
                    result = ledger.set_reward(document.get("series_id"), document.get("player_id"),
                                               document.get("amount"), document.get("paid", "0"))
                elif action == "delete-game":
                    result = ledger.delete_game(document.get("series_id"), document.get("game_number"))
                elif action == "delete-reward":
                    result = ledger.delete_reward(document.get("series_id"), document.get("player_id"))
                elif action == "sync":
                    result = publish(args, ledger)
                else:
                    self.respond(404, {"ok": False, "error": "接口不存在"})
                    return
                self.respond(200, {"ok": True, **result})
            except (LedgerError, OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
                self.respond(400, {"ok": False, "error": str(error)})
            finally:
                if ledger is not None:
                    ledger.close()

    # Serialize browser operations; each request reopens the same ledger used by the CLI.
    return HTTPServer(("127.0.0.1", args.port), Handler)


def serve(args):
    with create_server(args) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"人工录入入口：{url}\n保持此窗口打开；按 Ctrl+C 停止。", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
