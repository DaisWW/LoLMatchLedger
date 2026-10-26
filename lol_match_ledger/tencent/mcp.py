"""Personal-token access to Tencent's document and spreadsheet MCP services."""

import json
import re
import urllib.error
import urllib.request

from ..domain import record, text
from ..errors import LedgerError
from .client import API_ROOT, MAX_BATCH
from .images import MAX_IMAGE_BYTES

MAX_BODY_BYTES = 900_000  # Leave space below Tencent's recommended 1 MB request size.
MAX_IMAGE_BODY_BYTES = 4 * ((MAX_IMAGE_BYTES + 2) // 3) + 4096


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _failure(value):
    # Inspect known codes, never echo server messages that may contain credentials.
    codes = re.findall(r"\b(?:400006|400007)\b", json.dumps(value))
    if "400006" in codes:
        raise LedgerError("腾讯 token 已失效（400006），请获取新 token 后执行 auth-token")
    if "400007" in codes:
        raise LedgerError("腾讯接口需要 VIP 权限（400007），请检查腾讯账号权限")
    raise LedgerError("腾讯 MCP 调用失败；请检查 token、文档权限和请求参数")


def _response(response, request_id):
    if response.headers.get_content_type() != "text/event-stream":
        return json.load(response)
    lines = []
    for raw in response:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            lines.append(line[5:].lstrip(" "))
        elif not line and lines:
            message = json.loads("\n".join(lines))
            if isinstance(message, dict) and message.get("id") == request_id:
                return message
            lines = []
    if lines:
        message = json.loads("\n".join(lines))
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    raise LedgerError("腾讯 MCP 响应缺少对应的请求结果")


class _Service:
    def __init__(self, path, token, timeout):
        self.url = API_ROOT + path
        self.timeout = timeout
        self.headers = {"Authorization": token, "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json"}
        self.next_id = 0
        self.initialized = False

    def _rpc(self, method, params=None, notification=False):
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            self.next_id += 1
            payload["id"] = self.next_id
        data = _encode(payload)
        image_call = method == "tools/call" and params.get("name") in ("insert_image", "sheet.insert_image", "upload_image")
        if len(data) > (MAX_IMAGE_BODY_BYTES if image_call else MAX_BODY_BYTES):
            raise LedgerError("腾讯 MCP 请求过大，请缩短单条文本后重新同步")
        request = urllib.request.Request(self.url, data=data, headers=self.headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self.headers["Mcp-Session-Id"] = session
                if notification:
                    return {}
                result = _response(response, payload["id"])
        except urllib.error.HTTPError as error:
            raise LedgerError(f"腾讯 MCP HTTP {error.code}；请检查 token、文档权限或调用频率") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise LedgerError("腾讯 MCP 网络连接失败；本地记录已保留，可重新同步") from None
        except (ValueError, UnicodeError):
            raise LedgerError("腾讯 MCP 返回了无效 JSON") from None
        record(result, "腾讯 MCP 响应")
        if result.get("error"):
            _failure(result["error"])
        if result.get("id") != payload["id"] or "result" not in result:
            raise LedgerError("腾讯 MCP 响应缺少对应的请求结果")
        return record(result["result"], "腾讯 MCP result")

    def call(self, name, arguments):
        if not self.initialized:
            result = self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "lol-match-ledger", "version": "0.2.0"}})
            self.headers["MCP-Protocol-Version"] = text(result.get("protocolVersion"), "腾讯 MCP protocolVersion")
            self._rpc("notifications/initialized", notification=True)
            self.initialized = True
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            _failure(result)
        value = result.get("structuredContent")
        if value is None:
            content = result.get("content", [])
            if not isinstance(content, list):
                raise LedgerError("腾讯 MCP content 格式异常")
            try:
                value = json.loads("\n".join(item["text"] for item in content
                                             if isinstance(item, dict) and item.get("type") == "text"))
            except (ValueError, KeyError, TypeError):
                raise LedgerError("腾讯 MCP 工具未返回有效 JSON 结果") from None
        value = record(value, "腾讯 MCP 工具结果")
        if value.get("error") or value.get("ret", value.get("code", 0)) != 0:
            _failure(value)
        data = value.get("data", value)
        return {} if data is None else record(data, "腾讯 MCP data")


