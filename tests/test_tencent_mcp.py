import copy
import io
import json
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.app import Application
from lol_match_ledger.cli import main
from lol_match_ledger.config import Settings
from lol_match_ledger.errors import LedgerError
from lol_match_ledger.jsonio import save_json
from lol_match_ledger.tencent.auth import read_credentials, refresh
from lol_match_ledger.tencent.client import TencentClient
from lol_match_ledger.tencent.mcp import TencentMcpClient, _Service, _encode
from lol_match_ledger.tencent.sync import sync
from test_tencent import report


def response(value, content_type="application/json", session=None):
    result = io.BytesIO(value if isinstance(value, bytes) else _encode(value))
    result.headers = Message()
    result.headers["Content-Type"] = content_type
    if session:
        result.headers["Mcp-Session-Id"] = session
    return result


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "token.json"

    def tearDown(self):
        self.directory.cleanup()

    def test_token_cli_masks_input_and_never_returns_credentials(self):
        with patch.dict("os.environ", {"TENCENT_DOCS_TOKEN": ""}), \
             patch("getpass.getpass", return_value="private-token"), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(["--credentials", str(self.path), "auth-token"]), 0)
        self.assertTrue(json.loads(output.getvalue())["configured"])
        self.assertNotIn("private-token", output.getvalue())
        self.assertEqual(read_credentials(self.path), {"token": "private-token"})

    def test_environment_fallback_and_explicit_credentials_take_precedence(self):
        with patch.dict("os.environ", {"TENCENT_DOCS_TOKEN": "environment-token"}):
            self.assertEqual(read_credentials(self.path), {"token": "environment-token"})
            save_json(self.path, {"token": "file-token"})
            self.assertEqual(read_credentials(self.path), {"token": "file-token"})
            settings = Settings(credentials=self.path, target=self.path.with_name("target.json"))
            app = Application(settings)
            self.assertIsInstance(app._client(), TencentMcpClient)
            save_json(self.path, {"client_id": "client", "open_id": "user", "access_token": "oauth-token"})
            self.assertIsInstance(app._client(), TencentClient)
            self.path.unlink()
            save_json(settings.target, {"file_id": "file", "url": "https://docs.qq.com/sheet/test"})
            self.assertTrue(app.tencent_status()["configured"])

    def test_personal_token_does_not_prompt_for_oauth_refresh(self):
        save_json(self.path, {"token": "private-token"})
        with patch("getpass.getpass") as prompt, self.assertRaisesRegex(LedgerError, "auth-token"):
            refresh(self.path)
        prompt.assert_not_called()


