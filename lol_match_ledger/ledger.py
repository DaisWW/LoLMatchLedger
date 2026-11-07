"""The single write boundary for the local ledger."""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .domain import boolean, integer, money, money_cents, normalize_game, normalize_screenshot, normalize_series, position, rating, record, series_state, text, validate_mvp
from .errors import LedgerError
from .reports import entry_context, game_revisions, read_report


class Ledger:
    def __init__(self, path: str | Path, timeout: float = 5.0):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=timeout)
        self.db.row_factory = sqlite3.Row
        self._writing = False
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
            self._migrate_game_ids()
            self._migrate_metrics()
            self._migrate_positions()
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.close()

    def close(self) -> None:
        self.db.close()

    def _migrate_game_ids(self):
        if "is_game_id" in {row["name"] for row in self.db.execute("PRAGMA table_info(accounts)")}:
            return
        with self._write():
            if "is_game_id" not in {row["name"] for row in self.db.execute("PRAGMA table_info(accounts)")}:
                self.db.execute("ALTER TABLE accounts ADD COLUMN is_game_id INTEGER NOT NULL DEFAULT 0 CHECK(is_game_id IN (0, 1))")

    def _migrate_metrics(self):
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(performances)")}
        if {"rating", "mvp"} <= columns:
            return
        with self._write():
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(performances)")}
            for name, kind in (("rating", "REAL"), ("mvp", "INTEGER CHECK(mvp IN (0, 1))")):
                if name in columns:
                    continue
                self.db.execute(f"ALTER TABLE performances ADD COLUMN {name} {kind}")
                for row in self.db.execute("SELECT * FROM game_screenshots"):
                    for player in json.loads(row["data"])["players"]:
                        value = player.get(name)
                        if name == "rating":
                            try:
                                value = rating(value)
                            except LedgerError:
                                continue  # Preserve unsupported legacy raw values as unknown metrics.
                        elif value is not None:
                            value = boolean(value, "截图 mvp")
                        self.db.execute(f"UPDATE performances SET {name}=? WHERE series_id=? AND game_number=? AND player_id=?",
                                        (value, row["series_id"], row["game_number"], player["player_id"]))

    def _migrate_positions(self):
        if "position" in {row["name"] for row in self.db.execute("PRAGMA table_info(performances)")}:
            return
        with self._write():
            if "position" not in {row["name"] for row in self.db.execute("PRAGMA table_info(performances)")}:
                self.db.execute("ALTER TABLE performances ADD COLUMN position TEXT CHECK(position IN ('上单', '打野', '中单', '下路', '辅助'))")

    @contextmanager
    def _write(self):
        if self._writing:
            yield
            return
        # Lock before any read used to validate a write, not only at the first INSERT.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._writing = True
            try:
                yield
            finally:
                self._writing = False

    def import_players(self, document: dict) -> dict:
        record(document, "人员文件")
        players = document.get("players")
        if not isinstance(players, list) or not players:
            raise LedgerError("players 必须是非空数组")
        seen = set()
        with self._write():
            for player in players:
                record(player, "人员")
                name = text(player.get("name"), "姓名")
                if "id" in player:
                    player_id = text(player["id"], "人员 id")
                    if "previous_name" in player:
                        previous_name = text(player["previous_name"], "原姓名")
                        existing = self.db.execute("SELECT name FROM players WHERE id=?", (player_id,)).fetchone()
                        if existing is None or existing["name"] != previous_name:
                            raise LedgerError("人员信息已变化，请重新读取人员后再修改")
                elif "previous_name" in player:
                    player_id = self._player(player["previous_name"])["id"]
                else:
                    matches = self.db.execute("SELECT id FROM players WHERE name=?", (name,)).fetchall()
                    if len(matches) > 1:
                        raise LedgerError(f"姓名重复，请先用不同称呼区分：{name}")
                    player_id = matches[0]["id"] if matches else "p-" + uuid4().hex
                if player_id in seen:
                    raise LedgerError(f"人员重复：{name}")
                seen.add(player_id)
                if self.db.execute("SELECT 1 FROM players WHERE name=? AND id<>?", (name, player_id)).fetchone():
                    raise LedgerError(f"姓名已属于另一人，请使用不同称呼：{name}")
                if "previous_game_ids" in player:
                    previous_ids = player["previous_game_ids"]
                    if not isinstance(previous_ids, list):
                        raise LedgerError("previous_game_ids 必须是数组")
                    previous_keys = {text(value, "原游戏ID").casefold() for value in previous_ids}
                    current_keys = {row[0] for row in self.db.execute(
                        "SELECT key FROM accounts WHERE player_id=? AND is_game_id=1", (player_id,))}
                    if previous_keys != current_keys:
                        raise LedgerError("游戏 ID 已变化，请重新载入人员后再修改")
                accounts = player.get("accounts", [])
                if not isinstance(accounts, list):
                    raise LedgerError(f"{name} 的 accounts 必须是数组")
                game_ids = player.get("game_ids", [])
                if not isinstance(game_ids, list):
                    raise LedgerError(f"{name} 的 game_ids 必须是数组")
                self.db.execute("""
                    INSERT INTO players (id, name) VALUES (?, ?)
                    ON CONFLICT(id) DO UPDATE SET name=excluded.name
                """, (player_id, name))
                for account in accounts + game_ids:
                    account = text(account, "account")
                    key = account.casefold()
                    existing = self.db.execute("SELECT player_id FROM accounts WHERE key=?", (key,)).fetchone()
                    if existing and existing[0] != player_id:
                        raise LedgerError(f"账号已属于另一人：{account}")
                    self.db.execute("INSERT OR IGNORE INTO accounts (key, account, player_id) VALUES (?, ?, ?)",
                                    (key, account, player_id))
                if "game_ids" in player:
                    self.db.execute("UPDATE accounts SET is_game_id=0 WHERE player_id=?", (player_id,))
                    self.db.executemany("UPDATE accounts SET is_game_id=1 WHERE key=? AND player_id=?",
                                        [(text(account, "游戏ID").casefold(), player_id) for account in game_ids])
        return {"players_processed": len(players)}

    def _player(self, reference, previous_name=None) -> dict:
        reference = text(reference, "姓名")
        if previous_name is not None:
            previous_name = text(previous_name, "原姓名")
            row = self.db.execute("SELECT id, name FROM players WHERE id=?", (reference,)).fetchone()
            if row is None or row["name"] != previous_name:
                raise LedgerError("人员信息已变化，请重新选择奖金接收人后再操作")
            return dict(row)
        matches = self.db.execute("SELECT id, name FROM players WHERE name=? OR id=?", (reference, reference)).fetchall()
        if not matches:
            raise LedgerError(f"人员未登记：{reference}")
        if len(matches) != 1:
            raise LedgerError(f"姓名不唯一，请先用不同称呼区分：{reference}")
        return dict(matches[0])

    def add_series(self, document: dict) -> dict:
        series = normalize_series(document)
        with self._write():
            existing = self.db.execute("SELECT * FROM series WHERE id=?", (series["id"],)).fetchone()
            if existing:
                if dict(existing) != series:
                    raise LedgerError("比赛编号已存在且内容不同，请检查编号")
                return {"series_id": series["id"], "status": "unchanged"}
            self.db.execute("""
                INSERT INTO series (id, played_on, best_of, team_a, team_b)
                VALUES (:id, :played_on, :best_of, :team_a, :team_b)
            """, series)
        return {"series_id": series["id"], "status": "created"}

    def _series(self, series_id: str) -> dict:
        row = self.db.execute("SELECT * FROM series WHERE id=?", (series_id,)).fetchone()
        if row is None:
            raise LedgerError(f"比赛不存在：{series_id}")
        return dict(row)

    def _state(self, series_id: str) -> dict:
        games = [dict(row) for row in self.db.execute("SELECT * FROM games WHERE series_id=? ORDER BY number", (series_id,))]
        return series_state(self._series(series_id), games)

    def _check_game_revisions(self, documents):
        # Validate every loaded version against one snapshot before writing any game.
        revisions = None
        for document in documents:
            record(document, "小局")
            if "expected_revision" not in document:
                continue
            series_id = text(document.get("series_id"), "series_id")
            number = integer(document.get("game_number"), "game_number", 1)
            expected = text(document["expected_revision"], "expected_revision")
            if revisions is None:
                revisions = game_revisions(read_report(self.db))
            if expected != revisions.get(series_id, {}).get(str(number)):
                raise LedgerError("比赛、小局或人员信息已变化，请核对后重新载入小局")

    def import_games(self, documents: list, replace: bool = False) -> dict:
        if not isinstance(documents, list) or not documents:
            raise LedgerError("小局数据必须包含至少一局")
        boolean(replace, "replace")
        results = []
        affected = set()
        with self._write():
            self._check_game_revisions(documents)
            accounts = dict(self.db.execute("SELECT key, player_id FROM accounts"))
            names = {}
            for person in self.db.execute("SELECT id, name FROM players"):
                names[person["name"]] = None if person["name"] in names else person["id"]
            for document in documents:
                series_id = text(document.get("series_id"), "series_id")
                game = normalize_game(document, self._series(series_id), accounts, names)
                number = game["number"]
                existing = self.db.execute("SELECT digest, source FROM games WHERE series_id=? AND number=?",
                                           (series_id, number)).fetchone()
                previous_performances = {row["player_id"]: dict(row) for row in self.db.execute("""
                    SELECT player_id, account, rating, mvp, position FROM performances WHERE series_id=? AND game_number=?
                """, (series_id, number))}
                if existing and replace:
                    for row in game["performances"]:
                        row["account"] = row["account"] or previous_performances.get(row["player_id"], {}).get("account", "")
                previous = self.db.execute("SELECT data FROM game_screenshots WHERE series_id=? AND game_number=?",
                                           (series_id, number)).fetchone()
                screenshot = previous["data"] if previous else None
                screenshot_changed = False
                screenshot_players = {}
                if "screenshot" in document:
                    raw = normalize_screenshot(document["screenshot"], game, accounts)
                    screenshot_players = {p["player_id"]: p for p in raw["players"]}
                    screenshot = json.dumps(raw, ensure_ascii=False, sort_keys=True, allow_nan=False)
                    screenshot_changed = previous is None or screenshot != previous["data"]
                    if existing and screenshot_changed and not replace:
                        raise LedgerError(f"{series_id} 第 {number} 局截图数据冲突；核对后使用 --replace 更正")
                metrics_changed = False
                for row in game["performances"]:
                    old = previous_performances.get(row["player_id"], {})
                    raw = screenshot_players.get(row["player_id"], {})
                    for key in ("rating", "mvp", "position"):
                        if key not in row:
                            row[key] = raw.get(key, old.get(key))
                        if key == "rating":
                            row[key] = rating(row[key])
                        elif key == "mvp" and row[key] is not None:
                            row[key] = bool(row[key])
                        metrics_changed = metrics_changed or row[key] != old.get(key)
                validate_mvp(game["performances"])
                if existing and metrics_changed and not replace:
                    raise LedgerError(f"{series_id} 第 {number} 局评分/MVP/位置 数据冲突；核对后使用 --replace 更正")
                if existing and existing["digest"] == game["digest"]:
                    status = "unchanged"
                    if replace and existing["source"] != game["source"]:
                        self.db.execute("UPDATE games SET source=:source WHERE series_id=:series_id AND number=:number", game)
                        status = "replaced"
                    if replace:
                        cursor = self.db.executemany("""
                            UPDATE performances SET account=:account, rating=:rating, mvp=:mvp, position=:position
                            WHERE series_id=:series_id AND game_number=:game_number
                            AND player_id=:player_id AND (account<>:account OR rating IS NOT :rating OR mvp IS NOT :mvp OR position IS NOT :position)
                        """, [{**row, "series_id": series_id, "game_number": number}
                              for row in game["performances"]])
                        if cursor.rowcount:
                            status = "replaced"
                else:
                    if existing and not replace:
                        raise LedgerError(f"{series_id} 第 {number} 局内容冲突；核对后使用 --replace 更正")
                    self.db.execute("DELETE FROM games WHERE series_id=? AND number=?", (series_id, number))
                    self.db.execute("""
                        INSERT INTO games (series_id, number, winner, source, digest)
                        VALUES (:series_id, :number, :winner, :source, :digest)
                    """, game)
                    self.db.executemany("""
                        INSERT INTO performances (series_id, game_number, player_id, account, team, champion, kills, deaths, assists, rating, mvp, position)
                        VALUES (:series_id, :game_number, :player_id, :account, :team, :champion, :kills, :deaths, :assists, :rating, :mvp, :position)
                    """, [{**row, "series_id": series_id, "game_number": number} for row in game["performances"]])
                    status = "replaced" if existing else "created"
                if screenshot is not None:
                    self.db.execute("""
                        INSERT INTO game_screenshots (series_id, game_number, data) VALUES (?, ?, ?)
                        ON CONFLICT(series_id, game_number) DO UPDATE SET data=excluded.data
                    """, (series_id, number, screenshot))
                    if existing and screenshot_changed:
                        status = "replaced"
                affected.add(series_id)
                results.append({"series_id": series_id, "game_number": number, "status": status})
            states = [self._validate_series(series_id) for series_id in sorted(affected)]
        return {"games": results, "series": states}

    def import_entry(self, document: dict) -> dict:
        series = normalize_series(document.get("series"))
        games = document.get("games")
        if not isinstance(games, list) or not games:
            raise LedgerError("整场录入 games 必须包含至少一局")
        for game in games:
            if text(record(game, "小局").get("series_id"), "series_id") != series["id"]:
                raise LedgerError("整场录入只能包含同一场比赛")
        amount = money_cents(document["winner_reward"]) if "winner_reward" in document else None
        with self._write():
            registration = self.add_series(document["series"])
            for game in games:
                previous = self.db.execute("SELECT source FROM games WHERE series_id=? AND number=?",
                                           (series["id"], game.get("game_number"))).fetchone()
                if previous and previous["source"] != game.get("source"):
                    raise LedgerError("已有小局原图来源冲突，请核对后用 import --replace 更正")
            result = self.import_games(games)
            state = result["series"][0]
            if amount is not None:
                if not state["winner"]:
                    raise LedgerError("整场比赛结束后才能登记胜方奖金")
                winners = list(self.db.execute("""
                    SELECT DISTINCT p.id, p.name FROM performances g JOIN players p ON g.player_id=p.id
                    WHERE g.series_id=? AND g.team=? ORDER BY p.id
                """, (series["id"], state["winner"])))
                recipients = {p["id"] for p in winners}
                for reward in self.db.execute("SELECT * FROM rewards WHERE series_id=?", (series["id"],)):
                    if reward["player_id"] not in recipients or reward["amount_cents"] != amount:
                        raise LedgerError("已有奖金与本次胜方每人金额冲突，请核对后用 reward / delete-reward 更正")
                for person in winners:
                    self.set_reward(series["id"], person["id"], money(amount), person["name"])
            report = read_report(self.db)
            context = entry_context(report, series["id"])
            saved = {g["game_number"]: g for g in context["games"]}
            rewards = [r for r in report["rewards"] if r["series_id"] == series["id"]]
            return {"registration": registration["status"], "series": state,
                    "games": [{**g, "players": len(saved[g["game_number"]]["players"]),
                               "source": saved[g["game_number"]]["source"]} for g in result["games"]],
                    "next_game": context["next_game"],
                    "participants": {team: sorted({p["name"] for g in context["games"] for p in g["players"]
                                                   if p["team"] == team})
                                     for team in (series["team_a"], series["team_b"])},
                    "rewards": [{"name": r["name"], "amount": r["amount"]} for r in rewards]}

    def import_positions(self, documents: list, replace: bool = False) -> dict:
        if not isinstance(documents, list) or not documents:
            raise LedgerError("位置数据必须包含至少一局")
        boolean(replace, "replace")
        results = []
        seen = set()
        with self._write():
            self._check_game_revisions(documents)
            for document in documents:
                series_id = text(document.get("series_id"), "series_id")
                number = integer(document.get("game_number"), "game_number", 1)
                if not self.db.execute("SELECT 1 FROM games WHERE series_id=? AND number=?", (series_id, number)).fetchone():
                    raise LedgerError(f"小局不存在：{series_id} 第 {number} 局；请先录入战绩")
                players = document.get("players")
                if not isinstance(players, list) or not 1 <= len(players) <= 10:
                    raise LedgerError("位置 players 必须包含 1 到 10 人")
                status = "unchanged"
                for row in players:
                    record(row, "选手位置")
                    name = text(row.get("name"), "姓名")
                    player_id = self._player(name)["id"]
                    key = (series_id, number, player_id)
                    if key in seen:
                        raise LedgerError(f"同一小局的位置数据人员重复：{name}")
                    seen.add(key)
                    if "position" not in row:
                        raise LedgerError("选手位置必须填写 position；无法判断时用 null")
                    value = position(row["position"])
                    previous = self.db.execute("SELECT position FROM performances WHERE series_id=? AND game_number=? AND player_id=?", key).fetchone()
                    if previous is None:
                        raise LedgerError(f"{name} 未参加 {series_id} 第 {number} 局")
                    if previous["position"] == value:
                        continue
                    if previous["position"] is not None and not replace:
                        raise LedgerError(f"{series_id} 第 {number} 局 {name} 位置冲突；核对后使用 --replace 更正")
                    self.db.execute("UPDATE performances SET position=? WHERE series_id=? AND game_number=? AND player_id=?", (value, *key))
                    status = "replaced"
                results.append({"series_id": series_id, "game_number": number, "status": status})
        return {"games": results}

    def _validate_series(self, series_id: str) -> dict:
        state = self._state(series_id)
        switched = self.db.execute("""
            SELECT player_id FROM performances WHERE series_id=?
            GROUP BY player_id HAVING COUNT(DISTINCT team)>1
        """, (series_id,)).fetchone()
        if switched:
            name = self.db.execute("SELECT name FROM players WHERE id=?", (switched[0],)).fetchone()[0]
            raise LedgerError(f"同一系列赛中人员不能换到对方队伍：{name}")
        rewards = self.db.execute("SELECT player_id FROM rewards WHERE series_id=?", (series_id,)).fetchall()
        participants = {row[0] for row in self.db.execute("SELECT DISTINCT player_id FROM performances WHERE series_id=?", (series_id,))}
        if rewards and (not state["winner"] or any(row[0] not in participants for row in rewards)):
            raise LedgerError("更正会使已有奖金记录失去已结束比赛/参赛人员，请先撤销相关奖金")
        return state

    def delete_game(self, series_id: str, number: int, expected_revision: str | None = None) -> dict:
        series_id = text(series_id, "series_id")
        number = integer(number, "game_number", 1)
        with self._write():
            if expected_revision is not None:
                self._check_game_revisions([{"series_id": series_id, "game_number": number,
                                             "expected_revision": expected_revision}])
            cursor = self.db.execute("DELETE FROM games WHERE series_id=? AND number=?", (series_id, number))
            if not cursor.rowcount:
                raise LedgerError("小局不存在")
            state = self._validate_series(series_id)
        return {"deleted": number, "series": state}

    def set_reward(self, series_id: str, player_id: str, amount, previous_name: str | None = None) -> dict:
        series_id = text(series_id, "series_id")
        amount_cents = money_cents(amount)
        with self._write():
            person = self._player(player_id, previous_name)
            player_id = person["id"]
            if not self._state(series_id)["winner"]:
                raise LedgerError("整场比赛结束后才能登记奖金")
            if not self.db.execute("SELECT 1 FROM performances WHERE series_id=? AND player_id=?", (series_id, player_id)).fetchone():
                raise LedgerError("奖金接收人必须实际参加过这场比赛")
            self.db.execute("""
                INSERT INTO rewards (series_id, player_id, amount_cents, paid_cents) VALUES (?, ?, ?, 0)
                ON CONFLICT(series_id, player_id) DO UPDATE
                SET amount_cents=excluded.amount_cents
            """, (series_id, player_id, amount_cents))
        return {"series_id": series_id, "name": person["name"], "amount": money(amount_cents)}

    def delete_reward(self, series_id: str, player_id: str, previous_name: str | None = None) -> dict:
        series_id = text(series_id, "series_id")
        with self._write():
            person = self._player(player_id, previous_name)
            player_id = person["id"]
            cursor = self.db.execute("DELETE FROM rewards WHERE series_id=? AND player_id=?", (series_id, player_id))
            if not cursor.rowcount:
                raise LedgerError("奖金记录不存在")
        return {"deleted_reward": {"series_id": series_id, "name": person["name"]}}

    def report(self) -> dict:
        with self.db:
            self.db.execute("BEGIN")
            return read_report(self.db)
