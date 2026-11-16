import copy
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.app import Application
from lol_match_ledger.config import Settings
from lol_match_ledger.domain import POSITIONS
from lol_match_ledger.errors import LedgerError, SyncFailed
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import entry_context, game_revisions, public_report, read_report
from lol_match_ledger.tencent.tables import tables
from test_ledger import game, roster, screenshot
from test_tencent import FakeClient


def positioned_game(number=1, winner="甲队"):
    data = game(number, winner)
    for i, row in enumerate(data["players"]):
        row["position"] = POSITIONS[i % 5]
    return data


def positions(number=1, name="选手0", value="中单"):
    return {"series_id": "s1", "game_number": number, "players": [{"name": name, "position": value}]}


class PositionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "ledger.sqlite3"
        self.ledger = Ledger(self.path)
        self.ledger.import_players(roster())
        self.ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})

    def tearDown(self):
        self.ledger.close()
        self.directory.cleanup()

    def performance(self, number, game_number=1):
        return next(p for p in self.ledger.report()["games"]
                    if p["player_id"] == f"p{number}" and p["game_number"] == game_number)

    def test_common_positions_use_all_appearances_and_keep_unknown_visible(self):
        self.ledger.import_games([positioned_game(), game(2, "乙队")])
        report = self.ledger.report()
        for snapshot in (report, public_report(report)):
            first = next(p for p in snapshot["players"] if p["name"] == "选手0")
            self.assertEqual(first["common_positions"], [{"position": "上单", "games": 1, "rate": 0.5}])
            self.assertEqual((first["position_games"], first["unknown_position_games"]), (1, 1))
            absent = next(p for p in snapshot["players"] if p["name"] == "选手10")
            self.assertEqual((absent["common_positions"], absent["unknown_position_games"]), ([], 0))
        self.assertEqual(self.performance(0)["position"], "上单")
        self.assertIsNone(self.performance(0, 2)["position"])
        self.assertEqual(tables(report)["个人统计"][1][-1], "上单 50.00%（1/2局）\n待确认 1/2局（50.00%）")

    def test_top_three_ties_and_corrections_are_recalculated_from_details(self):
        self.ledger.add_series({"id": "s2", "date": "2026-10-13", "format": "BO5", "teams": ["甲队", "乙队"]})
        games = []
        for number, value in enumerate(("辅助", "打野", "中单", "上单"), 1):
            data = game(number, "甲队" if number % 2 else "乙队", series_id="s2")
            data["players"][0]["position"] = value
            games.append(data)
        self.ledger.import_games(games)
        first = self.ledger.report()["players"][0]
        self.assertEqual(first["common_positions"], [{"position": value, "games": 1, "rate": 0.25}
                                                    for value in ("上单", "打野", "中单")])
        self.assertEqual((first["position_games"], first["unknown_position_games"]), (4, 0))
        correction = {**positions(), "series_id": "s2"}
        self.ledger.import_positions([correction], replace=True)
        self.assertEqual(self.ledger.import_positions([correction])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report()["players"][0]["common_positions"], [
            {"position": "中单", "games": 2, "rate": 0.5},
            {"position": "上单", "games": 1, "rate": 0.25},
            {"position": "打野", "games": 1, "rate": 0.25}])

    def test_missing_positions_are_not_inferred_from_champion_or_other_players(self):
        data = positioned_game()
        data["players"][0].pop("position")
        data["players"][0]["champion"] = "德莱厄斯"
        self.ledger.import_games([data])
        first = self.ledger.report()["players"][0]
        self.assertEqual(first["common_positions"], [])
        self.assertEqual((first["position_games"], first["unknown_position_games"]), (0, 1))
        self.assertEqual(tables(self.ledger.report())["个人统计"][1][-1], "待确认 1/1局（100.00%）")

    def test_full_import_preserves_omitted_position_and_requires_replace_to_change_or_clear(self):
        self.ledger.import_games([positioned_game()])
        before = self.ledger.report()
        self.assertEqual(self.ledger.import_games([game()])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), before)
        changed = positioned_game()
        changed["players"][0]["position"] = "辅助"
        with self.assertRaisesRegex(LedgerError, "位置.*冲突"):
            self.ledger.import_games([changed])
        self.ledger.import_games([changed], replace=True)
        self.assertEqual(self.performance(0)["position"], "辅助")
        self.assertEqual(self.ledger.report()["series"], before["series"])
        changed["players"][0]["position"] = None
        with self.assertRaisesRegex(LedgerError, "位置.*冲突"):
            self.ledger.import_games([changed])
        self.ledger.import_games([changed], replace=True)
        cleared = self.ledger.report()
        self.assertIsNone(self.performance(0)["position"])
        self.assertEqual(self.ledger.import_games(entry_context(cleared, "s1")["games"])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), cleared)

    def test_position_only_import_is_idempotent_preserves_other_data_and_rejects_conflicts(self):
        self.ledger.import_games([{**game(), "screenshot": screenshot()}, game(2)])
        self.ledger.set_reward("s1", "选手0", "200")
        before = self.ledger.report()
        cached_revision = game_revisions(before)["s1"]["1"]
        document = positions()
        self.assertEqual(self.ledger.import_positions([document])["games"][0]["status"], "replaced")
        after = self.ledger.report()
        self.assertEqual(self.performance(0)["position"], "中单")
        self.assertNotEqual(game_revisions(after)["s1"]["1"], cached_revision)
        self.assertEqual(self.ledger.import_positions([document])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), after)
        stripped = copy.deepcopy(after)
        for row in stripped["games"]:
            row["position"] = None
        for row, original in zip(stripped["players"], before["players"]):
            for key in ("common_positions", "position_games", "unknown_position_games"):
                row[key] = original[key]
        self.assertEqual(stripped, before)
        for value in ("辅助", None):
            with self.subTest(value=value), self.assertRaisesRegex(LedgerError, "位置冲突"):
                self.ledger.import_positions([positions(value=value)])
        self.ledger.import_positions([positions(value="辅助")], replace=True)
        self.assertEqual(self.performance(0)["position"], "辅助")
        self.ledger.import_positions([positions(value=None)], replace=True)
        self.assertEqual(self.ledger.report(), before)

    def test_bad_positions_participants_or_later_game_roll_back_whole_batch(self):
        self.ledger.import_games([game(), game(2)])
        before = self.ledger.report()
        invalid = [positions(value=value) for value in ("ADC", "", "未知", True, 1, [], {})]
        invalid += [positions(name="选手10"), positions(name="未登记人员"), positions(3),
                    {**positions(), "players": []}, {**positions(), "players": [{"name": "选手0"}]},
                    {**positions(), "players": positions()["players"] * 2}]
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaises(LedgerError):
                self.ledger.import_positions([positions(2), bad])
            self.assertEqual(self.ledger.report(), before)
        for value in ("ADC", "", True, 1, [], {}):
            bad = positioned_game(2)
            bad["players"][0]["position"] = value
            with self.subTest(value=value), self.assertRaises(LedgerError):
                self.ledger.import_games([positioned_game(), bad], replace=True)
            self.assertEqual(self.ledger.report(), before)

    def test_stale_position_patch_does_not_overwrite_new_game_data(self):
        self.ledger.import_games([game()])
        cached = {**positions(), "expected_revision": game_revisions(self.ledger.report())["s1"]["1"]}
        changed = game()
        changed["players"][0]["kills"] += 1
        self.ledger.import_games([changed], replace=True)
        before = self.ledger.report()
        with self.assertRaisesRegex(LedgerError, "已变化"):
            self.ledger.import_positions([cached], replace=True)
        self.assertEqual(self.ledger.report(), before)

    def test_guarded_batches_share_one_snapshot_and_reject_a_stale_later_game(self):
        self.ledger.import_games([game(), game(2)])
        for command in ("import_games", "import_positions"):
            with self.subTest(command=command):
                report = self.ledger.report()
                revisions = game_revisions(report)["s1"]
                documents = (entry_context(report, "s1")["games"] if command == "import_games" else
                             [positions(1), positions(2)])
                for document in documents:
                    document["expected_revision"] = revisions[str(document["game_number"])]
                with patch("lol_match_ledger.ledger.read_report", wraps=read_report) as read:
                    getattr(self.ledger, command)(documents, replace=True)
                    self.assertEqual(read.call_count, 1)
                before = self.ledger.report()
                revisions = game_revisions(before)["s1"]
                for document in documents:
                    document["expected_revision"] = revisions[str(document["game_number"])]
                documents[0]["players"][0]["position"] = "辅助"
                documents[1]["expected_revision"] = "stale"
                with self.assertRaisesRegex(LedgerError, "已变化"):
                    getattr(self.ledger, command)(documents, replace=True)
                self.assertEqual(self.ledger.report(), before)

    def test_legacy_migration_leaves_positions_unknown_and_preserves_corrections_on_reopen(self):
        self.ledger.import_games([{**game(), "screenshot": screenshot()}])
        before = self.ledger.report()
        schema = (Path(__file__).resolve().parents[1] / "lol_match_ledger/schema.sql").read_text(encoding="utf-8")
        schema = schema.replace("    position TEXT CHECK(position IN ('上单', '打野', '中单', '下路', '辅助')),\n", "")
        legacy_path = Path(self.directory.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_path)) as db, db:
            db.executescript(schema)
            for table in ("players", "accounts", "series", "games", "performances", "game_screenshots", "rewards"):
                columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
                rows = self.ledger.db.execute(f"SELECT {','.join(columns)} FROM {table}").fetchall()
                if rows:
                    db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", rows)
        with Ledger(legacy_path) as migrated:
            self.assertEqual(migrated.report(), before)
            migrated.import_positions([positions()])
            after = migrated.report()
        with Ledger(legacy_path) as reopened:
            self.assertEqual(reopened.report(), after)

    def test_position_sync_preserves_patch_and_publishes_proportion_after_retry(self):
        self.ledger.import_games([{**game(), "source": "人工录入"}])
        root = Path(self.directory.name)
        settings = Settings(db=self.path, credentials=root / "missing.json", target=root / "target.json")
        settings.target.write_text('{"file_id":"file"}', encoding="utf-8")
        app = Application(settings)
        client = FakeClient()
        client.fail_next_write = True
        with patch.object(app, "_client", return_value=client):
            with self.assertRaises(SyncFailed):
                app.execute("positions", {"games": [positions()], "sync": True})
            self.assertEqual(self.performance(0)["position"], "中单")
            self.assertTrue(app.execute("sync")["synced"])
        self.assertEqual(self.ledger.import_positions([positions()])["games"][0]["status"], "unchanged")
        sheet = tables(self.ledger.report())["个人统计"]
        self.assertEqual(sheet[0][-1], "常用3个位置出场比例")
        self.assertEqual(sheet[1][-1], "中单 100.00%（1/1局）")
        self.assertEqual(len(sheet[0]), 20)
        writes = [w for w in client.writes if w["sheetId"] == "个人统计"]
        self.assertTrue(all(len(row["values"]) == 20 for row in writes[-1]["gridData"]["rows"]))
        self.assertEqual(writes[-1]["gridData"]["rows"][1]["values"][-1]["cellValue"], {"text": "中单 100.00%（1/1局）"})


if __name__ == "__main__":
    unittest.main()
