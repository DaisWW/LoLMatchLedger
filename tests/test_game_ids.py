import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from lol_match_ledger.errors import LedgerError
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import entry_context
from test_ledger import game, roster


class GameIdTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "ledger.sqlite3"
        self.ledger = Ledger(self.path)
        self.ledger.import_players(roster())
        self.ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})

    def tearDown(self):
        self.ledger.close()
        self.directory.cleanup()

    def player(self):
        return next(row for row in self.ledger.report()["players"] if row["id"] == "p0")

    def test_confirmed_ids_are_reusable_accounts_and_survive_rename_and_repeated_registration(self):
        self.ledger.import_games([game(), game(2)])
        self.ledger.set_reward("s1", "选手0", "200")
        before = self.ledger.report()
        document = {"players": [{"name": "选手0", "game_ids": [" Main#12345 ", "main#12345", "Second#54321"]}]}
        self.ledger.import_players(document)
        after = self.ledger.report()
        self.ledger.import_players(document)
        self.assertEqual(self.ledger.report(), after)
        self.assertEqual(self.player()["game_ids"], ["Main#12345", "Second#54321"])
        self.assertEqual(self.player()["accounts"], ["Account0", "Main#12345", "Second#54321"])
        for key in ("games", "series", "rewards", "screenshots"):
            self.assertEqual(after[key], before[key])
        self.ledger.import_players({"players": [{"previous_name": "选手0", "name": "新称呼", "accounts": ["ShortAlias"]}]})
        self.assertEqual(self.player()["game_ids"], ["Main#12345", "Second#54321"])
        context = entry_context(self.ledger.report(), "s1")
        person = next(row for row in context["players"] if row["name"] == "新称呼")
        self.assertEqual(person["game_ids"], ["Main#12345", "Second#54321"])
        second = game(2)
        second["players"][0]["account"] = "Main#12345"
        self.assertEqual(self.ledger.import_games([second])["games"][0]["status"], "unchanged")

    def test_explicit_list_replaces_display_ids_and_empty_list_keeps_old_accounts(self):
        self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["First#12345", "Second#54321"]}]})
        self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["Second#54321"]}]})
        self.assertEqual(self.player()["game_ids"], ["Second#54321"])
        self.assertIn("First#12345", self.player()["accounts"])
        self.ledger.import_players({"players": [{"name": "选手0", "game_ids": []}]})
        self.assertEqual(self.player()["game_ids"], [])
        self.assertIn("Second#54321", self.player()["accounts"])

    def test_invalid_ids_and_account_ownership_conflicts_roll_back_the_complete_batch(self):
        self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["Original#12345"]}]})
        before = self.ledger.report()
        for bad in (None, "string", {}, [1], [" "], ["Account1"]):
            with self.subTest(value=bad), self.assertRaises(LedgerError):
                self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["New#12345"]},
                                                        {"name": "新人", "game_ids": bad}]})
            self.assertEqual(self.ledger.report(), before)
        with self.assertRaises(LedgerError):
            self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["Account1"]}]})
        self.assertEqual(self.ledger.report(), before)

    def test_cached_game_ids_cannot_overwrite_another_entry_update(self):
        self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["Original#12345"]}]})
        cached = {"id": "p0", "previous_name": "选手0", "name": "选手0",
                  "previous_game_ids": ["Original#12345"], "game_ids": ["Manual#23456"]}
        self.ledger.import_players({"players": [{"name": "选手0", "game_ids": ["Updated#34567"]}]})
        before = self.ledger.report()
        with self.assertRaisesRegex(LedgerError, "游戏 ID 已变化"):
            self.ledger.import_players({"players": [{"name": "批次新人"}, cached]})
        self.assertEqual(self.ledger.report(), before)
        cached["previous_game_ids"] = [" updated#34567 "]
        self.ledger.import_players({"players": [cached]})
        self.assertEqual(self.player()["game_ids"], ["Manual#23456"])
        before = self.ledger.report()
        for invalid in (None, "Manual#23456", [1]):
            with self.subTest(value=invalid), self.assertRaises(LedgerError):
                self.ledger.import_players({"players": [{**cached, "previous_game_ids": invalid}]})
            self.assertEqual(self.ledger.report(), before)

    def test_old_account_schema_migrates_without_guessing_display_ids_or_changing_records(self):
        legacy_path = Path(self.directory.name) / "legacy.sqlite3"
        legacy_schema = (Path(__file__).resolve().parents[1] / "lol_match_ledger/schema.sql").read_text(encoding="utf-8").replace(
            ",\n    is_game_id INTEGER NOT NULL DEFAULT 0 CHECK(is_game_id IN (0, 1))", "")
        with closing(sqlite3.connect(legacy_path)) as db, db:
            db.executescript(legacy_schema)
            db.execute("INSERT INTO players VALUES ('p', '原人员')")
            db.execute("INSERT INTO accounts VALUES ('original#12345', 'Original#12345', 'p')")
        with Ledger(legacy_path) as migrated:
            person = migrated.report()["players"][0]
            self.assertEqual(person["accounts"], ["Original#12345"])
            self.assertEqual(person["game_ids"], [])
            migrated.import_players({"players": [{"name": "原人员", "game_ids": ["Original#12345"]}]})
            after = migrated.report()
        with Ledger(legacy_path) as reopened:
            self.assertEqual(reopened.report(), after)


if __name__ == "__main__":
    unittest.main()
