import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from lol_match_ledger.errors import LedgerError
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import entry_context
from test_ledger import game, roster, screenshot


def metrics_game(number=1, winner="甲队"):
    result = game(number, winner)
    for i, row in enumerate(result["players"]):
        row["rating"] = "10.0" if i == 0 else "0" if i == 1 else None
        row["mvp"] = i in (0, 5)
    return result


class PlayerMetricsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "ledger.sqlite3"
        self.ledger = Ledger(self.path)
        self.ledger.import_players(roster())
        self.ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})

    def tearDown(self):
        self.ledger.close()
        self.directory.cleanup()

    def player(self, number):
        return next(p for p in self.ledger.report()["players"] if p["id"] == f"p{number}")

    def test_averages_use_appearances_and_known_samples_and_split_mvp_by_game_result(self):
        first, second, third = metrics_game(), metrics_game(2, "乙队"), metrics_game(3)
        second["players"][0]["rating"] = 6
        third["players"][0].update(rating=None, mvp=None)
        self.ledger.import_games([first, second, third])
        player = self.player(0)
        self.assertEqual([player[key] for key in ("avg_kills", "avg_deaths", "avg_assists")], [8, 0, 4])
        self.assertEqual((player["avg_rating"], player["rated_games"]), (8, 2))
        self.assertEqual((player["winner_mvp"], player["loser_mvp"], player["mvp_games"], player["mvp_rate"]), (1, 1, 2, 1))
        zero = self.player(1)
        self.assertEqual((zero["avg_rating"], zero["winner_mvp"], zero["loser_mvp"], zero["mvp_rate"]), (0, 0, 0, 0))
        self.assertEqual((self.player(5)["winner_mvp"], self.player(5)["loser_mvp"]), (1, 2))
        absent = self.player(10)
        self.assertTrue(all(absent[key] is None for key in ("avg_kills", "avg_deaths", "avg_assists", "avg_rating", "winner_mvp", "loser_mvp", "mvp_rate")))

    def test_missing_mvp_is_unknown_even_when_rating_is_highest(self):
        data = {**game(), "screenshot": screenshot()}
        data["screenshot"]["players"][0]["rating"] = "18.0"
        self.ledger.import_games([data])
        self.assertEqual(self.player(0)["avg_rating"], 18)
        self.assertIsNone(self.player(0)["winner_mvp"])
        self.assertEqual(self.player(0)["mvp_games"], 0)
        self.assertIsNone(self.player(0)["mvp_rate"])

    def test_screenshot_badges_are_imported_by_person_and_do_not_depend_on_score_ties(self):
        self.ledger.import_players({"players": [{"name": "选手0", "accounts": ["Alias0"]}]})
        data = {**game(), "screenshot": screenshot()}
        data["screenshot"]["players"].reverse()
        for row in data["screenshot"]["players"]:
            row["mvp"] = row["account"] in ("Account0", "Account5")
            if row["account"] == "Account0":
                row["account"] = "Alias0"
        self.ledger.import_games([data])
        self.assertEqual((self.player(0)["winner_mvp"], self.player(5)["loser_mvp"]), (1, 1))
        self.assertEqual(self.player(1)["mvp_rate"], 0)
        self.assertEqual(self.player(0)["avg_rating"], 13.2)
        before = self.ledger.report()
        self.assertEqual(self.ledger.import_games(entry_context(before, "s1")["games"])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), before)

    def test_metrics_change_requires_replace_and_preserves_identity_and_original_evidence(self):
        data = {**game(), "screenshot": screenshot()}
        self.ledger.import_games([data])
        digest = self.ledger.db.execute("SELECT digest FROM games").fetchone()[0]
        old_raw = self.ledger.report()["screenshots"]
        changed = game()
        changed["players"][0].update(rating=8.5, mvp=True)
        with self.assertRaisesRegex(LedgerError, "评分/MVP.*冲突"):
            self.ledger.import_games([changed])
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "replaced")
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.db.execute("SELECT digest FROM games").fetchone()[0], digest)
        self.assertEqual(self.player(0)["avg_rating"], 8.5)
        self.assertEqual(self.ledger.report()["screenshots"], old_raw)
        before = self.ledger.report()
        self.ledger.import_games([game()], replace=True)
        self.assertEqual(self.ledger.report(), before)
        self.assertEqual(self.ledger.import_games(entry_context(before, "s1")["games"])["games"][0]["status"], "unchanged")
        changed["players"][0].update(rating=None, mvp=None)
        self.ledger.import_games([changed], replace=True)
        cleared = self.ledger.report()
        self.assertIsNone(self.player(0)["avg_rating"])
        self.assertIsNone(self.player(0)["winner_mvp"])
        self.assertEqual(self.ledger.import_games(entry_context(cleared, "s1")["games"])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), cleared)

    def test_invalid_metric_or_later_game_rolls_back_entire_batch(self):
        self.ledger.import_games([metrics_game()])
        before = self.ledger.report()
        changed = metrics_game()
        changed["players"][0]["rating"] = 7
        for key, value in (("rating", -1), ("rating", "10k"), ("rating", "NaN"), ("rating", float("inf")),
                           ("rating", True), ("rating", []), ("mvp", 1), ("mvp", "false")):
            with self.subTest(key=key, value=value):
                bad = metrics_game(2)
                bad["players"][0][key] = value
                with self.assertRaises(LedgerError):
                    self.ledger.import_games([changed, bad], replace=True)
                self.assertEqual(self.ledger.report(), before)
        with self.assertRaisesRegex(LedgerError, "连续"):
            self.ledger.import_games([changed, metrics_game(3)], replace=True)
        self.assertEqual(self.ledger.report(), before)

    def test_each_team_has_at_most_one_badge_including_preserved_metrics(self):
        self.ledger.import_games([metrics_game()])
        before = self.ledger.report()
        changed = game()
        changed["players"][1]["mvp"] = True
        with self.assertRaisesRegex(LedgerError, "最多.*一名"):
            self.ledger.import_games([changed], replace=True)
        self.assertEqual(self.ledger.report(), before)
        data = {**game(2), "screenshot": screenshot()}
        for row in data["screenshot"]["players"][:2]:
            row["mvp"] = True
        with self.assertRaisesRegex(LedgerError, "最多.*一名"):
            self.ledger.import_games([data])
        self.assertEqual(self.ledger.report(), before)
        changed["players"][0]["mvp"] = False
        self.ledger.import_games([changed], replace=True)
        self.assertEqual((self.player(0)["winner_mvp"], self.player(1)["winner_mvp"]), (0, 1))

    def test_substitute_and_delete_recalculate_means_and_badges(self):
        second = metrics_game(2, "乙队")
        second["players"][0]["account"] = "Account10"
        self.ledger.import_games([metrics_game(), second])
        self.assertEqual((self.player(10)["games"], self.player(10)["loser_mvp"], self.player(10)["avg_kills"]), (1, 1, 8))
        self.ledger.delete_game("s1", 2)
        self.assertEqual(self.player(10)["games"], 0)
        self.assertIsNone(self.player(10)["loser_mvp"])

    def test_legacy_schema_backfills_raw_ratings_once_without_rewriting_original_rows(self):
        data = {**game(), "screenshot": screenshot()}
        self.ledger.import_games([data])
        before = self.ledger.report()
        # Recreate the original schema from before this feature to exercise a real migration.
        legacy_schema = (Path(__file__).resolve().parents[1] / "lol_match_ledger/schema.sql").read_text(encoding="utf-8").replace(
            "    rating REAL, mvp INTEGER CHECK(mvp IN (0, 1)),\n", "")
        legacy_path = Path(self.directory.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_path)) as db, db:
            db.executescript(legacy_schema)
            for table in ("players", "accounts", "series", "games", "performances", "game_screenshots", "rewards"):
                columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
                rows = self.ledger.db.execute(f"SELECT {','.join(columns)} FROM {table}").fetchall()
                if rows:
                    db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", rows)
        with Ledger(legacy_path) as migrated:
            self.assertEqual(migrated.report(), before)
            changed = game()
            changed["players"][0].update(rating=2, mvp=False)
            migrated.import_games([changed], replace=True)
            after = migrated.report()
        with Ledger(legacy_path) as reopened:
            self.assertEqual(reopened.report(), after)
            self.assertEqual(reopened.report()["screenshots"], before["screenshots"])


if __name__ == "__main__":
    unittest.main()
