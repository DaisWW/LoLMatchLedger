"""Project one ledger report into the four shared sheets."""

from decimal import Decimal
from pathlib import Path

from ..reports import series_date_labels, series_reward_values


def tables(report):
    players = [["姓名", "奖金(元)", "参赛场次", "系列赛胜场", "系列赛胜率(%)", "出场局数",
                "小局胜场", "小局胜率(%)", "击杀", "死亡", "助攻", "累计KDA", "场均击杀", "场均死亡",
                "场均助攻", "场均评分", "胜方MVP(次)", "败方MVP(次)", "场均MVP(%)", "常用3个位置出场比例"]]
    for p in sorted(report["players"], key=_player_order):
        kda = round(p["kda"], 2) if p["kda"] is not None else ("无死亡" if p["games"] else "")
        players.append([p["name"], float(p["reward"]), p["series"], p["series_wins"], rate(p["series_win_rate"]),
                        p["games"], p["game_wins"], rate(p["game_win_rate"]), p["kills"], p["deaths"],
                        p["assists"], kda, rounded(p["avg_kills"]), rounded(p["avg_deaths"]),
                        rounded(p["avg_assists"]), rounded(p["avg_rating"]),
                        p["winner_mvp"] if p["winner_mvp"] is not None else "",
                        p["loser_mvp"] if p["loser_mvp"] is not None else "", rate(p["mvp_rate"]),
                        _common_positions(p)])
    team_players = {}
    for g in report["games"]:
        team_players.setdefault((g["series_id"], g["team"]), set()).add(g["name"])
    rewards = series_reward_values(report)
    labels = series_date_labels(report["series"])
    ordered_series = sorted(report["series"], key=lambda s: (s["played_on"], s["id"]), reverse=True)
    series = [["日期", "赛制", "A队队员", "B队队员", "A胜局", "B胜局", "胜方", "每人奖金(元)"]]
    for s in ordered_series:
        members = ["、".join(sorted(team_players.get((s["id"], s[key]), []))) for key in ("team_a", "team_b")]
        winner = {s["team_a"]: "A队", s["team_b"]: "B队"}.get(s["winner"], "")
        series.append([labels[s["id"]], s["format"], *members, s["score_a"], s["score_b"], winner,
                       rewards.get(s["id"], "")])
    unique_games = {}
    for g in report["games"]:
        unique_games.setdefault((g["series_id"], g["game_number"]), g)
    screenshots = {}
    for g in unique_games.values():
        image = {"image": g["source"]} if Path(g["source"]).suffix.casefold() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp") else "未提供原图"
        screenshots.setdefault(g["series_id"], [""] * 5)[g["game_number"] - 1] = image
    games = [["日期", "第1局", "第2局", "第3局", "第4局", "第5局"]]
    for s in ordered_series:
        if s["id"] in screenshots:
            games.append([labels[s["id"]], *screenshots[s["id"]]])
    roster = [["姓名", "游戏ID"]] + [[p["name"], "\n".join(p["game_ids"])] for p in report["players"]]
    return {"个人统计": players, "比赛记录": series, "小局明细": games, "人员名单": roster}


def _player_order(player):
    return (-Decimal(player["reward"]), -(player["avg_rating"] if player["avg_rating"] is not None else -1))


def _common_positions(player):
    total = player["games"]
    values = [f'{row["position"]} {row["rate"]:.2%}（{row["games"]}/{total}局）'
              for row in player["common_positions"]]
    unknown = player["unknown_position_games"]
    if unknown:
        values.append(f"待确认 {unknown}/{total}局（{unknown / total:.2%}）")
    return "\n".join(values)


def rate(value):
    return round(value * 100, 2) if value is not None else ""


def rounded(value):
    return round(value, 2) if value is not None else ""
