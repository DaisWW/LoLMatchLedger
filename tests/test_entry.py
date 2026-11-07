import copy
import hashlib
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.app import Application
from lol_match_ledger.config import Settings
from lol_match_ledger.errors import LedgerError, SyncFailed, error_result
from lol_match_ledger.ledger import Ledger
from test_ledger import game, roster, screenshot
from test_tencent_images import PNG, png


class EntryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.original_cwd = Path.cwd()
        os.chdir(self.root)
        self.settings = Settings(db=self.root / "ledger.sqlite3", target=self.root / "target.json",
                                 credentials=self.root / "missing.json")
        self.app = Application(self.settings)
        self.app.execute("players", roster())
        self.source = self.root / "original.png"
        self.source.write_bytes(PNG)
        self.document = {"series": {"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]},
                         "games": [game(), game(2, "乙队"), game(3)], "winner_reward": "200.00"}
        for row in self.document["games"]:
            row["source"] = str(self.source)
            row["screenshot"] = screenshot()
        self.document["games"][1]["players"][0]["account"] = "Account10"
        self.document["games"][1]["screenshot"]["players"][0]["account"] = "Account10"

    def tearDown(self):
        os.chdir(self.original_cwd)
        self.directory.cleanup()

    def test_entry_archives_originals_and_awards_all_winners_including_substitute_once(self):
        original = copy.deepcopy(self.document)
        result = self.app.execute("entry", self.document)
        self.assertEqual(self.document, original)
        self.assertTrue(result["local_saved"])
        self.assertFalse(result["dry_run"])
        self.assertEqual((result["series"]["score_a"], result["series"]["score_b"]), (2, 1))
        self.assertIsNone(result["next_game"])
        self.assertEqual(result["participants"]["甲队"], ["选手0", "选手1", "选手10", "选手2", "选手3", "选手4"])
        self.assertEqual(len(result["rewards"]), 6)
        self.assertTrue(all(r["amount"] == "200.00" for r in result["rewards"]))
        for image in result["screenshots"]:
            self.assertEqual(Path(image["source"]).read_bytes(), PNG)
            self.assertEqual(image["sha256"], hashlib.sha256(PNG).hexdigest())
        report = self.app.execute("report")
        self.assertEqual(len(report["games"]), 30)
        self.assertEqual(len(report["screenshots"]), 3)
        self.assertTrue(all(p["rating"] == 13.2 for p in report["games"]))
        self.source.unlink()
        # The stored context refers to archived files and remains reusable after attachments disappear.
        repeat = {**self.document, "games": self.app.execute("context", {"series_id": "s1"})["games"]}
        self.assertTrue(all(g["status"] == "unchanged" for g in self.app.execute("entry", repeat)["games"]))
        self.assertEqual(self.app.execute("report"), report)

    def test_dry_run_uses_snapshot_without_changing_ledger_files_or_publishing(self):
        before = self.settings.db.read_bytes()
        with patch.object(self.app, "_publish") as publish:
            result = self.app.execute("entry", {**self.document, "dry_run": True})
        self.assertFalse(result["local_saved"])
        self.assertTrue(result["dry_run"])
        self.assertEqual(len(result["rewards"]), 6)
        self.assertEqual(self.settings.db.read_bytes(), before)
        self.assertFalse((self.root / "screenshots").exists())
        self.assertFalse(self.settings.sync_state.exists())
        self.assertEqual(self.app.execute("context")["series"], [])
        publish.assert_not_called()
        with self.assertRaisesRegex(LedgerError, "不能.*同时"):
            self.app.execute("entry", {**self.document, "dry_run": True, "sync": True})

    def test_dry_run_does_not_create_missing_ledger_or_migrate_existing_schema(self):
        settings = replace(self.settings, db=self.root / "missing/ledger.sqlite3")
        with self.assertRaisesRegex(LedgerError, "未知账号"):
            Application(settings).execute("entry", {**self.document, "dry_run": True})
        self.assertFalse(settings.db.parent.exists())
        with Ledger(self.settings.db) as ledger:
            ledger.db.execute("ALTER TABLE performances DROP COLUMN position")
            ledger.db.commit()
        before = self.settings.db.read_bytes()
        self.assertTrue(self.app.execute("entry", {**self.document, "dry_run": True})["dry_run"])
        self.assertEqual(self.settings.db.read_bytes(), before)

    def test_invalid_last_game_and_incomplete_reward_roll_back_new_series_and_games(self):
        invalid = copy.deepcopy(self.document)
        invalid["games"][-1]["players"][0]["account"] = "UnknownAccount"
        unfinished = {**self.document, "games": self.document["games"][:1]}
        for document, message in ((invalid, "未知账号"), (unfinished, "结束后")):
            with self.subTest(message=message):
                before = self.app.execute("report")
                with self.assertRaisesRegex(LedgerError, message):
                    self.app.execute("entry", document)
                self.assertEqual(self.app.execute("report"), before)

    def test_reward_write_failure_rolls_back_series_games_and_earlier_rewards(self):
        with Ledger(self.settings.db) as ledger:
            before = ledger.report()
            save_reward = ledger.set_reward
            calls = 0

            def fail_second(*args):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise LedgerError("模拟第二个奖金写入失败")
                return save_reward(*args)

            with patch.object(ledger, "set_reward", side_effect=fail_second):
                with self.assertRaisesRegex(LedgerError, "第二个奖金"):
                    ledger.import_entry(self.document)
            self.assertEqual(ledger.report(), before)
            self.assertFalse(ledger.db.in_transaction)

    def test_game_series_and_reward_conflicts_require_existing_correction_commands(self):
        self.app.execute("entry", self.document)
        changed_game = copy.deepcopy(self.document)
        changed_game["games"][-1]["players"][0]["kills"] += 1
        changed_series = copy.deepcopy(self.document)
        changed_series["series"]["teams"][0] = "不同队名"
        changed_reward = {**self.document, "winner_reward": "300.00"}
        for document in (changed_game, changed_series, changed_reward):
            with self.subTest(document=document):
                before = self.app.execute("report")
                with self.assertRaises(LedgerError):
                    self.app.execute("entry", document)
                self.assertEqual(self.app.execute("report"), before)
        self.app.execute("reward", {"series_id": "s1", "name": "选手5", "amount": "50.00"})
        before = self.app.execute("report")
        with self.assertRaisesRegex(LedgerError, "已有奖金.*冲突"):
            self.app.execute("entry", self.document)
        self.assertEqual(self.app.execute("report"), before)

    def test_invalid_images_and_archive_conflicts_leave_database_unchanged(self):
        original = self.settings.db.read_bytes()
        self.source.write_bytes(b"not a PNG")
        with self.assertRaisesRegex(LedgerError, "PNG"):
            self.app.execute("entry", self.document)
        self.source.write_bytes(PNG)
        preview = self.app.execute("entry", {**self.document, "dry_run": True})
        target = Path(preview["screenshots"][0]["source"])
        target.parent.mkdir(parents=True)
        target.write_bytes(b"conflicting archive")
        with self.assertRaisesRegex(LedgerError, "归档原图内容冲突"):
            self.app.execute("entry", self.document)
        self.assertEqual(target.read_bytes(), b"conflicting archive")
        self.assertEqual(self.settings.db.read_bytes(), original)

    def test_changed_original_with_identical_statistics_is_not_silently_ignored(self):
        self.app.execute("entry", self.document)
        before = self.app.execute("report")
        self.source.write_bytes(png(2, 2))
        with self.assertRaisesRegex(LedgerError, "原图来源冲突"):
            self.app.execute("entry", self.document)
        self.assertEqual(self.app.execute("report"), before)

    def test_two_series_on_same_date_have_separate_images_and_records(self):
        self.app.execute("entry", self.document)
        second = copy.deepcopy(self.document)
        second["series"]["id"] = "s2"
        self.source.write_bytes(png(2, 2))
        for row in second["games"]:
            row["series_id"] = "s2"
        result = self.app.execute("entry", second)
        self.assertEqual(len(list(Path("screenshots/2026-10-12").glob("*.png"))), 6)
        self.assertTrue(all(Path(image["source"]).read_bytes() == png(2, 2) for image in result["screenshots"]))
        self.assertEqual(len(self.app.execute("report")["series"]), 2)

    def test_partial_entry_without_reward_can_resume_and_prize_uses_entire_roster(self):
        first = {"series": self.document["series"], "games": self.document["games"][:2]}
        result = self.app.execute("entry", first)
        self.assertEqual((result["series"]["status"], result["next_game"], result["rewards"]), ("in_progress", 3, []))
        last = {**self.document, "games": self.document["games"][2:]}
        self.assertEqual(len(self.app.execute("entry", last)["rewards"]), 6)

    def test_sync_runs_after_commit_and_failure_only_requires_sync_retry(self):
        def failed_publish(ledger):
            self.assertFalse(ledger.db.in_transaction)
            report = self.app.execute("report")
            self.assertEqual((len(report["games"]), len(report["rewards"])), (30, 6))
            raise LedgerError("模拟腾讯同步失败")

        with patch.object(self.app, "_publish", side_effect=failed_publish):
            with self.assertRaises(SyncFailed) as caught:
                self.app.execute("entry", {**self.document, "sync": True})
        failed = error_result(caught.exception)
        self.assertTrue(failed["local_saved"])
        self.assertFalse(failed["synced"])
        self.assertEqual(failed["retry_args"][3:5], ["--db", str(self.settings.db)])
        self.assertEqual(failed["retry_args"][-1], "sync")
        before = self.app.execute("report")
        with patch.object(self.app, "_publish", return_value={"synced": True}):
            self.assertTrue(self.app.execute("sync")["synced"])
            self.assertTrue(self.app.execute("entry", {**self.document, "sync": True})["sync"]["synced"])
        self.assertEqual(self.app.execute("report"), before)

    def test_secrets_paths_and_misspelled_reward_are_rejected(self):
        secret = copy.deepcopy(self.document)
        secret["games"][0]["source"] = str(self.root / ".secrets/not-an-image.png")
        with patch("pathlib.Path.read_bytes", side_effect=AssertionError("must not read secrets")):
            with self.assertRaisesRegex(LedgerError, ".secrets"):
                self.app.execute("entry", secret)
        unknown = {**self.document, "winner_rewards": "200.00"}
        with self.assertRaisesRegex(LedgerError, "未知整场录入字段"):
            self.app.execute("entry", unknown)
        mixed = copy.deepcopy(self.document)
        mixed["games"][-1]["series_id"] = "s2"
        with self.assertRaisesRegex(LedgerError, "同一场比赛"):
            self.app.execute("entry", mixed)
        self.assertEqual(self.app.execute("report")["series"], [])


if __name__ == "__main__":
    unittest.main()
