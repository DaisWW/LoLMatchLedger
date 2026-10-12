import getpass
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from .ledger import LedgerError, text


API_ROOT = "https://docs.qq.com"


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        temporary.chmod(0o600)
    temporary.replace(path)


def read_credentials(path):
    if not Path(path).is_file():
        raise LedgerError("缺少腾讯授权，请先执行 auth，详见 README")
    credentials = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for key in ("client_id", "open_id", "access_token"):
        text(credentials.get(key), key)
    if credentials.get("expires_at", float("inf")) <= time.time() + 60:
        raise LedgerError("腾讯授权令牌已过期，请执行 refresh")
    return credentials


def _request(path, method="GET", body=None, headers=None, form=False):
    headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    request = urllib.request.Request(API_ROOT + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        # OAuth URLs contain secrets. Do not print the URL or server response.
        raise LedgerError(f"腾讯接口 HTTP {error.code}；请检查授权、权限或调用频率") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LedgerError("腾讯接口网络连接失败；本地记录已保留，可重新同步") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise LedgerError("腾讯接口返回了无效 JSON") from None
    if not isinstance(result, dict):
        raise LedgerError("腾讯接口响应格式异常")
    code = result.get("ret", result.get("code", 0))
    if code != 0 or result.get("error"):
        raise LedgerError(f"腾讯接口业务错误 {code}；请检查授权、请求参数及接口权限")
    return result.get("data", result)


def _store_tokens(path, client_id, result, previous=None):
    previous = previous or {}
    value = {"client_id": client_id,
             "open_id": text(result.get("user_id", previous.get("open_id")), "open_id"),
             "access_token": text(result.get("access_token"), "access_token"),
             "refresh_token": result.get("refresh_token", previous.get("refresh_token")),
             "expires_at": time.time() + int(result["expires_in"])}
    save_json(path, value)


def authorize(path, client_id, redirect_uri):
    redirect = urllib.parse.urlsplit(redirect_uri)
    if redirect.scheme != "https" or not redirect.netloc or redirect.query or redirect.fragment:
        raise LedgerError("回调地址必须为已在腾讯平台登记的 HTTPS 地址，且不带查询参数")
    client_secret = os.environ.get("TENCENT_CLIENT_SECRET") or getpass.getpass("腾讯 Client Secret（不回显）: ")
    text(client_secret, "Client Secret")
    state = secrets.token_urlsafe(24)
    url = API_ROOT + "/oauth/v2/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "new_login": "1",
        "response_type": "code", "scope": "all", "state": state})
    print("请在浏览器扫码授权；完成后复制跳转后的完整地址。\n" + url)
    webbrowser.open(url)
    callback = urllib.parse.urlsplit(getpass.getpass("授权完成后的地址（不回显）: ").strip())
    if (callback.scheme, callback.netloc, callback.path) != (redirect.scheme, redirect.netloc, redirect.path):
        raise LedgerError("回调地址与登记地址不一致")
    parameters = urllib.parse.parse_qs(callback.query)
    if parameters.get("state") != [state] or len(parameters.get("code", [])) != 1:
        raise LedgerError("授权回调缺少 code 或 state 不匹配，请重新授权")
    result = _request("/oauth/v2/token?" + urllib.parse.urlencode({
        "client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri,
        "grant_type": "authorization_code", "code": parameters["code"][0]}))
    _store_tokens(path, client_id, result)
    return {"authorized": True}


def refresh(path):
    if not Path(path).is_file():
        raise LedgerError("缺少腾讯授权，请先执行 auth")
    previous = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    client_secret = os.environ.get("TENCENT_CLIENT_SECRET") or getpass.getpass("腾讯 Client Secret（不回显）: ")
    token = text(previous.get("refresh_token"), "refresh_token")
    result = _request("/oauth/v2/token?" + urllib.parse.urlencode({
        "client_id": previous["client_id"], "client_secret": client_secret,
        "grant_type": "refresh_token", "refresh_token": token}))
    _store_tokens(path, previous["client_id"], result, previous)
    return {"refreshed": True}


class TencentClient:
    def __init__(self, credentials):
        self.headers = {"Client-Id": credentials["client_id"],
                        "Open-Id": credentials["open_id"], "Access-Token": credentials["access_token"]}

    def request(self, path, method="GET", body=None, form=False):
        return _request(path, method, body, self.headers, form)

    def create_document(self, title):
        result = self.request("/openapi/drive/v2/files", "POST", {"title": title, "type": "sheet"}, form=True)
        return {"file_id": text(result.get("ID"), "腾讯 file_id"), "url": text(result.get("url"), "腾讯 url")}

    def sheets(self, file_id):
        return self.request(f"/openapi/spreadsheet/v3/files/{urllib.parse.quote(file_id, safe='')}")["properties"]

    def update(self, file_id, requests):
        for index in range(0, len(requests), 5):
            self.request(f"/openapi/spreadsheet/v3/files/{urllib.parse.quote(file_id, safe='')}/batchUpdate",
                         "POST", {"requests": requests[index:index + 5]})


