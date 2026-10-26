import copy
import tempfile
import unittest
from pathlib import Path

from lol_match_ledger.app import Application
from lol_match_ledger.config import Settings
from lol_match_ledger.errors import LedgerError
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import entry_context
from test_ledger import game, roster, screenshot


class EditConflictTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        path = Path(self.directory.name)
        self.settings = Settings(db=path / "ledger.sqlite3", target=path / "target.json", credentials=path / "missing.json")
        self.app = Application(self.settings)
        self.ledger = Ledger(self.settings.db)
        self.ledger.import_players(roster())
        self.ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})

    def tearDown(self):
        self.ledger.close()
        self.directory.cleanup()

    def versions(self):
        return self.app.execute("state")["game_revisions"]["s1"]

    def test_stale_game_save_and_delete_reject_changes_to_details_source_metrics_or_evidence(self):
        self.ledger.import_games([{**game(), "screenshot": screenshot()}])
        for field in ("kills", "source", "rating", "mvp", "position", "screenshot"):
            with self.subTest(field=field):
                cached = entry_context(self.ledger.report(), "s1")["games"][0]
                cached["expected_revision"] = self.versions()["1"]
                latest = copy.deepcopy(cached)
                if field == "source":
                    latest["source"] = "corrected.png"
                elif field == "screenshot":
                    latest["screenshot"]["players"][0]["damage"] = "63.1k"
                elif field == "mvp":
                    latest["players"][0][field] = True
                elif field == "position":
                    latest["players"][0][field] = "中单"
                else:
                    latest["players"][0][field] += 1
                self.ledger.import_games([latest], replace=True)
                before = self.ledger.report()
                with self.assertRaisesRegex(LedgerError, "已变化.*重新载入"):
                    self.app.execute("import", {"games": [cached], "replace": True})
                with self.assertRaisesRegex(LedgerError, "已变化.*重新载入"):
                    self.app.execute("delete-game", {"series_id": "s1", "game_number": 1,
                                                      "expected_revision": cached["expected_revision"]})
                self.assertEqual(self.ledger.report(), before)
        latest = entry_context(self.ledger.report(), "s1")["games"][0]
        latest["expected_revision"] = self.versions()["1"]
        latest["players"][0]["assists"] += 1
        self.assertEqual(self.app.execute("import", {"games": [latest], "replace": True})["games"][0]["status"], "replaced")
        self.app.execute("delete-game", {"series_id": "s1", "game_number": 1, "expected_revision": self.versions()["1"]})
        self.assertEqual(self.ledger.report()["games"], [])

    def test_new_game_slot_and_entire_guarded_batch_use_loaded_snapshot(self):
        versions = self.versions()
        batch = [{**game(n), "expected_revision": versions[str(n)]} for n in (1, 2)]
        self.assertTrue(all(g["status"] == "created" for g in self.ledger.import_games(batch)["games"]))
        self.ledger.delete_game("s1", 2)
        self.ledger.delete_game("s1", 1)
        versions = self.versions()
        self.ledger.import_games([game()])  # Another process filled the originally empty slot.
        before = self.ledger.report()
        with self.assertRaisesRegex(LedgerError, "已变化"):
            self.ledger.import_games([{**game(), "expected_revision": versions["1"]}], replace=True)
        batch = [{**game(2), "expected_revision": self.versions()["2"]},
                 {**game(), "expected_revision": versions["1"]}]
        with self.assertRaisesRegex(LedgerError, "已变化"):
            self.ledger.import_games(batch, replace=True)
        self.assertEqual(self.ledger.report(), before)

    def test_name_reuse_blocks_game_and_reward_forms_without_retargeting_them(self):
        loaded = self.app.execute("state")
        cached_game = {**game(), "expected_revision": loaded["game_revisions"]["s1"]["1"]}
        cached_reward = {"series_id": "s1", "player_id": loaded["player_refs"]["选手0"],
                         "previous_name": "选手0", "amount": "30"}
        self.ledger.import_games([game(), game(2)])
        self.ledger.set_reward("s1", "p0", "20")
        self.ledger.set_reward("s1", "p1", "10")
        self.ledger.import_players({"players": [{"id": "p0", "name": "新姓名"}, {"id": "p1", "name": "选手0"}]})
        before = self.ledger.report()
        with self.assertRaisesRegex(LedgerError, "已变化"):
            self.app.execute("import", {"games": [cached_game], "replace": True})
        for action in ("reward", "delete-reward"):
            with self.subTest(action=action), self.assertRaisesRegex(LedgerError, "已变化.*重新选择"):
                self.app.execute(action, cached_reward)
        self.assertEqual(self.ledger.report(), before)
        updated = {**cached_reward, "previous_name": "新姓名"}
        self.app.execute("reward", updated)
        amounts = {r["name"]: r["amount"] for r in self.ledger.report()["rewards"]}
        self.assertEqual(amounts, {"新姓名": "30.00", "选手0": "10.00"})
        self.app.execute("delete-reward", updated)
        self.assertEqual(self.ledger.report()["rewards"][0]["name"], "选手0")

    def test_next_game_version_rejects_reused_name_before_any_game_exists(self):
        cached = {**game(), "expected_revision": self.versions()["1"]}
        for index, row in enumerate(cached["players"]):
            row["name"] = f"选手{index}"
            row.pop("account")
        self.ledger.import_players({"players": [{"id": "p0", "name": "新姓名"}, {"id": "p10", "name": "选手0"}]})
        with self.assertRaisesRegex(LedgerError, "已变化"):
            self.ledger.import_games([cached])
        self.assertEqual(self.ledger.report()["games"], [])


if __name__ == "__main__":
    unittest.main()
