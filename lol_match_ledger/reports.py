"""Reports are recalculated from raw rows in a single SQLite snapshot."""

import json
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
from sqlite3 import Connection

from .domain import POSITIONS, money, series_state
from .errors import LedgerError


def read_report(db: Connection) -> dict:
    games_by_series = defaultdict(list)
    for row in db.execute("SELECT * FROM games ORDER BY series_id, number"):
        games_by_series[row["series_id"]].append(dict(row))
    series = [series_state(dict(row), games_by_series[row["id"]])
              for row in db.execute("SELECT * FROM series ORDER BY played_on, id")]
    details = [dict(row) for row in db.execute("""
        SELECT p.*, g.winner, g.source, n.name
        FROM performances p JOIN games g ON p.series_id=g.series_id AND p.game_number=g.number
        JOIN players n ON p.player_id=n.id ORDER BY p.series_id, p.game_number, p.team, p.player_id
    """)]
    for row in details:
        if row["mvp"] is not None:
            row["mvp"] = bool(row["mvp"])
    players = [dict(row) for row in db.execute("SELECT * FROM players ORDER BY id")]
    accounts = [dict(row) for row in db.execute("SELECT * FROM accounts ORDER BY account")]
    rewards = [dict(row) for row in db.execute("""
        SELECT r.*, p.name FROM rewards r JOIN players p ON r.player_id=p.id ORDER BY series_id, player_id
    """)]
    report = build_report(players, accounts, series, details, rewards)
    report["screenshots"] = [{"series_id": row["series_id"], "game_number": row["game_number"],
                              "screenshot": json.loads(row["data"])}
                             for row in db.execute("SELECT * FROM game_screenshots ORDER BY series_id, game_number")]
    return report


def build_report(players: list, accounts: list, series: list, details: list, rewards: list) -> dict:
    states = {row["id"]: row for row in series}
    performances = defaultdict(list)
    allocations = defaultdict(list)
    aliases = defaultdict(list)
    game_ids = defaultdict(list)
    for row in details:
        performances[row["player_id"]].append(row)
    for row in rewards:
        allocations[row["player_id"]].append(row)
    for row in accounts:
        aliases[row["player_id"]].append(row["account"])
        if row["is_game_id"]:
            game_ids[row["player_id"]].append(row["account"])
    summaries = []
    for player in players:
        player_id = player["id"]
        rows = performances[player_id]
        participation = {row["series_id"]: row["team"] for row in rows}
        completed = {sid: team for sid, team in participation.items() if states[sid]["winner"]}
        game_wins = sum(row["team"] == row["winner"] for row in rows)
        series_wins = sum(states[sid]["winner"] == team for sid, team in completed.items())
        kills, deaths, assists = (sum(row[key] for row in rows) for key in ("kills", "deaths", "assists"))
        amount = sum(row["amount_cents"] for row in allocations[player_id])
        ratings = [row["rating"] for row in rows if row["rating"] is not None]
        mvp_rows = [row for row in rows if row["mvp"] is not None]
        winner_mvp = sum(row["mvp"] and row["team"] == row["winner"] for row in mvp_rows)
        loser_mvp = sum(row["mvp"] and row["team"] != row["winner"] for row in mvp_rows)
        positions = Counter(row["position"] for row in rows if row.get("position") is not None)
        common_positions = [{"position": value, "games": count, "rate": count / len(rows)}
                            for value, count in sorted(positions.items(),
                                                       key=lambda item: (-item[1], POSITIONS.index(item[0])))[:3]]
        summaries.append({**player, "accounts": aliases[player_id], "game_ids": game_ids[player_id],
                          "games": len(rows), "game_wins": game_wins,
                          "game_win_rate": game_wins / len(rows) if rows else None,
                          "series": len(participation), "completed_series": len(completed),
                          "series_wins": series_wins,
                          "series_win_rate": series_wins / len(completed) if completed else None,
                          "kills": kills, "deaths": deaths, "assists": assists,
                          "kda": (kills + assists) / deaths if deaths else None,
                          "avg_kills": kills / len(rows) if rows else None,
                          "avg_deaths": deaths / len(rows) if rows else None,
                          "avg_assists": assists / len(rows) if rows else None,
                          "avg_rating": sum(ratings) / len(ratings) if ratings else None,
                          "rated_games": len(ratings), "mvp_games": len(mvp_rows),
                          "winner_mvp": winner_mvp if mvp_rows else None,
                          "loser_mvp": loser_mvp if mvp_rows else None,
                          "mvp_rate": (winner_mvp + loser_mvp) / len(mvp_rows) if mvp_rows else None,
                          "common_positions": common_positions, "position_games": sum(positions.values()),
                          "unknown_position_games": len(rows) - sum(positions.values()),
                          "reward": money(amount)})
    return {"players": summaries, "series": series, "games": details,
            "rewards": [{"series_id": row["series_id"], "player_id": row["player_id"], "name": row["name"],
                         "amount": money(row["amount_cents"])} for row in rewards]}


