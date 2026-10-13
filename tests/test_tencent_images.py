import base64
import copy
import json
import struct
import tempfile
import unittest
import zlib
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


def png(width, height):
    def chunk(kind, content):
        data = kind + content
        return struct.pack(">I", len(content)) + data + struct.pack(">I", zlib.crc32(data))

    pixels = (b"\0" + b"\0\0\0" * width) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


class ImageClient(FakeClient):
    supports_images = True

    def __init__(self):
        super().__init__()
        self.images = {}
        self.clears = []
        self.dimensions = []
        self.fail_image = False

    def clear_image_cells(self, file_id, sheet_id, end_row, end_col):
        self.clears.append((end_row, end_col))
        self.images = {key: value for key, value in self.images.items()
                       if key[0] != sheet_id or not (1 <= key[1] <= end_row and 1 <= key[2] <= end_col)}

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
        image = {"image": str(self.source)}
        self.assertEqual(rows, [["日期", "第1局", "第2局", "第3局", "第4局", "第5局"],
                                ["2026-10-12", image, image, "", "", ""],
                                ["2026-10-10", image, "", "", "", ""]])
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(list(self.client.images.values()), [PNG] * 3)
        self.assertEqual({key[1:] for key in self.client.images}, {(1, 1), (1, 2), (2, 1)})
        self.report["games"] = [row for row in self.report["games"] if row["series_id"] == "z-old"]
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.clears, [(2, 5), (2, 5)])
        self.assertEqual(self.client.images, {("小局明细", 1, 1): PNG})
        self.assertIn({"dimension_type": "row", "index": 2, "is_clear": True}, self.client.dimensions)
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_vertical_layout_migrates_images_and_clears_historical_extent(self):
        self.state.write_text(json.dumps({"file_id": "file", "sheets": {
            "小局明细": {"rows": 8, "columns": 9}}}), encoding="utf-8")
        self.client.metadata["小局明细"] = {"title": "小局明细", "sheetId": "小局明细",
                                           "rowCount": 8, "columnCount": 9, "rowTotal": 200, "columnTotal": 26}
        self.client.images = {("小局明细", row, 3): PNG for row in range(1, 8)}
        self.client.images["小局明细", 4, 8] = PNG
        self.client.images["朋友备注", 1, 3] = PNG
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.clears, [(7, 8)])
        self.assertEqual(self.client.images, {("小局明细", 1, 1): PNG, ("小局明细", 1, 2): PNG,
                                             ("小局明细", 2, 1): PNG, ("朋友备注", 1, 3): PNG})
        for column in range(6, 9):
            self.assertIn({"dimension_type": "col", "index": column, "is_clear": True}, self.client.dimensions)
        for row in range(3, 8):
            self.assertIn({"dimension_type": "row", "index": row, "is_clear": True}, self.client.dimensions)
        write = next(write for write in self.client.writes if write["sheetId"] == "小局明细")
        rows = write["gridData"]["rows"]
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(len(row["values"]) == 9 for row in rows))
        self.assertTrue(all(cell["cellValue"] == {"text": ""} for row in rows[3:] for cell in row["values"]))
        self.assertTrue(all(cell["cellValue"] == {"text": ""} for row in rows for cell in row["values"][6:]))
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["sheets"]["小局明细"],
                         {"rows": 3, "columns": 6})

    def test_removed_game_clears_its_image_without_shifting_other_games(self):
        sync(self.client, "file", self.report, self.state)
        self.report["games"] = [row for row in self.report["games"]
                                if (row["series_id"], row["game_number"]) != ("a-new", 2)]
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.images, {("小局明细", 1, 1): PNG, ("小局明细", 2, 1): PNG})
        self.assertEqual(tables(self.report)["小局明细"][1][2:], ["", "", "", ""])

    def test_row_height_uses_tallest_original_and_all_game_columns_have_image_width(self):
        wide, tall = self.root / "wide.png", self.root / "tall.png"
        wide.write_bytes(png(4, 2))
        tall.write_bytes(png(4, 6))
        for row in self.report["games"]:
            if row["series_id"] == "a-new":
                row["source"] = str(wide if row["game_number"] == 1 else tall)
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.images["小局明细", 1, 1], wide.read_bytes())
        self.assertEqual(self.client.images["小局明细", 1, 2], tall.read_bytes())
        heights = [dimension for dimension in self.client.dimensions if dimension["dimension_type"] == "row"]
        self.assertEqual(heights, [{"dimension_type": "row", "index": 0, "is_clear": True},
                                  {"dimension_type": "row", "index": 1, "size": 810},
                                  {"dimension_type": "row", "index": 2, "size": 540}])
        widths = [dimension for dimension in self.client.dimensions if dimension["dimension_type"] == "col"]
        self.assertEqual(widths, [{"dimension_type": "col", "index": 0, "size": 120}]
                         + [{"dimension_type": "col", "index": column, "size": 720} for column in range(1, 6)])

    def test_removing_all_games_clears_images_text_and_row_heights(self):
        sync(self.client, "file", self.report, self.state)
        self.report["games"] = []
        self.client.writes.clear()
        self.client.dimensions.clear()
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.images, {})
        self.assertEqual(self.client.clears, [(2, 5), (2, 5)])
        for row in range(3):
            self.assertIn({"dimension_type": "row", "index": row, "is_clear": True}, self.client.dimensions)
        write = next(write for write in self.client.writes if write["sheetId"] == "小局明细")
        self.assertTrue(all(cell["cellValue"] == {"text": ""}
                            for row in write["gridData"]["rows"][1:] for cell in row["values"]))
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["sheets"]["小局明细"],
                         {"rows": 1, "columns": 6})

    def test_failed_image_upload_is_incomplete_and_retries_in_same_cells(self):
        self.client.fail_image = True
        with self.assertRaisesRegex(LedgerError, "响应丢失"):
            sync(self.client, "file", self.report, self.state)
        self.assertFalse(json.loads(self.state.read_text(encoding="utf-8"))["complete"])
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["sheets"]["小局明细"]["rows"], 3)
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(len(self.client.images), 3)
        self.assertEqual(self.client.clears, [(2, 5), (2, 5)])
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["complete"])

    def test_failed_image_upload_can_retry_with_no_games_and_clear_partial_images(self):
        self.client.fail_image = True
        with self.assertRaisesRegex(LedgerError, "响应丢失"):
            sync(self.client, "file", self.report, self.state)
        self.assertEqual(len(self.client.images), 1)
        self.report["games"] = []
        sync(self.client, "file", self.report, self.state)
        self.assertEqual(self.client.images, {})
        self.assertEqual(self.client.clears, [(2, 5), (2, 5)])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertTrue(state["complete"])
        self.assertEqual(state["sheets"]["小局明细"], {"rows": 1, "columns": 6})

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
        self.assertEqual(tables(self.report)["小局明细"][1:],
                         [["2026-10-12", "未提供原图", "未提供原图", "", "", ""],
                          ["2026-10-10", "未提供原图", "", "", "", ""]])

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
            client.clear_image_cells("file", "sheet", 4, 8)
            client.insert_image("file", "sheet", 1, 1, "png-base64")
            client.set_dimensions("file", "sheet", [{"dimension_type": "col", "index": 1, "size": 720}])
            client.delete_sheet("file", "old")
        self.assertEqual([args.args[0] for args in call.call_args_list],
                         ["clear_range_cells", "insert_image", "set_dimension_size", "delete_sheet"])
        self.assertEqual(call.call_args_list[0].args[1], {"file_id": "file", "sheet_id": "sheet", "start_row": 1,
                                                       "end_row": 4, "start_col": 1, "end_col": 8})
        self.assertEqual(call.call_args_list[1].args[1], {"file_id": "file", "sheet_id": "sheet", "row_index": 1,
                                                       "col_index": 1, "content": "png-base64"})


if __name__ == "__main__":
    unittest.main()