class McpTransportTests(unittest.TestCase):
    def test_initialization_session_headers_json_and_text_results(self):
        service = _Service("/openapi/mcp", "private-token", 12)
        replies = [response({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05"}}, session="session"),
                   response(b""), response({"id": 2, "result": {"structuredContent": {"file_id": "file"}}}),
                   response({"id": 3, "result": {"content": [{"type": "text", "text": '{"data":{"sheets":[]},"code":0}'}]}})]
        with patch("urllib.request.urlopen", side_effect=replies) as send:
            self.assertEqual(service.call("manage.create_file", {"title": "测试"}), {"file_id": "file"})
            self.assertEqual(service.call("manage.query_file_info", {"file_id": "file"}), {"sheets": []})
        messages = [json.loads(call.args[0].data) for call in send.call_args_list]
        self.assertEqual([m["method"] for m in messages], ["initialize", "notifications/initialized", "tools/call", "tools/call"])
        self.assertNotIn("id", messages[1])
        sent = send.call_args_list[2].args[0]
        self.assertEqual(sent.full_url, "https://docs.qq.com/openapi/mcp")
        self.assertEqual(sent.get_header("Authorization"), "private-token")
        self.assertEqual(sent.get_header("Mcp-session-id"), "session")
        self.assertEqual(sent.get_header("Mcp-protocol-version"), "2024-11-05")
        self.assertEqual(send.call_args.kwargs["timeout"], 12)

    def test_sse_ignores_notifications_and_matches_multiline_result(self):
        service = _Service("/api/v6/sheet/mcp", "token", 30)
        service.initialized = True
        stream = (b': heartbeat\n\nevent: message\ndata: {"method":"notifications/message"}\n\n'
                  b'event: message\ndata: {"jsonrpc":"2.0","id":1,\n'
                  b'data: "result":{"structuredContent":{"sheets":[]}}}\n\n')
        with patch("urllib.request.urlopen", return_value=response(stream, "text/event-stream")):
            self.assertEqual(service.call("get_sheet_info", {"file_id": "file"}), {"sheets": []})

    def test_rpc_tool_and_business_errors_never_become_success_or_expose_token(self):
        cases = [({"error": {"code": -32602, "message": "private-token"}}, "MCP 调用失败"),
                 ({"result": {"isError": True, "content": [{"type": "text", "text": "400006 private-token"}]}}, "400006"),
                 ({"result": {"structuredContent": {"error": "400007 private-token"}}}, "400007"),
                 ({"result": {"structuredContent": {"code": 123, "data": {}}}}, "MCP 调用失败"),
                 ({"result": {"content": [{"type": "text", "text": "private-token"}]}}, "有效 JSON"),
                 ({"result": {}}, "有效 JSON"),
                 ({"result": None}, "result"),
                 ({"id": 999, "result": {}}, "请求结果")]
        for envelope, expected in cases:
            with self.subTest(envelope=envelope):
                service = _Service("/api/v6/sheet/mcp", "private-token", 30)
                service.initialized = True
                value = {"id": 1, **envelope}
                with patch("urllib.request.urlopen", return_value=response(value)), self.assertRaisesRegex(LedgerError, expected) as caught:
                    service.call("get_sheet_info", {"file_id": "file"})
                self.assertNotIn("private-token", str(caught.exception))

    def test_network_http_and_invalid_json_errors_are_sanitized(self):
        cases = [(urllib.error.HTTPError("https://private-token", 401, "private-token", {}, None), "401"),
                 (urllib.error.URLError("private-token"), "网络"), (TimeoutError("private-token"), "网络")]
        for failure, expected in cases:
            service = _Service("/openapi/mcp", "private-token", 30)
            with patch("urllib.request.urlopen", side_effect=failure), self.assertRaisesRegex(LedgerError, expected) as caught:
                service.call("manage.create_file", {})
            self.assertNotIn("private-token", str(caught.exception))
        with patch("urllib.request.urlopen", return_value=response(b"private-token")), self.assertRaisesRegex(LedgerError, "无效 JSON"):
            service.call("manage.create_file", {})


class McpPublicationTests(unittest.TestCase):
    def setUp(self):
        self.client = TencentMcpClient({"token": "token"})

    def test_sync_freezes_header_row_and_first_column_on_every_sync(self):
        titles = ("个人统计", "比赛记录", "小局明细", "人员名单")
        metadata = [{"sheet_id": f"s{i}", "sheet_name": title, "row_count": 200, "col_count": 26,
                     "used_range": {"row_count": 0, "col_count": 0}}
                    for i, title in enumerate((*titles, "朋友备注"))]
        freezes = []

        def server(name, arguments):
            if name == "get_sheet_info":
                return {"sheets": metadata}
            if name == "set_freeze":
                freezes.append(copy.deepcopy(arguments))
            return {}

        with tempfile.TemporaryDirectory() as directory, patch.object(self.client._sheet, "call", side_effect=server):
            state = Path(directory) / "sync.json"
            for snapshot in (report(1), report()):
                freezes.clear()
                self.assertTrue(sync(self.client, "file", snapshot, state)["synced"])
                self.assertEqual(freezes, [{"file_id": "file", "sheet_id": f"s{i}", "row_count": 1, "col_count": 1}
                                          for i in range(len(titles))])

    def test_failed_freeze_keeps_sync_incomplete_and_retry_clears_old_rows(self):
        metadata = [{"sheet_id": title, "sheet_name": title, "row_count": 200, "col_count": 26,
                     "used_range": {"row_count": 0, "col_count": 0}}
                    for title in ("个人统计", "比赛记录", "小局明细", "人员名单")]
        writes = []
        failed = False

        def server(name, arguments):
            nonlocal failed
            if name == "get_sheet_info":
                return {"sheets": metadata}
            if name == "set_range_value":
                writes.append(copy.deepcopy(arguments))
            if name == "set_freeze" and not failed:
                failed = True
                raise LedgerError("模拟冻结设置失败")
            return {}

        with tempfile.TemporaryDirectory() as directory, patch.object(self.client._sheet, "call", side_effect=server):
            state = Path(directory) / "sync.json"
            with self.assertRaisesRegex(LedgerError, "冻结设置失败"):
                sync(self.client, "file", report(3), state)
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertFalse(saved["complete"])
            self.assertEqual(saved["sheets"]["个人统计"]["rows"], 4)
            writes.clear()
            self.assertTrue(sync(self.client, "file", report(1), state)["synced"])
            stale = [value for value in writes[0]["values"] if value["row"] > 1]
            self.assertEqual(len(stale), 40)
            self.assertTrue(all(value["string_value"] == "" for value in stale))
            self.assertTrue(json.loads(state.read_text(encoding="utf-8"))["complete"])

    def test_sheet_capacity_and_used_extent_are_distinct(self):
        sheets = [{"sheet_id": "s1", "sheet_name": "个人统计", "row_count": 200, "col_count": 26,
                   "used_range": {"row_count": 4, "col_count": 16}},
                  {"sheet_id": "s2", "sheet_name": "奖金明细", "row_count": 200, "col_count": 26}]
        with patch.object(self.client._sheet, "call", return_value={"sheets": sheets}):
            first, fallback = self.client.sheets("file")
        self.assertEqual((first["rowCount"], first["rowTotal"]), (4, 200))
        self.assertEqual((fallback["rowCount"], fallback["columnCount"]), (200, 26))

    def test_typed_writes_keep_formula_like_text_and_explicit_empty_cells(self):
        request = {"updateRangeRequest": {"sheetId": "sheet", "gridData": {"startRow": 0, "startColumn": 1,
                   "rows": [{"values": [{"cellValue": {"text": "=1+1"}}, {"cellValue": {"number": 12.34}},
                                         {"cellValue": {"text": ""}}]}]}}}
        calls = []
        with patch.object(self.client._sheet, "call", side_effect=lambda name, args: calls.append((name, copy.deepcopy(args))) or {}):
            self.client.update("file", [request])
        name, args = calls[0]
        self.assertEqual(name, "set_range_value")
        self.assertEqual([v["value_type"] for v in args["values"]], ["STRING", "NUMBER", "STRING"])
        self.assertEqual(args["values"][0]["string_value"], "=1+1")
        self.assertEqual(args["values"][2]["string_value"], "")
        self.assertEqual(calls[1][1]["end_col"], 3)

    def test_mcp_payloads_split_by_utf8_bytes_and_keep_coordinates(self):
        request = {"updateRangeRequest": {"sheetId": "sheet", "gridData": {"startRow": 7, "startColumn": 2,
                   "rows": [{"values": [{"cellValue": {"text": "中文" * 20}} for _ in range(4)]} for _ in range(4)]}}}
        calls = []
        with patch("lol_match_ledger.tencent.mcp.MAX_BODY_BYTES", 1100), \
             patch.object(self.client._sheet, "call", side_effect=lambda name, args: calls.append(copy.deepcopy(args)) or {}):
            self.client.update("file", [request])
        self.assertGreater(len(calls), 1)
        coordinates = [(v["row"], v["col"]) for call in calls for v in call["values"]]
        self.assertEqual(coordinates, [(r, c) for r in range(7, 11) for c in range(2, 6)])
        for call in calls:
            envelope = {"jsonrpc": "2.0", "id": 999, "method": "tools/call",
                        "params": {"name": "set_range_value", "arguments": call}}
            self.assertLess(len(_encode(envelope)), 1100)

    def test_failed_upload_records_extent_and_retry_removes_old_rows(self):
        metadata = [{"sheet_id": title, "sheet_name": title, "row_count": 200, "col_count": 26,
                     "used_range": {"row_count": 0, "col_count": 0}}
                    for title in ("个人统计", "比赛记录", "小局明细", "人员名单")]
        writes = []
        failed = False

        def server(name, arguments):
            nonlocal failed
            if name == "get_sheet_info":
                return {"sheets": metadata}
            if name == "set_range_value":
                writes.append(copy.deepcopy(arguments))
                if not failed:
                    failed = True
                    raise LedgerError("模拟腾讯写入后响应丢失")
            return {}

        with tempfile.TemporaryDirectory() as directory, patch.object(self.client._sheet, "call", side_effect=server):
            state = Path(directory) / "sync.json"
            with self.assertRaises(LedgerError):
                sync(self.client, "file", report(3), state)
            self.assertFalse(json.loads(state.read_text(encoding="utf-8"))["complete"])
            writes.clear()
            self.assertTrue(sync(self.client, "file", report(1), state)["synced"])
            stale = [v for v in writes[0]["values"] if v["row"] > 1]
            self.assertEqual(len(stale), 40)
            self.assertTrue(all(v["string_value"] == "" for v in stale))
            self.assertTrue(json.loads(state.read_text(encoding="utf-8"))["complete"])


if __name__ == "__main__":
    unittest.main()