def tables(report):
    rate = lambda value: round(value * 100, 2) if value is not None else ""
    players = [["人员ID", "姓名", "出场局数", "小局胜场", "小局胜率(%)", "参赛场次", "已结束场次",
                "系列赛胜场", "系列赛胜率(%)", "击杀", "死亡", "助攻", "累计KDA", "应得奖金(元)", "已发(元)", "待发(元)"]]
    for p in report["players"]:
        kda = round(p["kda"], 2) if p["kda"] is not None else ("无死亡" if p["games"] else "")
        players.append([p["id"], p["name"], p["games"], p["game_wins"], rate(p["game_win_rate"]), p["series"],
                        p["completed_series"], p["series_wins"], rate(p["series_win_rate"]), p["kills"], p["deaths"],
                        p["assists"], kda, float(p["reward"]), float(p["paid"]), float(p["unpaid"])])
    series = [["比赛ID", "日期", "赛制", "队伍A", "队伍B", "A胜局", "B胜局", "状态", "胜方"]]
    for s in report["series"]:
        series.append([s["id"], s["played_on"], s["format"], s["team_a"], s["team_b"], s["score_a"], s["score_b"],
                       "已结束" if s["winner"] else "进行中", s["winner"] or ""])
    games = [["比赛ID", "小局", "人员ID", "姓名", "账号", "队伍", "英雄", "胜负", "击杀", "死亡", "助攻", "截图来源"]]
    for g in report["games"]:
        games.append([g["series_id"], g["game_number"], g["player_id"], g["name"], g["account"], g["team"], g["champion"],
                      "胜" if g["team"] == g["winner"] else "负", g["kills"], g["deaths"], g["assists"], g["source"]])
    rewards = [["比赛ID", "人员ID", "姓名", "应得(元)", "已发(元)", "待发(元)"]]
    for r in report["rewards"]:
        rewards.append([r["series_id"], r["player_id"], r["name"], float(r["amount"]), float(r["paid"]), float(r["unpaid"])])
    roster = [["人员ID", "姓名", "账号/别名"]] + [[p["id"], p["name"], "、".join(p["accounts"])] for p in report["players"]]
    return {"个人统计": players, "比赛记录": series, "小局明细": games, "奖金明细": rewards, "人员名单": roster}


def sync(client, file_id, report, state_path):
    # Publish complete derived tables, so retries and corrections cannot add totals twice.
    content = tables(report)
    state_path = Path(state_path)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if state.get("file_id") != file_id:
        state = {"file_id": file_id, "sheets": {}}
    state["complete"] = False
    save_json(state_path, state)
    metadata = {s["title"]: s for s in client.sheets(file_id)}
    for title, rows in content.items():
        previous = state["sheets"].get(title, {})
        meta = metadata.get(title, {})
        row_count = max(len(rows), previous.get("rows", 0), meta.get("rowCount", 0))
        col_count = max(len(rows[0]), previous.get("columns", 0), meta.get("columnCount", 0))
        if row_count > 10000 or col_count > 200:
            raise LedgerError(f"{title} 超出腾讯表格当前接口容量，请按赛季拆分账本")
        if not meta:
            initial_rows = min(max(row_count, 200), 10000 // col_count)
            client.update(file_id, [{"addSheetRequest": {"title": title, "rowCount": initial_rows, "columnCount": col_count}}])
            metadata = {s["title"]: s for s in client.sheets(file_id)}
            meta = metadata.get(title)
            if not meta:
                raise LedgerError(f"腾讯接口未返回新建子表：{title}")
        if row_count > meta.get("rowTotal", row_count) or col_count > meta.get("columnTotal", col_count):
            raise LedgerError(f"请在腾讯表格中扩展 {title} 至至少 {row_count} 行、{col_count} 列后重新同步")
        # Save the largest touched extent before uploading, including failed attempts.
        state["sheets"][title] = {"rows": row_count, "columns": col_count}
        state["complete"] = False
        save_json(state_path, state)
        requests = []
        chunk_size = min(1000, 10000 // col_count)
        for start in range(0, row_count, chunk_size):
            grid_rows = []
            for index in range(start, min(start + chunk_size, row_count)):
                row = rows[index] if index < len(rows) else []
                cells = []
                for column in range(col_count):
                    value = row[column] if column < len(row) else ""
                    cell = {"cellValue": {"number": value} if isinstance(value, (int, float)) else {"text": str(value)}}
                    if index == 0:
                        cell["cellFormat"] = {"textFormat": {"bold": True}}
                    cells.append(cell)
                grid_rows.append({"values": cells})
            requests.append({"updateRangeRequest": {"sheetId": meta["sheetId"],
                            "gridData": {"startRow": start, "startColumn": 0, "rows": grid_rows}}})
            if len(requests) == 5:
                client.update(file_id, requests)
                requests = []
        if requests:
            client.update(file_id, requests)
        state["sheets"][title] = {"rows": len(rows), "columns": len(rows[0])}
        save_json(state_path, state)
    state["complete"] = True
    save_json(state_path, state)
    return {"synced": True, "file_id": file_id, "rows": {k: len(v) - 1 for k, v in content.items()}}
