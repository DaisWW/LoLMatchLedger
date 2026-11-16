import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.app import Application
from lol_match_ledger.config import Settings
from lol_match_ledger.errors import LedgerError, SyncFailed, error_result
from lol_match_ledger.tencent.auth import authorize, read_credentials, refresh
from lol_match_ledger.tencent.client import TencentClient, _request
from lol_match_ledger.tencent.sync import sync
from lol_match_ledger.tencent.tables import tables
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import public_report
from test_ledger import game, roster, screenshot


def report(players=0):
    return {"players": [{"id": f"p{i}", "name": f"选手{i}", "accounts": ["=危险昵称"], "game_ids": [],
                         "games": 1, "game_wins": 1, "game_win_rate": 1, "series": 1,
                         "completed_series": 1, "series_wins": 1, "series_win_rate": 1,
                         "kills": 5, "deaths": 0, "assists": 2, "kda": None,
                         "avg_kills": 5, "avg_deaths": 0, "avg_assists": 2, "avg_rating": None,
                         "winner_mvp": None, "loser_mvp": None, "mvp_rate": None,
                         "common_positions": [], "position_games": 0, "unknown_position_games": 1,
                         "reward": "12.34"} for i in range(players)],
            "series": [], "games": [], "rewards": []}


class FakeClient:
    supports_images = False
    supports_freeze = False

    def __init__(self):
        self.metadata = {}
        self.writes = []
        self.fail_next_write = False

    def sheets(self, file_id):
        return list(self.metadata.values())

    def update(self, file_id, requests):
        if len(requests) > 5:
            raise AssertionError("batch exceeds Tencent limit")
        for request in requests:
            if "addSheetRequest" in request:
                r = request["addSheetRequest"]
                if r["rowCount"] * r["columnCount"] > 10000:
                    raise AssertionError("new sheet exceeds Tencent cell limit")
                self.metadata[r["title"]] = {"title": r["title"], "sheetId": r["title"],
                    "rowTotal": r["rowCount"], "columnTotal": r["columnCount"], "rowCount": 0, "columnCount": 0}
            else:
                if self.fail_next_write:
                    self.fail_next_write = False
                    raise LedgerError("模拟网络断开")
                r = request["updateRangeRequest"]
                grid = r["gridData"]
                count = len(grid["rows"])
                columns = len(grid["rows"][0]["values"])
                if count > 1000 or count * columns > 10000:
                    raise AssertionError("range exceeds Tencent limit")
                self.writes.append(r)

    def delete_sheet(self, file_id, sheet_id):
        title = next(title for title, meta in self.metadata.items() if meta["sheetId"] == sheet_id)
        del self.metadata[title]

    def read_cells(self, file_id, sheet_id, end_row, end_col):
        return {"cells": []}

    def has_sheet_objects(self, file_id, sheet_id):
        return False


class TencentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state = Path(self.directory.name) / "sync.json"
        self.client = FakeClient()

    def tearDown(self):
        self.directory.cleanup()

    def test_sync_retry_clears_removed_rows_and_keeps_numbers_typed(self):
        sync(self.client, "file", report(2), self.state)
        row = self.client.writes[0]["gridData"]["rows"][1]["values"]
        self.assertEqual(row[4]["cellValue"], {"number": 100})
        self.assertEqual(row[11]["cellValue"], {"text": "无死亡"})
        self.client.writes.clear()
        sync(self.client, "file", report(1), self.state)
        cleared = self.client.writes[0]["gridData"]["rows"][2]["values"]
        self.assertTrue(all(cell["cellValue"] == {"text": ""} for cell in cleared))
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_failed_sync_preserves_extent_and_does_not_report_success(self):
        self.client.fail_next_write = True
        with self.assertRaises(LedgerError):
            sync(self.client, "file", report(3), self.state)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertFalse(state["complete"])
        self.assertEqual(state["sheets"]["个人统计"]["rows"], 4)
        sync(self.client, "file", report(1), self.state)
        self.assertEqual(len(self.client.writes[0]["gridData"]["rows"]), 4)
        self.assertEqual(len(self.client.metadata), 4)

    def test_sync_blocks_other_process_before_snapshot_and_releases_on_failure(self):
        file_id = "test-" + uuid.uuid4().hex
        script = """
import json
import sys
sys.path.insert(0, "tests")
from test_tencent import FakeClient, report
from lol_match_ledger.errors import LedgerError
from lol_match_ledger.tencent.sync import sync
snapshot_called = False
def snapshot():
    global snapshot_called
    snapshot_called = True
    return report(1)
try:
    result = sync(FakeClient(), sys.argv[1], snapshot, sys.argv[2])
except LedgerError as error:
    result = {"error": str(error)}
print(json.dumps({**result, "snapshot_called": snapshot_called}, ensure_ascii=True))
"""

        def run_other_sync():
            process = subprocess.run([sys.executable, "-c", script, file_id, str(self.state.with_name("other.json"))],
                                     cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                     text=True, encoding="utf-8", timeout=10)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            return json.loads(process.stdout)

        competing = []

        def interrupt_upload(*arguments):
            competing.append(run_other_sync())
            raise LedgerError("模拟上传失败")

        with patch.object(self.client, "update", side_effect=interrupt_upload), self.assertRaisesRegex(LedgerError, "上传失败"):
            sync(self.client, file_id, lambda: report(1), self.state)
        self.assertIn("正在同步", competing[0]["error"])
        self.assertFalse(competing[0]["snapshot_called"])
        self.assertFalse(self.state.with_name("other.json").exists())
        retried = run_other_sync()
        self.assertTrue(retried["synced"])
        self.assertTrue(retried["snapshot_called"])

    def test_sync_rejects_interleaved_uploads_in_same_process(self):
        older, newer = report(1), report(1)
        older["players"][0]["name"] = "旧姓名"
        newer["players"][0]["name"] = "新姓名"
        sync(self.client, "file", older, self.state)
        original_update = self.client.update
        attempts = []

        def try_newer_upload(file_id, requests):
            original_update(file_id, requests)
            if not attempts:
                with self.assertRaisesRegex(LedgerError, "正在同步"):
                    sync(self.client, file_id, newer, self.state)
                attempts.append("blocked")

        self.client.writes.clear()
        with patch.object(self.client, "update", side_effect=try_newer_upload):
            sync(self.client, "file", older, self.state)
        self.assertEqual(attempts, ["blocked"])
        for title in ("个人统计", "人员名单"):
            written = next(r for r in self.client.writes if r["sheetId"] == title)
            self.assertEqual(written["gridData"]["rows"][1]["values"][0]["cellValue"], {"text": "旧姓名"})
        sync(self.client, "file", lambda: newer, self.state)
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_chunks_respect_api_limits(self):
        self.client.metadata["个人统计"] = {"title": "个人统计", "sheetId": "个人统计", "rowTotal": 1500, "columnTotal": 26}
        sync(self.client, "file", report(1300), self.state)
        writes = [r for r in self.client.writes if r["sheetId"] == "个人统计"]
        self.assertEqual([r["gridData"]["startRow"] for r in writes], [0, 500, 1000])
        self.assertEqual(sum(len(r["gridData"]["rows"]) for r in writes), 1301)

    def test_new_sheet_capacity_respects_creation_limit(self):
        with self.assertRaisesRegex(LedgerError, "扩展"):
            sync(self.client, "file", report(1300), self.state)
        self.assertEqual(self.client.metadata["个人统计"]["rowTotal"], 500)
        self.assertFalse(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_existing_capacity_is_checked_without_deleting_sheets(self):
        self.client.metadata["个人统计"] = {"title": "个人统计", "sheetId": "p", "rowTotal": 1, "columnTotal": 26}
        with self.assertRaisesRegex(LedgerError, "扩展"):
            sync(self.client, "file", report(2), self.state)
        self.assertEqual(self.client.writes, [])

    def test_request_handles_business_error_and_does_not_expose_secrets(self):
        response = io.BytesIO(json.dumps({"ret": 37019, "msg": "secret"}).encode())
        with patch("urllib.request.urlopen", return_value=response), self.assertRaisesRegex(LedgerError, "37019") as error:
            _request("/oauth/v2/token?client_secret=secret")
        self.assertNotIn("secret", str(error.exception))
        http_error = urllib.error.HTTPError("https://secret", 401, "secret", {}, None)
        with patch("urllib.request.urlopen", side_effect=http_error), self.assertRaises(LedgerError) as error:
            _request("/oauth/v2/token?client_secret=secret")
        self.assertNotIn("secret", str(error.exception))

    def test_http_adapter_uses_headers_and_form_document_creation(self):
        response = io.BytesIO(json.dumps({"ret": 0, "data": {"ID": "file", "url": "https://docs.qq.com/sheet/test"}}).encode())
        client = TencentClient({"client_id": "client", "open_id": "user", "access_token": "token"})
        with patch("urllib.request.urlopen", return_value=response) as request:
            self.assertEqual(client.create_document("LOL 比赛账本")["file_id"], "file")
        sent = request.call_args.args[0]
        self.assertEqual(sent.get_header("Access-token"), "token")
        self.assertEqual(sent.get_method(), "POST")
        self.assertIn(b"type=sheet", sent.data)

    def test_oauth_sync_keeps_supported_snapshot_operations(self):
        client = TencentClient({"client_id": "client", "open_id": "user", "access_token": "token"})
        metadata = [{"title": title, "sheetId": title, "rowTotal": 200, "columnTotal": 26}
                    for title in tables(report())]
        with patch.object(client, "sheets", return_value=metadata), patch.object(client, "update") as update:
            self.assertTrue(sync(client, "file", report(), self.state)["synced"])
        self.assertEqual(update.call_count, 4)
        for call in update.call_args_list:
            self.assertTrue(all(set(request) == {"updateRangeRequest"} for request in call.args[1]))

    def test_request_construction_errors_are_sanitized(self):
        for error in (ValueError("private-token"), UnicodeError("private-token")):
            with self.subTest(error=type(error).__name__), \
                 patch("urllib.request.Request", side_effect=error), \
                 patch("urllib.request.urlopen") as send, \
                 self.assertRaisesRegex(LedgerError, "授权或请求格式无效") as caught:
                _request("/openapi/test")
            send.assert_not_called()
            self.assertNotIn("private-token", str(caught.exception))

    def test_invalid_oauth_headers_fail_without_network_or_token_exposure(self):
        for token in ("private-token\nextra", "private-token令牌"):
            with self.subTest(token=token):
                client = TencentClient({"client_id": "client", "open_id": "user", "access_token": token})
                with patch("http.client.HTTPSConnection.connect", side_effect=AssertionError("unexpected network")) as connect, \
                     self.assertRaisesRegex(LedgerError, "授权或请求格式无效") as caught:
                    client.update("file", [{}])
                connect.assert_not_called()
                self.assertNotIn("private-token", str(caught.exception))

    def test_invalid_json_keeps_its_specific_error(self):
        for data in (b"not json", b"\xff"):
            with self.subTest(data=data), \
                 patch("urllib.request.urlopen", return_value=io.BytesIO(data)), \
                 self.assertRaisesRegex(LedgerError, "无效 JSON"):
                _request("/openapi/test")

    def test_import_sync_with_invalid_oauth_header_preserves_local_result(self):
        root = Path(self.directory.name)
        settings = Settings(db=root / "ledger.sqlite3", credentials=root / "credentials.json",
                            target=root / "target.json")
        settings.credentials.write_text(json.dumps({"client_id": "client", "open_id": "user",
                                                    "access_token": "private-token\nextra"}), encoding="utf-8")
        settings.target.write_text('{"file_id":"file"}', encoding="utf-8")
        app = Application(settings)
        app.execute("players", roster())
        app.execute("series", {"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})
        document = {"games": [{**game(), "source": "人工录入"}], "sync": True}
        with patch("http.client.HTTPSConnection.connect", side_effect=AssertionError("unexpected network")) as connect, \
             self.assertRaises(SyncFailed) as caught:
            app.execute("import", document)
        connect.assert_not_called()
        failure = error_result(caught.exception)
        self.assertTrue(failure["local_saved"])
        self.assertFalse(failure["synced"])
        self.assertNotIn("private-token", json.dumps(failure))
        self.assertEqual(len(app.execute("report")["games"]), 10)
        retry = app.execute("import", {**document, "sync": False})
        self.assertEqual(retry["games"][0]["status"], "unchanged")
        self.assertEqual(app.execute("report")["series"][0]["games"], 1)

    def test_text_is_written_as_text_and_never_as_a_formula(self):
        data = report(1)
        data["players"][0]["name"] = "=危险昵称"
        data["players"][0]["game_ids"] = ["=危险ID#123", "第二账号#456"]
        sync(self.client, "file", data, self.state)
        roster = next(r for r in self.client.writes if r["sheetId"] == "人员名单")
        self.assertEqual(roster["gridData"]["rows"][1]["values"][0]["cellValue"], {"text": "=危险昵称"})
        self.assertEqual(roster["gridData"]["rows"][1]["values"][1]["cellValue"], {"text": "=危险ID#123\n第二账号#456"})
        self.assertEqual(tables(report(0))["个人统计"][0][11], "累计KDA")

    def test_screenshot_view_keeps_raw_data_and_rewards_in_local_report(self):
        with Ledger(Path(self.directory.name) / "ledger.sqlite3") as ledger:
            ledger.import_players(roster())
            ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})
            ledger.import_games([{**game(), "screenshot": screenshot()}, game(2)])
            ledger.set_reward("s1", "p0", "500")
            content = tables(ledger.report())
            self.assertEqual(content, tables(public_report(ledger.report())))
            raw = ledger.report()
            self.assertEqual(raw["screenshots"][0]["screenshot"]["players"][0]["gold"], "26.27k")
            self.assertEqual(raw["rewards"][0]["amount"], "500.00")
        self.assertEqual(content["小局明细"][0], ["日期", "第1局", "第2局", "第3局", "第4局", "第5局"])
        self.assertEqual(content["小局明细"][1], ["2026-10-12", {"image": "局1.png"}, {"image": "局2.png"}, "", "", ""])
        self.assertEqual(len(content["小局明细"]), 2)
        self.assertNotIn("奖金明细", content)
        self.assertEqual(content["人员名单"][0], ["姓名", "游戏ID"])
        self.assertTrue(all("人员ID" not in rows[0] for rows in content.values()))
        self.assertNotIn("已发(元)", content["个人统计"][0])

    def test_removed_columns_clear_previous_id_and_alias_values(self):
        widths = {"个人统计":21,"比赛记录":9,"小局明细":20,"人员名单":3}
        self.state.write_text(json.dumps({"file_id":"file", "sheets":{
            title:{"rows":3,"columns":width} for title,width in widths.items()}}),encoding="utf-8")
        content = tables(report(1))
        sync(self.client, "file", report(1), self.state)
        for write in self.client.writes:
            title = write["sheetId"]
            width = len(content[title][0])
            rows = write["gridData"]["rows"]
            self.assertEqual(len(rows[0]["values"]),widths[title])
            for row in rows:
                self.assertTrue(all(cell["cellValue"]=={"text":""} for cell in row["values"][width:]))
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["sheets"]["个人统计"]["columns"],20)
        self.assertEqual(state["sheets"]["人员名单"]["columns"],2)

    def test_configured_timeout_empty_success_and_invalid_api_data(self):
        client = TencentClient({"client_id": "client", "open_id": "user", "access_token": "token"}, timeout=12)
        response = io.BytesIO(b'{"ret":0,"data":null}')
        with patch("urllib.request.urlopen", return_value=response) as request:
            client.update("file", [{"updateRangeRequest": {}}])
        self.assertEqual(request.call_args.kwargs["timeout"], 12)
        response = io.BytesIO(b'{"ret":0,"data":[]}')
        with patch("urllib.request.urlopen", return_value=response), self.assertRaises(LedgerError):
            client.sheets("file")
        with patch("urllib.request.urlopen") as request, self.assertRaises(LedgerError):
            client.update("file", [{}] * 6)
        request.assert_not_called()

    def test_malformed_sync_state_and_sheet_dimensions_fail_before_upload(self):
        self.state.write_text('{"file_id":"file","sheets":{"个人统计":{"rows":"bad"}}}', encoding="utf-8")
        with self.assertRaisesRegex(LedgerError, "整数"):
            sync(self.client, "file", report(1), self.state)
        self.assertEqual(self.client.writes, [])
        self.state.unlink()
        self.client.metadata["个人统计"] = {"title": "个人统计", "sheetId": "p", "rowCount": None}
        with self.assertRaisesRegex(LedgerError, "rowCount"):
            sync(self.client, "file", report(1), self.state)
        self.assertEqual(self.client.writes, [])
        self.assertFalse(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_authorization_stores_tokens_without_returning_them(self):
        credentials = Path(self.directory.name) / "credentials.json"
        response = {"access_token": "fake-access", "refresh_token": "fake-refresh", "user_id": "fake-user", "expires_in": 3600}
        with patch("lol_match_ledger.tencent.auth.secrets.token_urlsafe", return_value="state"), \
             patch("lol_match_ledger.tencent.auth.getpass.getpass", side_effect=["fake-secret", "https://example.com/callback?code=fake-code&state=state"]), \
             patch("lol_match_ledger.tencent.auth.webbrowser.open"), \
             patch("lol_match_ledger.tencent.auth._request", return_value=response) as request, \
             patch.dict("os.environ", {"TENCENT_CLIENT_SECRET": ""}), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(authorize(credentials, "client", "https://example.com/callback"), {"authorized": True})
        self.assertNotIn("fake-access", output.getvalue())
        self.assertNotIn("fake-secret", output.getvalue())
        self.assertEqual(read_credentials(credentials)["open_id"], "fake-user")
        self.assertIn("grant_type=authorization_code", request.call_args.args[0])

    def test_authorization_rejects_wrong_state_before_token_exchange(self):
        with patch("lol_match_ledger.tencent.auth.secrets.token_urlsafe", return_value="state"), \
             patch("lol_match_ledger.tencent.auth.getpass.getpass", side_effect=["secret", "https://example.com/callback?code=code&state=wrong"]), \
             patch("lol_match_ledger.tencent.auth.webbrowser.open"), \
             patch("lol_match_ledger.tencent.auth._request") as request, \
             patch.dict("os.environ", {"TENCENT_CLIENT_SECRET": ""}), patch("sys.stdout", new_callable=io.StringIO):
            with self.assertRaisesRegex(LedgerError, "state"):
                authorize(Path(self.directory.name) / "credentials.json", "client", "https://example.com/callback")
        request.assert_not_called()

    def test_refresh_preserves_refresh_token_when_not_rotated(self):
        credentials = Path(self.directory.name) / "credentials.json"
        credentials.write_text(json.dumps({"client_id": "client", "open_id": "user", "access_token": "expired",
                                          "refresh_token": "refresh", "expires_at": 0}), encoding="utf-8")
        with self.assertRaisesRegex(LedgerError, "过期"):
            read_credentials(credentials)
        with patch.dict("os.environ", {"TENCENT_CLIENT_SECRET": "secret"}), \
             patch("lol_match_ledger.tencent.auth._request", return_value={"access_token": "new", "expires_in": 3600}):
            self.assertEqual(refresh(credentials), {"refreshed": True})
        result = read_credentials(credentials)
        self.assertEqual(result["access_token"], "new")
        self.assertEqual(result["refresh_token"], "refresh")


if __name__ == "__main__":
    unittest.main()
