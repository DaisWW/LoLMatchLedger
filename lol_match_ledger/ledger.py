import hashlib
import json
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path


class LedgerError(ValueError):
    pass


def record(value, field):
    if not isinstance(value, dict):
        raise LedgerError(f"{field} 必须是 JSON 对象")
    return value


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{field} 必须是非空字符串")
    return value.strip()


def integer(value, field, minimum=0):
    if type(value) is not int or value < minimum:
        raise LedgerError(f"{field} 必须是 >= {minimum} 的整数")
    return value


def money_cents(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise LedgerError("金额必须是有效数字") from None
    if not amount.is_finite() or amount < 0 or amount > 10**10:
        raise LedgerError("金额必须在 0 到 10000000000 元之间")
    if amount * 100 != (amount * 100).to_integral_value():
        raise LedgerError("金额必须非负，且最多两位小数")
    cents = int(amount * 100)
    return cents


def money(cents):
    return f"{cents // 100}.{cents % 100:02d}"


class Ledger:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS players (
                id TEXT PRIMARY KEY, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS accounts (
                key TEXT PRIMARY KEY, account TEXT NOT NULL,
                player_id TEXT NOT NULL REFERENCES players(id)
            );
            CREATE TABLE IF NOT EXISTS series (
                id TEXT PRIMARY KEY, played_on TEXT NOT NULL,
                best_of INTEGER NOT NULL, team_a TEXT NOT NULL, team_b TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS games (
                series_id TEXT NOT NULL REFERENCES series(id), number INTEGER NOT NULL,
                winner TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL,
                PRIMARY KEY(series_id, number)
            );
            CREATE TABLE IF NOT EXISTS performances (
                series_id TEXT NOT NULL, game_number INTEGER NOT NULL,
                player_id TEXT NOT NULL REFERENCES players(id), account TEXT NOT NULL,
                team TEXT NOT NULL, champion TEXT NOT NULL,
                kills INTEGER NOT NULL, deaths INTEGER NOT NULL, assists INTEGER NOT NULL,
                PRIMARY KEY(series_id, game_number, player_id),
                FOREIGN KEY(series_id, game_number) REFERENCES games(series_id, number)
                    ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS rewards (
                series_id TEXT NOT NULL REFERENCES series(id),
                player_id TEXT NOT NULL REFERENCES players(id),
                amount_cents INTEGER NOT NULL, paid_cents INTEGER NOT NULL,
                PRIMARY KEY(series_id, player_id)
            );
        """)

    def close(self):
        self.db.close()

    def import_players(self, document):
        record(document, "人员文件")
        players = document.get("players")
        if not isinstance(players, list) or not players:
            raise LedgerError("players 必须是非空数组")
        seen = set()
        with self.db:
            for player in players:
                record(player, "人员")
                player_id = text(player.get("id"), "人员 id")
                if player_id in seen:
                    raise LedgerError(f"人员 id 重复：{player_id}")
                seen.add(player_id)
                name = text(player.get("name"), "人员 name")
                accounts = player.get("accounts")
                if not isinstance(accounts, list) or not accounts:
                    raise LedgerError(f"{name} 至少需要一个账号/截图显示名")
                self.db.execute("INSERT INTO players VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET name=excluded.name", (player_id, name))
                for account in accounts:
                    account = text(account, "account")
                    key = account.casefold()
                    existing = self.db.execute("SELECT player_id FROM accounts WHERE key=?", (key,)).fetchone()
                    if existing and existing[0] != player_id:
                        raise LedgerError(f"账号已属于另一人：{account}")
                    self.db.execute("INSERT OR IGNORE INTO accounts VALUES (?, ?, ?)", (key, account, player_id))
        return {"players_processed": len(players)}

    def add_series(self, document):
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
        teams = [text(team, "队名") for team in teams]
        if teams[0] == teams[1]:
            raise LedgerError("两个队名不能相同")
        values = (series_id, played_on, best_of, *teams)
        with self.db:
            existing = self.db.execute("SELECT * FROM series WHERE id=?", (series_id,)).fetchone()
            if existing:
                if tuple(existing) != values:
                    raise LedgerError("比赛编号已存在且内容不同，请检查编号")
                return {"series_id": series_id, "status": "unchanged"}
            self.db.execute("INSERT INTO series VALUES (?, ?, ?, ?, ?)", values)
        return {"series_id": series_id, "status": "created"}

    def _series(self, series_id):
        row = self.db.execute("SELECT * FROM series WHERE id=?", (series_id,)).fetchone()
        if row is None:
            raise LedgerError(f"比赛不存在：{series_id}")
        return dict(row)

    def _state(self, series_id):
        series = self._series(series_id)
        scores = {series["team_a"]: 0, series["team_b"]: 0}
        games = self.db.execute("SELECT * FROM games WHERE series_id=? ORDER BY number", (series_id,)).fetchall()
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

    def import_games(self, documents, replace=False):
        if not isinstance(documents, list) or not documents:
            raise LedgerError("小局数据必须包含至少一局")
        results = []
        affected = set()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for document in documents:
                record(document, "小局")
                series_id = text(document.get("series_id"), "series_id")
                series = self._series(series_id)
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
                    account = text(row.get("account"), "account")
                    player = self.db.execute("SELECT player_id FROM accounts WHERE key=?", (account.casefold(),)).fetchone()
                    if player is None:
                        raise LedgerError(f"未知账号，请先登记人员：{account}")
                    player_id = player[0]
                    if player_id in seen:
                        raise LedgerError(f"同一人不能在同一局出现两次：{player_id}")
                    seen.add(player_id)
                    team = text(row.get("team"), "team")
                    if team not in teams:
                        raise LedgerError("选手 team 必须使用比赛的固定队名，不能随红蓝方变化")
                    champion = text(row.get("champion"), "champion")
                    stats = tuple(integer(row.get(key), key) for key in ("kills", "deaths", "assists"))
                    performances.append((player_id, account, team, champion, *stats))
                if any(sum(row[2] == team for row in performances) != 5 for team in teams):
                    raise LedgerError("每支队伍必须各有 5 人")
                # Source and account aliases do not change the meaning of a recorded game.
                canonical = sorted((row[0], *row[2:]) for row in performances)
                digest = hashlib.sha256(json.dumps([winner, canonical], ensure_ascii=False).encode()).hexdigest()
                existing = self.db.execute("SELECT digest FROM games WHERE series_id=? AND number=?", (series_id, number)).fetchone()
                if existing and existing[0] == digest:
                    affected.add(series_id)
                    results.append({"series_id": series_id, "game_number": number, "status": "unchanged"})
                    continue
                if existing and not replace:
                    raise LedgerError(f"{series_id} 第 {number} 局内容冲突；核对后使用 --replace 更正")
                self.db.execute("DELETE FROM games WHERE series_id=? AND number=?", (series_id, number))
                self.db.execute("INSERT INTO games VALUES (?, ?, ?, ?, ?)", (series_id, number, winner, source, digest))
                self.db.executemany("INSERT INTO performances VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    [(series_id, number, *row) for row in performances])
                affected.add(series_id)
                results.append({"series_id": series_id, "game_number": number, "status": "replaced" if existing else "created"})
            for series_id in affected:
                self._validate_series(series_id)
        return {"games": results, "series": [self._state(s) for s in sorted(affected)]}

    def _validate_series(self, series_id):
        state = self._state(series_id)
        switched = self.db.execute("""
            SELECT player_id FROM performances WHERE series_id=?
            GROUP BY player_id HAVING COUNT(DISTINCT team)>1
        """, (series_id,)).fetchone()
        if switched:
            raise LedgerError(f"同一系列赛中人员不能换到对方队伍：{switched[0]}")
        rewards = self.db.execute("SELECT player_id FROM rewards WHERE series_id=?", (series_id,)).fetchall()
        participants = {r[0] for r in self.db.execute("SELECT DISTINCT player_id FROM performances WHERE series_id=?", (series_id,))}
        if rewards and (not state["winner"] or any(r[0] not in participants for r in rewards)):
            raise LedgerError("更正会使已有奖金记录失去已结束比赛/参赛人员，请先撤销相关奖金")

    def delete_game(self, series_id, number):
        with self.db:
            cursor = self.db.execute("DELETE FROM games WHERE series_id=? AND number=?", (series_id, number))
            if not cursor.rowcount:
                raise LedgerError("小局不存在")
            self._validate_series(series_id)
        return {"deleted": number, "series": self._state(series_id)}

    def set_reward(self, series_id, player_id, amount, paid="0"):
        amount_cents, paid_cents = money_cents(amount), money_cents(paid)
        if paid_cents > amount_cents:
            raise LedgerError("已发金额不能超过应得金额")
        if not self._state(series_id)["winner"]:
            raise LedgerError("整场比赛结束后才能登记奖金")
        if not self.db.execute("SELECT 1 FROM performances WHERE series_id=? AND player_id=?", (series_id, player_id)).fetchone():
            raise LedgerError("奖金接收人必须实际参加过这场比赛")
        with self.db:
            self.db.execute("INSERT INTO rewards VALUES (?, ?, ?, ?) ON CONFLICT(series_id, player_id) DO UPDATE SET amount_cents=excluded.amount_cents, paid_cents=excluded.paid_cents",
                            (series_id, player_id, amount_cents, paid_cents))
        return {"series_id": series_id, "player_id": player_id, "amount": money(amount_cents), "paid": money(paid_cents)}

    def delete_reward(self, series_id, player_id):
        with self.db:
            cursor = self.db.execute("DELETE FROM rewards WHERE series_id=? AND player_id=?", (series_id, player_id))
            if not cursor.rowcount:
                raise LedgerError("奖金记录不存在")
        return {"deleted_reward": {"series_id": series_id, "player_id": player_id}}

    def report(self):
        series = [self._state(r[0]) for r in self.db.execute("SELECT id FROM series ORDER BY played_on, id")]
        states = {s["id"]: s for s in series}
        details = [dict(r) for r in self.db.execute("""
            SELECT p.*, g.winner, g.source, n.name
            FROM performances p JOIN games g ON p.series_id=g.series_id AND p.game_number=g.number
            JOIN players n ON p.player_id=n.id ORDER BY p.series_id, p.game_number, p.team, p.player_id
        """)]
        rewards = [dict(r) for r in self.db.execute("SELECT r.*, p.name FROM rewards r JOIN players p ON r.player_id=p.id ORDER BY series_id, player_id")]
        players = []
        for player in self.db.execute("SELECT * FROM players ORDER BY id"):
            rows = [r for r in details if r["player_id"] == player["id"]]
            participation = {r["series_id"]: r["team"] for r in rows}
            completed = {sid: team for sid, team in participation.items() if states[sid]["winner"]}
            game_wins = sum(r["team"] == r["winner"] for r in rows)
            series_wins = sum(states[sid]["winner"] == team for sid, team in completed.items())
            kills, deaths, assists = (sum(r[key] for r in rows) for key in ("kills", "deaths", "assists"))
            allocations = [r for r in rewards if r["player_id"] == player["id"]]
            amount = sum(r["amount_cents"] for r in allocations)
            paid = sum(r["paid_cents"] for r in allocations)
            accounts = [r[0] for r in self.db.execute("SELECT account FROM accounts WHERE player_id=? ORDER BY account", (player["id"],))]
            players.append({"id": player["id"], "name": player["name"], "accounts": accounts,
                            "games": len(rows), "game_wins": game_wins,
                            "game_win_rate": game_wins / len(rows) if rows else None,
                            "series": len(participation), "completed_series": len(completed), "series_wins": series_wins,
                            "series_win_rate": series_wins / len(completed) if completed else None,
                            "kills": kills, "deaths": deaths, "assists": assists,
                            "kda": (kills + assists) / deaths if deaths else None,
                            "reward": money(amount), "paid": money(paid), "unpaid": money(amount - paid)})
        return {"players": players, "series": series, "games": details,
                "rewards": [{"series_id": r["series_id"], "player_id": r["player_id"], "name": r["name"],
                             "amount": money(r["amount_cents"]), "paid": money(r["paid_cents"]),
                             "unpaid": money(r["amount_cents"] - r["paid_cents"])} for r in rewards]}