class TencentMcpClient:
    """Use the same publication operations as the OAuth adapter."""

    supports_images = True
    supports_freeze = True

    def __init__(self, credentials, timeout=30.0):
        token = text(credentials.get("token"), "腾讯 token")
        self._documents = _Service("/openapi/mcp", token, timeout)
        self._sheet = _Service("/api/v6/sheet/mcp", token, timeout)

    def create_document(self, title):
        if len(title) > 36:
            raise LedgerError("腾讯表格标题不能超过 36 个字符")
        result = self._documents.call("manage.create_file", {"title": title, "file_type": "sheet"})
        return {"file_id": text(result.get("file_id"), "腾讯 file_id"),
                "url": text(result.get("url"), "腾讯 url")}

    def sheets(self, file_id):
        sheets = self._sheet.call("get_sheet_info", {"file_id": file_id}).get("sheets")
        if not isinstance(sheets, list):
            raise LedgerError("腾讯 MCP 缺少子表 sheets")
        metadata = []
        for sheet in sheets:
            record(sheet, "腾讯 MCP 子表")
            used = sheet.get("used_range")
            used = sheet if used is None else record(used, "腾讯子表 used_range")
            metadata.append({"sheetId": sheet.get("sheet_id"), "title": sheet.get("sheet_name"),
                             "rowTotal": sheet.get("row_count"), "columnTotal": sheet.get("col_count"),
                             "rowCount": used.get("row_count", 0), "columnCount": used.get("col_count", 0)})
        return metadata

    def update(self, file_id, requests):
        if not 1 <= len(requests) <= MAX_BATCH:
            raise LedgerError(f"腾讯单批更新必须包含 1 到 {MAX_BATCH} 个操作")
        for request in requests:
            if "addSheetRequest" in request:
                result = self._sheet.call("add_sheet", {"file_id": file_id,
                                          "name": request["addSheetRequest"]["title"], "append_index": True})
                text(result.get("sheet_id"), "腾讯新建 sheet_id")
            elif "updateRangeRequest" in request:
                self._write(file_id, request["updateRangeRequest"])
            else:
                raise LedgerError("不支持的腾讯同步操作")

    def _write(self, file_id, request):
        grid = request["gridData"]
        arguments = {"file_id": file_id, "sheet_id": request["sheetId"], "values": []}
        base_size = len(_encode(arguments)) + 256
        size = base_size
        for row_index, row in enumerate(grid["rows"], grid["startRow"]):
            for column, cell in enumerate(row["values"], grid["startColumn"]):
                value = cell["cellValue"]
                typed = {"value_type": "NUMBER", "number_value": value["number"]} if "number" in value else {
                         "value_type": "STRING", "string_value": value["text"]}
                item = {"row": row_index, "col": column, **typed}
                item_size = len(_encode(item)) + 1
                if base_size + item_size > MAX_BODY_BYTES:
                    raise LedgerError("腾讯单条文本过长，请缩短后重新同步")
                if size + item_size > MAX_BODY_BYTES:
                    self._sheet.call("set_range_value", arguments)
                    arguments["values"] = []
                    size = base_size
                arguments["values"].append(item)
                size += item_size
        if arguments["values"]:
            self._sheet.call("set_range_value", arguments)
        if grid["startRow"] == 0:
            self._sheet.call("set_cell_style", {"file_id": file_id, "sheet_id": request["sheetId"],
                             "start_row": 0, "end_row": 0, "start_col": grid["startColumn"],
                             "end_col": grid["startColumn"] + len(grid["rows"][0]["values"]) - 1, "bold": True})

    def read_cells(self, file_id, sheet_id, end_row, end_col):
        return self._sheet.call("get_cell_data", {"file_id": file_id, "sheet_id": sheet_id,
                                "start_row": 0, "start_col": 0, "end_row": end_row, "end_col": end_col})

    def has_sheet_objects(self, file_id, sheet_id):
        objects = self._sheet.call("get_sheet_object_list", {"file_id": file_id, "sheet_id": sheet_id}).get("objects")
        if not isinstance(objects, list):
            raise LedgerError("腾讯空白分页检查缺少对象列表")
        return bool(objects)

    def delete_sheet(self, file_id, sheet_id):
        self._sheet.call("delete_sheet", {"file_id": file_id, "sheet_id": sheet_id})

    def clear_image_cells(self, file_id, sheet_id, end_row, end_col):
        self._sheet.call("clear_range_cells", {"file_id": file_id, "sheet_id": sheet_id,
                         "start_row": 1, "end_row": end_row, "start_col": 1, "end_col": end_col})

    def insert_image(self, file_id, sheet_id, row, column, content):
        self._sheet.call("insert_image", {"file_id": file_id, "sheet_id": sheet_id,
                         "row_index": row, "col_index": column, "content": content})

    def set_dimensions(self, file_id, sheet_id, dimensions):
        self._sheet.call("set_dimension_size", {"file_id": file_id, "sheet_id": sheet_id, "dimensions": dimensions})

    def freeze_headers(self, file_id, sheet_id):
        self._sheet.call("set_freeze", {"file_id": file_id, "sheet_id": sheet_id, "row_count": 1, "col_count": 1})