def series_date_labels(series: list) -> dict:
    counts = Counter(row["played_on"] for row in series)
    numbers = Counter()
    labels = {}
    for row in sorted(series, key=lambda s: (s["played_on"], s["id"])):
        day = row["played_on"]
        numbers[day] += 1
        labels[row["id"]] = day if counts[day] == 1 else f'{day}\n第{numbers[day]}场'
    return labels


def series_reward_values(report: dict) -> dict:
    """Display registered per-person amounts without inferring recipients or allocations."""
    grouped = defaultdict(list)
    for row in report["rewards"]:
        grouped[row["series_id"]].append(row)
    values = {}
    for series_id, rows in grouped.items():
        amounts = {Decimal(row["amount"]) for row in rows}
        values[series_id] = (float(next(iter(amounts))) if len(amounts) == 1 else
                             "\n".join(f'{row["name"]}：{row["amount"]}' for row in sorted(rows, key=lambda r: r["name"])))
    return values


def public_report(report: dict) -> dict:
    """Use names externally; stable keys remain inside the ledger."""
    names = {p["id"]: p["name"] for p in report["players"]}
    screenshots = []
    for row in report.get("screenshots", []):
        raw = row["screenshot"]
        players = [{**{k: v for k, v in p.items() if k != "player_id"}, "name": names[p["player_id"]]}
                   for p in raw["players"]]
        screenshots.append({**row, "screenshot": {**raw, "players": players}})
    return {**report,
            "series_labels": series_date_labels(report["series"]),
            "series_rewards": series_reward_values(report),
            "players": [{k: v for k, v in p.items() if k != "id"} for p in report["players"]],
            "games": [{k: v for k, v in p.items() if k != "player_id"} for p in report["games"]],
            "rewards": [{k: v for k, v in p.items() if k != "player_id"} for p in report["rewards"]],
            "screenshots": screenshots}


def game_revisions(report: dict) -> dict:
    """Version the loaded series, name mappings, game and original evidence."""
    details = defaultdict(list)
    for row in report["games"]:
        details[row["series_id"], row["game_number"]].append(row)
    screenshots = {(row["series_id"], row["game_number"]): row["screenshot"]
                   for row in report.get("screenshots", [])}
    names = [(p["id"], p["name"]) for p in report["players"]]
    revisions = {}
    for series in report["series"]:
        revisions[series["id"]] = {}
        for number in range(1, series["best_of"] + 1):
            key = series["id"], number
            payload = [series, names, details[key], screenshots.get(key)]
            serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
            revisions[series["id"]][str(number)] = sha256(serialized.encode("utf-8")).hexdigest()
    return revisions


def entry_context(report: dict, series_id: str | None = None) -> dict:
    """Compact roster and, optionally, complete game inputs for AI review."""
    report = public_report(report)
    context = {"players": [{key: p[key] for key in ("name", "accounts", "game_ids")} for p in report["players"]],
               "series": report["series"]}
    if series_id is None:
        return context
    series = next((s for s in report["series"] if s["id"] == series_id), None)
    if series is None:
        raise LedgerError(f"比赛不存在：{series_id}")
    games = {}
    for row in report["games"]:
        if row["series_id"] != series_id:
            continue
        game = games.setdefault(row["game_number"], {"series_id": series_id, "game_number": row["game_number"],
                               "winner": row["winner"], "source": row["source"], "players": []})
        player = {key: row[key] for key in ("name", "team", "champion", "kills", "deaths", "assists")}
        if row["account"]:
            player["account"] = row["account"]
        player.update({key: row[key] for key in ("rating", "mvp", "position")})
        game["players"].append(player)
    for row in report.get("screenshots", []):
        if row["series_id"] == series_id:
            game = games[row["game_number"]]
            same_players = ({p["name"] for p in game["players"]} ==
                            {p["name"] for p in row["screenshot"]["players"]})
            game["screenshot" if same_players else "original_screenshot"] = row["screenshot"]
    return {**context, "series": [series], "next_game": None if series["winner"] else series["games"] + 1,
            "games": list(games.values())}
