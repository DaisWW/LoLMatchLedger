"""Tencent Open API transport. Limits are API rules, not user settings."""

import json
import urllib.error
import urllib.parse
import urllib.request

from ..domain import record, text
from ..errors import LedgerError

API_ROOT = "https://docs.qq.com"
MAX_ROWS = 1000
MAX_COLUMNS = 200
MAX_CELLS = 10000
MAX_BATCH = 5
MAX_SHEET_ROWS = 10000


def _request(path, method="GET", body=None, headers=None, form=False, timeout=30.0):
    headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    try:
        request = urllib.request.Request(API_ROOT + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        # OAuth URLs contain secrets. Do not print the URL or server response.
        raise LedgerError(f"腾讯接口 HTTP {error.code}；请检查授权、权限或调用频率") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LedgerError("腾讯接口网络连接失败；本地记录已保留，可重新同步") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise LedgerError("腾讯接口返回了无效 JSON") from None
    except (ValueError, UnicodeError):
        raise LedgerError("腾讯授权或请求格式无效；请检查授权配置和请求参数") from None
    if not isinstance(result, dict):
        raise LedgerError("腾讯接口响应格式异常")
    code = result.get("ret", result.get("code", 0))
    if code != 0 or result.get("error"):
        raise LedgerError(f"腾讯接口业务错误 {code}；请检查授权、请求参数及接口权限")
    data = result.get("data", result)
    return {} if data is None else record(data, "腾讯接口 data")


class TencentClient:
    supports_images = False
    supports_freeze = False

    def __init__(self, credentials: dict, timeout: float = 30.0):
        self.timeout = timeout
        self.headers = {"Client-Id": credentials["client_id"],
                        "Open-Id": credentials["open_id"], "Access-Token": credentials["access_token"]}

    def request(self, path, method="GET", body=None, form=False):
        return _request(path, method, body, self.headers, form, timeout=self.timeout)

    def create_document(self, title):
        result = self.request("/openapi/drive/v2/files", "POST", {"title": title, "type": "sheet"}, form=True)
        return {"file_id": text(result.get("ID"), "腾讯 file_id"), "url": text(result.get("url"), "腾讯 url")}

    def sheets(self, file_id):
        properties = self.request(f"/openapi/spreadsheet/v3/files/{urllib.parse.quote(file_id, safe='')}").get("properties")
        if not isinstance(properties, list):
            raise LedgerError("腾讯接口缺少子表 properties")
        return properties

    def update(self, file_id, requests):
        if not 1 <= len(requests) <= MAX_BATCH:
            raise LedgerError(f"腾讯单批更新必须包含 1 到 {MAX_BATCH} 个操作")
        self.request(f"/openapi/spreadsheet/v3/files/{urllib.parse.quote(file_id, safe='')}/batchUpdate",
                     "POST", {"requests": requests})

    def delete_sheet(self, file_id, sheet_id):
        self.update(file_id, [{"deleteSheetRequest": {"sheetId": sheet_id}}])

    def has_sheet_objects(self, file_id, sheet_id):
        # OAuth cannot inspect independent drawing objects; preserve the default sheet.
        return True

    def read_cells(self, file_id, sheet_id, end_row, end_col):
        column = ""
        n = end_col + 1
        while n:
            n, remainder = divmod(n - 1, 26)
            column = chr(65 + remainder) + column
        span = f"A1:{column}{end_row + 1}"
        path = "/openapi/spreadsheet/v3/files/" + "/".join(urllib.parse.quote(value, safe="")
                                                            for value in (file_id, sheet_id, span))
        grid = record(self.request(path).get("gridData"), "腾讯范围 gridData")
        if not isinstance(grid.get("rows"), list):
            raise LedgerError("腾讯范围缺少 rows")
        cells = []
        for row, values in enumerate(grid.get("rows", []), grid.get("startRow", 0)):
            for col, value in enumerate(values.get("values", []), grid.get("startColumn", 0)):
                cell = value.get("cellValue", {})
                kind = "NUMBER" if "number" in cell else "STRING" if not cell or "text" in cell else "OTHER"
                cells.append({"row": row, "col": col, "value_type": kind,
                              "number_value": cell.get("number"), "string_value": cell.get("text", "")})
        return {"cells": cells}
