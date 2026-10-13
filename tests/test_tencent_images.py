import base64
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.errors import LedgerError
from lol_match_ledger.tencent.client import TencentClient
from lol_match_ledger.tencent.mcp import MAX_BODY_BYTES, TencentMcpClient, _Service
from lol_match_ledger.tencent.sync import _empty_sheet, sync
from lol_match_ledger.tencent.tables import tables
from test_tencent import FakeClient, report
from test_tencent_mcp import response


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class ImageClient(FakeClient):
    supports_images = True

    def __init__(self):
        super().__init__()
        self.images = {}
        self.clears = []
        self.dimensions = []
        self.fail_image = False

    def clear_image_cells(self, file_id, sheet_id, end_row):
        self.clears.append(end_row)
        self.images = {key: value for key, value in self.images.items() if key[0] != sheet_id or key[1] > end_row}

    def insert_image(self, file_id, sheet_id, row, column, content):
        self.images[sheet_id, row, column] = base64.b64decode(content)
        if self.fail_image:
            self.fail_image = False
            raise LedgerError("图片已写入但响应丢失")

    def set_dimensions(self, file_id, sheet_id, dimensions):
        self.dimensions.extend(copy.deepcopy(dimensions))


class ImageSyncTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.source = self.root / "original.png"
        self.source.write_bytes(PNG)
        self.state = self.root / "sync.json"
        self.client = ImageClient()
        self.report = report(1)
        self.report["series"] = [{"id": sid, "played_on": date, "format": "BO5", "team_a": "A", "team_b": "B",
                                  "score_a": 3, "score_b": 0, "winner": "A"}
                                 for sid, date in (("z-old", "2026-10-10"), ("a-new", "2026-10-12"))]
        # Ten performance rows must yield one screenshot per game.
        self.report["games"] = [{"series_id": sid, "game_number": number, "team": "A", "name": f"选手{i}",
                                 "source": str(self.source)} for sid, number in (("z-old", 1), ("a-new", 2), ("a-new", 1))
                                for i in range(10)]

    def tearDown(self):
        self.directory.cleanup()

    def test_original_images_order_and_repeat_sync_clear_old_images(self):
        rows = tables(self.report)["小局明细"]
        self.assertEqual([row[:3] for row in rows[1:]], [["2026-10-12", "a-new", 1],
                                                       ["2026-10-12", "a-new", 2], ["2026-10-10", "z-old", 1]])
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(list(self.client.images.values()), [PNG] * 3)
        self.assertEqual({key[1:] for key in self.client.images}, {(1, 3), (2, 3), (3, 3)})
        self.report["games"] = [row for row in self.report["games"] if row["series_id"] == "z-old"]
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.clears, [3, 3])
        self.assertEqual(self.client.images, {("小局明细", 1, 3): PNG})
        self.assertIn({"dimension_type": "row", "index": 3, "is_clear": True}, self.client.dimensions)
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_failed_image_upload_is_incomplete_and_retries_in_same_cells(self):
        self.client.fail_image = True
        with self.assertRaisesRegex(LedgerError, "响应丢失"):
            sync(self.client, "file", self.report, self.state)
        self.assertFalse(json.loads(self.state.read_text(encoding="utf-8"))["complete"])
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["sheets"]["小局明细"]["rows"], 4)
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(len(self.client.images), 3)
        self.assertEqual(self.client.clears, [3, 3])
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_missing_invalid_or_oversize_image_fails_before_remote_write(self):
        for value, expected in ((None, "无法读取"), (b"not a png", "支持 PNG"), (PNG, "10 MB")):
            with self.subTest(expected=expected):
                if value is None:
                    self.source.unlink()
                else:
                    self.source.write_bytes(value)
                with patch("lol_match_ledger.tencent.images.MAX_IMAGE_BYTES", 10 if expected == "10 MB" else 10_000), \
                     self.assertRaisesRegex(LedgerError, expected):
                    sync(self.client, "file", self.report, self.state)
                self.assertEqual(self.client.writes, [])
                self.assertEqual(self.client.metadata, {})
                self.assertFalse(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_oauth_images_fail_before_remote_write_and_manual_entry_has_no_image(self):
        client = TencentClient({"client_id": "c", "open_id": "o", "access_token": "t"})
        with patch.object(client, "request") as request, self.assertRaisesRegex(LedgerError, "auth-token"):
            sync(client, "file", self.report, self.state)
        request.assert_not_called()
        for row in self.report["games"]:
            row["source"] = "人工录入"
        sync(FakeClient(), "file", self.report, self.state)
        self.assertTrue(all(row[3] == "未提供原图" for row in tables(self.report)["小局明细"][1:]))

    def test_truncated_or_corrupted_png_fails_before_remote_write(self):
        damaged = bytearray(PNG)
        damaged[-5] ^= 1
        for data in (PNG[:33], bytes(damaged)):
            self.source.write_bytes(data)
            with self.assertRaisesRegex(LedgerError, "不完整或校验失败"):
                sync(self.client, "file", self.report, self.state)
            self.assertEqual(self.client.writes, [])

    def test_oauth_empty_check_preserves_unknown_values_and_rejects_missing_grid(self):
        client = TencentClient({"client_id": "c", "open_id": "o", "access_token": "t"})
        for cell in ({"time": "2026-10-12"}, {"location": "地点"}, {"select": "选项"}, {"link": {"url": "https://example.com"}}):
            with patch.object(client, "request", return_value={"gridData": {"rows": [{"values": [{"cellValue": cell}]}]}}):
                self.assertEqual(client.read_cells("file", "sheet", 0, 0)["cells"][0]["value_type"], "OTHER")
        with patch.object(client, "request", return_value={}), self.assertRaisesRegex(LedgerError, "gridData"):
            client.read_cells("file", "sheet", 0, 0)

    def test_deleted_reward_sheet_is_not_recreated_and_only_empty_default_is_removed(self):
        for title in ("奖金明细", "工作表1", "朋友备注"):
            self.client.metadata[title] = {"title": title, "sheetId": title, "rowCount": 1, "columnCount": 1}
        with patch.object(self.client, "read_cells", return_value={"cells": [{"value_type": "STRING", "string_value": ""}]}):
            sync(self.client, "file", report(1), self.state)
            sync(self.client, "file", report(1), self.state)
        self.assertNotIn("奖金明细", self.client.metadata)
        self.assertNotIn("工作表1", self.client.metadata)
        self.assertIn("朋友备注", self.client.metadata)
        self.client.metadata["工作表1"] = {"title": "工作表1", "sheetId": "default", "rowCount": 1, "columnCount": 1}
        for cell in ({"value_type": "NUMBER", "number_value": 0}, {"value_type": "STRING", "string_value": "保留"},
                     {"value_type": "STRING", "formula": "=1"}, {"value_type": "STRING", "rich_string": [{"text": "保留"}]},
                     {"value_type": "STRING", "hyperlinks": [{"url": "https://example.com"}]}):
            with patch.object(self.client, "read_cells", return_value={"cells": [cell]}):
                sync(self.client, "file", report(1), self.state)
            self.assertIn("工作表1", self.client.metadata)

    def test_empty_mcp_cells_ignore_default_numeric_and_boolean_fields(self):
        self.client.metadata["工作表1"] = {"title": "工作表1", "sheetId": "default", "rowCount": 1, "columnCount": 1}
        cell = {"value_type": "", "string_value": "", "number_value": 0, "bool_value": False,
                "formula": "", "rich_string": [], "hyperlinks": []}
        with patch.object(self.client, "read_cells", return_value={"cells": [cell]}):
            sync(self.client, "file", report(1), self.state)
        self.assertNotIn("工作表1", self.client.metadata)

    def test_default_sheet_with_floating_objects_is_preserved_even_without_used_cells(self):
        self.client.metadata["工作表1"] = {"title": "工作表1", "sheetId": "default", "rowCount": 0, "columnCount": 0}
        with patch.object(self.client, "has_sheet_objects", return_value=True):
            sync(self.client, "file", report(1), self.state)
        self.assertIn("工作表1", self.client.metadata)

    def test_object_list_must_be_verified_and_oauth_keeps_default_sheet(self):
        meta = {"sheetId": "default", "rowCount": 0, "columnCount": 0}
        client = TencentMcpClient({"token": "token"})
        for objects, expected in (([{"type": "float_image"}], False), ([], True)):
            with patch.object(client._sheet, "call", return_value={"objects": objects}):
                self.assertEqual(_empty_sheet(client, "file", meta), expected)
        with patch.object(client._sheet, "call", return_value={}), self.assertRaisesRegex(LedgerError, "对象列表"):
            _empty_sheet(client, "file", meta)
        oauth = TencentClient({"client_id": "c", "open_id": "o", "access_token": "t"})
        with patch.object(oauth, "request") as request:
            self.assertFalse(_empty_sheet(oauth, "file", meta))
        request.assert_not_called()

    def test_image_payload_limit_does_not_relax_ordinary_text_limit(self):
        service = _Service("/api/v6/sheet/mcp", "token", 30)
        service.initialized = True
        original = PNG + b"\0" * MAX_BODY_BYTES
        content = base64.b64encode(original).decode("ascii")
        with patch("urllib.request.urlopen", return_value=response({"id": 1, "result": {"structuredContent": {}}})) as send:
            service.call("insert_image", {"file_id": "file", "sheet_id": "sheet", "row_index": 1, "col_index": 3, "content": content})
        sent = json.loads(send.call_args.args[0].data)["params"]["arguments"]
        self.assertEqual(base64.b64decode(sent["content"]), original)
        with patch("urllib.request.urlopen") as send, self.assertRaisesRegex(LedgerError, "请求过大"):
            service.call("set_range_value", {"string_value": content})
        send.assert_not_called()

    def test_mcp_image_dimensions_clear_and_delete_use_confirmed_tools(self):
        client = TencentMcpClient({"token": "token"})
        with patch.object(client._sheet, "call", return_value={}) as call:
            client.clear_image_cells("file", "sheet", 4)
            client.insert_image("file", "sheet", 1, 3, "png-base64")
            client.set_dimensions("file", "sheet", [{"dimension_type": "col", "index": 3, "size": 720}])
            client.delete_sheet("file", "old")
        self.assertEqual([args.args[0] for args in call.call_args_list],
                         ["clear_range_cells", "insert_image", "set_dimension_size", "delete_sheet"])
        self.assertEqual(call.call_args_list[1].args[1], {"file_id": "file", "sheet_id": "sheet", "row_index": 1,
                                                       "col_index": 3, "content": "png-base64"})


if __name__ == "__main__":
    unittest.main()
