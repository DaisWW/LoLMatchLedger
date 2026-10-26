"""Input normalization and match rules; no database or network access."""

import hashlib
import json
import math
import re
from datetime import date, time
from decimal import Decimal, Inexact, InvalidOperation, localcontext

from .errors import LedgerError


POSITIONS = ("上单", "打野", "中单", "下路", "辅助")


def position(value) -> str | None:
    if value is None:
        return None
    value = text(value, "position 位置")
    if value not in POSITIONS:
        raise LedgerError("position 位置必须为上单、打野、中单、下路或辅助；无法判断时用 null")
    return value


def record(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise LedgerError(f"{field} 必须是 JSON 对象")
    return value


def text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{field} 必须是非空字符串")
    return value.strip()


def integer(value, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise LedgerError(f"{field} 必须是 >= {minimum} 的整数")
    return value


def boolean(value, field: str) -> bool:
    if type(value) is not bool:
        raise LedgerError(f"{field} 必须是布尔值")
    return value


def rating(value) -> float | None:
    if value is None:
        return None
    if type(value) not in (str, int, float) or (isinstance(value, str) and not re.fullmatch(r"\d+(?:\.\d+)?", value)):
        raise LedgerError("评分必须是非负数字，不含 k 单位")
    try:
        result = float(value)
    except (ValueError, OverflowError):
        raise LedgerError("评分必须是有限非负数字") from None
    if not math.isfinite(result) or result < 0:
        raise LedgerError("评分必须是有限非负数字")
    return result


def validate_mvp(performances):
    for team in {p["team"] for p in performances}:
        if sum(p.get("mvp") is True for p in performances if p["team"] == team) > 1:
            raise LedgerError("每局每支队伍最多只能有一名 MVP / SVP")


def money_cents(value) -> int:
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise LedgerError("金额必须是有效数字") from None
    if not amount.is_finite() or amount < 0 or amount > 10**10:
        raise LedgerError("金额必须在 0 到 10000000000 元之间")
    try:
        with localcontext() as context:
            context.prec = 28
            context.traps[Inexact] = True
            return int(amount.quantize(Decimal("0.01")) * 100)
    except (Inexact, InvalidOperation):
        raise LedgerError("金额必须非负，且最多两位小数") from None


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def normalize_series(document: dict) -> dict:
    record(document, "比赛文件")
    series_id = text(document.get("id"), "比赛 id")
    played_on = text(document.get("date"), "比赛 date")
    try:
        if date.fromisoformat(played_on).isoformat() != played_on:
            raise ValueError()
    except ValueError:
        raise LedgerError("比赛日期必须为 YYYY-MM-DD") from None
    best_of = {"BO3": 3, "BO5": 5}.get(text(document.get("format"), "format"))
    if best_of is None:
        raise LedgerError("format 必须为 BO3 或 BO5")
    teams = document.get("teams")
    if not isinstance(teams, list) or len(teams) != 2:
        raise LedgerError("teams 必须包含两个固定队名")
    team_a, team_b = (text(team, "队名") for team in teams)
    if team_a == team_b:
        raise LedgerError("两个队名不能相同")
    return {"id": series_id, "played_on": played_on, "best_of": best_of,
            "team_a": team_a, "team_b": team_b}


def normalize_game(document: dict, series: dict, accounts: dict, names: dict | None = None) -> dict:
    number = integer(document.get("game_number"), "game_number", 1)
    winner = text(document.get("winner"), "winner")
    teams = (series["team_a"], series["team_b"])
    if winner not in teams:
        raise LedgerError("胜方必须是比赛的固定队名")
    source = text(document.get("source"), "source 截图来源")
    rows = document.get("players")
    if not isinstance(rows, list) or len(rows) != 10:
        raise LedgerError("标准 5v5 每局必须完整录入 10 人")
    performances = []
    seen = set()
    for row in rows:
        record(row, "选手战绩")
        name = text(row["name"], "姓名") if "name" in row else None
        if name is not None and (names is None or name not in names):
            raise LedgerError(f"人员未登记：{name}")
        if name is not None and names[name] is None:
            raise LedgerError(f"姓名不唯一，请先用不同称呼区分：{name}")
        account = text(row["account"], "account") if "account" in row else ""
        player_id = names[name] if name is not None else None
        if account:
            account_owner = accounts.get(account.casefold())
            if account_owner is None:
                raise LedgerError(f"未知账号，请先登记人员：{account}")
            if player_id is not None and player_id != account_owner:
                raise LedgerError(f"姓名与账号归属不一致：{name} / {account}")
            player_id = account_owner
        if player_id is None:
            raise LedgerError("选手必须填写姓名或已登记账号")
        if player_id in seen:
            raise LedgerError(f"同一人不能在同一局出现两次：{name or account}")
        seen.add(player_id)
        team = text(row.get("team"), "team")
        if team not in teams:
            raise LedgerError("选手 team 必须使用比赛的固定队名，不能随红蓝方变化")
        performances.append({"player_id": player_id, "account": account, "team": team,
                             "champion": text(row.get("champion"), "champion"),
                             **{key: integer(row.get(key), key) for key in ("kills", "deaths", "assists")}})
        if "rating" in row:
            performances[-1]["rating"] = rating(row["rating"])
        if "mvp" in row:
            performances[-1]["mvp"] = boolean(row["mvp"], "mvp") if row["mvp"] is not None else None
        if "position" in row:
            performances[-1]["position"] = position(row["position"])
    if any(sum(row["team"] == team for row in performances) != 5 for team in teams):
        raise LedgerError("每支队伍必须各有 5 人")
    validate_mvp(performances)
    # Preserve the original digest format. Account aliases and source are not game identity.
    canonical = sorted((r["player_id"], r["team"], r["champion"], r["kills"], r["deaths"], r["assists"])
                       for r in performances)
    digest = hashlib.sha256(json.dumps([winner, canonical], ensure_ascii=False).encode()).hexdigest()
    return {"series_id": series["id"], "number": number, "winner": winner,
            "source": source, "digest": digest, "performances": performances}


def normalize_screenshot(value: dict, game: dict, accounts: dict | None = None) -> dict:
    """Keep displayed screenshot values; abbreviated units are not exact totals."""
    record(value, "screenshot")
    played_at = text(value.get("time"), "截图 time")
    try:
        if len(played_at) != 5 or time.fromisoformat(played_at).strftime("%H:%M") != played_at:
            raise ValueError()
    except ValueError:
        raise LedgerError("截图 time 必须为 HH:MM") from None
    teams = record(value.get("teams"), "截图 teams")
    if set(teams) != {p["team"] for p in game["performances"]}:
        raise LedgerError("截图 teams 必须包含比赛的两个固定队名")
    team_stats = {}
    for team, stats in teams.items():
        record(stats, "截图队伍数据")
        for key in ("kills", "deaths", "assists"):
            integer(stats.get(key), f"截图队伍 {key}")
        objectives = stats.get("objectives")
        if not isinstance(objectives, list) or len(objectives) != 4:
            raise LedgerError("截图 objectives 必须按画面顺序填写四个目标计数")
        for count in objectives:
            integer(count, "截图目标计数")
        gold = text(stats.get("gold"), "截图队伍 gold")
        if not re.fullmatch(r"\d+(?:\.\d+)?k?", gold):
            raise LedgerError("截图队伍经济须保留显示数字及可选 k 单位")
        team_stats[team] = {**{key: stats[key] for key in ("kills", "deaths", "assists")},
                            "gold": gold, "objectives": objectives}
    rows = value.get("players")
    if not isinstance(rows, list) or len(rows) != 10:
        raise LedgerError("截图 players 必须包含 10 人的原始数据")
    if accounts is None:
        accounts = {p["account"].casefold(): p["player_id"] for p in game["performances"]}
    participants = {p["player_id"] for p in game["performances"]}
    players = []
    seen = set()
    for row in rows:
        record(row, "截图选手数据")
        account = text(row.get("account"), "截图 account")
        player_id = accounts.get(account.casefold())
        if player_id not in participants or player_id in seen:
            raise LedgerError("截图选手账号必须与本局 10 人逐一对应")
        seen.add(player_id)
        fields = {key: text(row.get(key), f"截图 {key}") for key in ("display_name", "gold", "damage", "rating")}
        if any(not re.fullmatch(r"\d+(?:\.\d+)?k?", fields[key]) for key in ("gold", "damage")):
            raise LedgerError("截图经济、伤害须保留显示数字及可选 k 单位")
        rating(fields["rating"])
        players.append({"account": account, "player_id": player_id, **fields})
        if "mvp" in row:
            players[-1]["mvp"] = boolean(row["mvp"], "截图 mvp") if row["mvp"] is not None else None
    team_by_player = {p["player_id"]: p["team"] for p in game["performances"]}
    validate_mvp([{**p, "team": team_by_player[p["player_id"]]} for p in players])
    return {"time": played_at, "duration_minutes": integer(value.get("duration_minutes"), "截图时长", 1),
            "type": text(value.get("type"), "截图类型"),
            "headline": text(value.get("headline"), "截图顶部击杀数"), "teams": team_stats, "players": players}


def series_state(series: dict, games: list) -> dict:
    scores = {series["team_a"]: 0, series["team_b"]: 0}
    winner = None
    for expected, game in enumerate(games, 1):
        if game["number"] != expected:
            raise LedgerError("小局必须从第 1 局起连续录入")
        if winner is not None or expected > series["best_of"]:
            raise LedgerError("系列赛已经结束，不能再追加小局")
        scores[game["winner"]] += 1
        if scores[game["winner"]] == series["best_of"] // 2 + 1:
            winner = game["winner"]
    return {**series, "format": f"BO{series['best_of']}", "games": len(games),
            "score_a": scores[series["team_a"]], "score_b": scores[series["team_b"]],
            "winner": winner, "status": "completed" if winner else "in_progress"}
