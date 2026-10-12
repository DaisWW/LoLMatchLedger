import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.ledger import LedgerError
from lol_match_ledger.tencent import TencentClient, _request, authorize, read_credentials, refresh, sync, tables


def report(players=0):
    return {"players": [{"id": f"p{i}", "name": f"选手{i}", "accounts": ["=危险昵称"],
                         "games": 1, "game_wins": 1, "game_win_rate": 1, "series": 1,
                         "completed_series": 1, "series_wins": 1, "series_win_rate": 1,
                         "kills": 5, "deaths": 0, "assists": 2, "kda": None,
                         "reward": "12.34", "paid": "2.00", "unpaid": "10.34"} for i in range(players)],
            "series": [], "games": [], "rewards": []}


class FakeClient:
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
        self.assertEqual(row[12]["cellValue"], {"text": "无死亡"})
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
        self.assertEqual(len(self.client.metadata), 5)

    def test_chunks_respect_api_limits(self):
        self.client.metadata["个人统计"] = {"title": "个人统计", "sheetId": "个人统计", "rowTotal": 1500, "columnTotal": 16}
        sync(self.client, "file", report(1300), self.state)
        writes = [r for r in self.client.writes if r["sheetId"] == "个人统计"]
        self.assertEqual([r["gridData"]["startRow"] for r in writes], [0, 625, 1250])
        self.assertEqual(sum(len(r["gridData"]["rows"]) for r in writes), 1301)

    def test_new_sheet_capacity_respects_creation_limit(self):
        with self.assertRaisesRegex(LedgerError, "扩展"):
            sync(self.client, "file", report(1300), self.state)
        self.assertEqual(self.client.metadata["个人统计"]["rowTotal"], 625)
        self.assertFalse(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_existing_capacity_is_checked_without_deleting_sheets(self):
        self.client.metadata["个人统计"] = {"title": "个人统计", "sheetId": "p", "rowTotal": 1, "columnTotal": 16}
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

    def test_text_is_written_as_text_and_never_as_a_formula(self):
        sync(self.client, "file", report(1), self.state)
        roster = next(r for r in self.client.writes if r["sheetId"] == "人员名单")
        self.assertEqual(roster["gridData"]["rows"][1]["values"][2]["cellValue"], {"text": "=危险昵称"})
        self.assertEqual(tables(report(0))["个人统计"][0][12], "累计KDA")

    def test_authorization_stores_tokens_without_returning_them(self):
        credentials = Path(self.directory.name) / "credentials.json"
        response = {"access_token": "fake-access", "refresh_token": "fake-refresh", "user_id": "fake-user", "expires_in": 3600}
        with patch("lol_match_ledger.tencent.secrets.token_urlsafe", return_value="state"), \
             patch("lol_match_ledger.tencent.getpass.getpass", side_effect=["fake-secret", "https://example.com/callback?code=fake-code&state=state"]), \
             patch("lol_match_ledger.tencent.webbrowser.open"), \
             patch("lol_match_ledger.tencent._request", return_value=response) as request, \
             patch.dict("os.environ", {"TENCENT_CLIENT_SECRET": ""}), patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(authorize(credentials, "client", "https://example.com/callback"), {"authorized": True})
        self.assertNotIn("fake-access", output.getvalue())
        self.assertNotIn("fake-secret", output.getvalue())
        self.assertEqual(read_credentials(credentials)["open_id"], "fake-user")
        self.assertIn("grant_type=authorization_code", request.call_args.args[0])

    def test_authorization_rejects_wrong_state_before_token_exchange(self):
        with patch("lol_match_ledger.tencent.secrets.token_urlsafe", return_value="state"), \
             patch("lol_match_ledger.tencent.getpass.getpass", side_effect=["secret", "https://example.com/callback?code=code&state=wrong"]), \
             patch("lol_match_ledger.tencent.webbrowser.open"), \
             patch("lol_match_ledger.tencent._request") as request, \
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
             patch("lol_match_ledger.tencent._request", return_value={"access_token": "new", "expires_in": 3600}):
            self.assertEqual(refresh(credentials), {"refreshed": True})
        result = read_credentials(credentials)
        self.assertEqual(result["access_token"], "new")
        self.assertEqual(result["refresh_token"], "refresh")


if __name__ == "__main__":
    unittest.main()
