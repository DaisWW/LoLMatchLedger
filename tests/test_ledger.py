import copy
import sqlite3
import tempfile
import unittest
from decimal import localcontext
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.domain import money_cents, normalize_game, normalize_screenshot
from lol_match_ledger.errors import LedgerError
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import entry_context, public_report


def roster():
    return {"players": [{"id": f"p{i}", "name": f"选手{i}", "accounts": [f"Account{i}"]} for i in range(11)]}


def game(number=1, winner="甲队", series_id="s1"):
    return {"series_id": series_id, "game_number": number, "winner": winner, "source": f"局{number}.png",
            "players": [{"account": f"Account{i}", "team": "甲队" if i < 5 else "乙队", "champion": "盖伦",
                         "kills": 8 if i == 0 else 1, "deaths": 0 if i == 0 else 2, "assists": 4} for i in range(10)]}


def screenshot():
    return {"time": "20:26", "duration_minutes": 38, "type": "未知", "headline": "34/29",
            "teams": {team: {"kills": 34, "deaths": 29, "assists": 77, "gold": "78.84k",
                              "objectives": [8, 1, 2, 3]} for team in ("甲队", "乙队")},
            "players": [{"account": f"Account{i}", "display_name": f"Account{i}#12345",
                         "gold": "26.27k", "damage": "62.8k", "rating": "13.2"} for i in range(10)]}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.directory.name) / "ledger.sqlite3")
        self.ledger.import_players(roster())
        self.ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})

    def tearDown(self):
        self.ledger.close()
        self.directory.cleanup()

    def player(self, player_id):
        return next(p for p in self.ledger.report()["players"] if p["id"] == player_id)

    def test_bo3_statistics_substitutions_and_rewards(self):
        second = game(2, "乙队")
        second["players"][0]["account"] = "Account10"
        self.ledger.import_games([game(), second, game(3)])
        self.ledger.set_reward("s1", "p0", "12.34")
        player = self.player("p0")
        self.assertEqual((player["games"], player["series"], player["completed_series"]), (2, 1, 1))
        self.assertEqual(player["game_win_rate"], 1)
        self.assertEqual(player["series_win_rate"], 1)
        self.assertIsNone(player["kda"])
        self.assertEqual(player["reward"], "12.34")
        self.assertNotIn("paid", player)
        self.assertNotIn("unpaid", player)
        self.assertEqual(self.player("p10")["game_win_rate"], 0)
        self.assertEqual(self.player("p10")["series_win_rate"], 1)
        self.assertEqual(self.ledger.report()["series"][0]["winner"], "甲队")

    def test_bo5_five_games_and_win_rate_excludes_unfinished_series(self):
        self.ledger.add_series({"id": "s2", "date": "2026-10-13", "format": "BO5", "teams": ["甲队", "乙队"]})
        self.ledger.import_games([game(i, team, "s2") for i, team in enumerate(["乙队", "甲队", "乙队", "甲队", "乙队"], 1)])
        self.ledger.import_games([game()])
        p = self.player("p0")
        self.assertEqual((p["series"], p["completed_series"], p["series_wins"]), (2, 1, 0))
        self.assertEqual(p["series_win_rate"], 0)
        self.assertEqual(p["game_win_rate"], 3 / 6)
        self.assertEqual(self.player("p1")["kda"], 2.5)

    def test_idempotency_aliases_and_explicit_correction(self):
        self.ledger.import_games([game()])
        renamed = game()
        renamed["source"] = "另一张相同截图.png"
        renamed["players"].reverse()
        self.assertEqual(self.ledger.import_games([renamed])["games"][0]["status"], "unchanged")
        self.ledger.import_players({"players": [{"id": "p0", "name": "选手0", "accounts": ["新昵称"]}]})
        renamed = game()
        renamed["players"][0]["account"] = "新昵称"
        self.assertEqual(self.ledger.import_games([renamed])["games"][0]["status"], "unchanged")
        changed = game()
        changed["players"][0]["kills"] = 9
        with self.assertRaisesRegex(LedgerError, "冲突"):
            self.ledger.import_games([changed])
        self.assertEqual(self.player("p0")["kills"], 8)
        self.ledger.import_games([changed], replace=True)
        self.assertEqual((self.player("p0")["games"], self.player("p0")["kills"]), (1, 9))

    def test_name_registration_reuses_person_and_rename_preserves_history(self):
        self.ledger.import_players({"players": [{"name": "新人"}]})
        new_id = next(p["id"] for p in self.ledger.report()["players"] if p["name"] == "新人")
        self.ledger.import_players({"players": [{"name": "新人", "accounts": ["NewAccount"]}]})
        self.assertEqual(next(p["id"] for p in self.ledger.report()["players"] if p["name"] == "新人"), new_id)
        self.ledger.import_games([game(), game(2)])
        self.ledger.set_reward("s1", "选手0", "20.00")
        self.ledger.import_players({"players": [{"previous_name": "选手0", "name": "新称呼"}]})
        self.assertEqual((self.player("p0")["name"], self.player("p0")["games"], self.player("p0")["reward"]),
                         ("新称呼", 2, "20.00"))
        self.assertEqual(self.ledger.import_games([game(), game(2)])["games"][0]["status"], "unchanged")
        self.ledger.set_reward("s1", "新称呼", "30.00")
        self.assertEqual(self.player("p0")["reward"], "30.00")
        self.ledger.delete_reward("s1", "新称呼")
        self.assertEqual(self.player("p0")["reward"], "0.00")

    def test_player_reference_rejects_stale_name_and_missing_id(self):
        self.ledger.import_players({"players": [{"id": "p0", "previous_name": "选手0", "name": "新称呼"}]})
        self.ledger.import_players({"players": [{"name": "选手0"}]})
        before = self.ledger.report()
        stale = {"id": "p0", "previous_name": "选手0", "name": "误改名", "accounts": ["StaleAccount"]}
        with self.assertRaisesRegex(LedgerError, "已变化.*重新读取"):
            self.ledger.import_players({"players": [{"name": "批次新人"}, stale]})
        self.assertEqual(self.ledger.report(), before)
        # A name matching the supplied ID is not an existing stable reference.
        with self.assertRaisesRegex(LedgerError, "已变化.*重新读取"):
            self.ledger.import_players({"players": [{"id": "选手0", "previous_name": "选手0", "name": "误改名"}]})
        self.assertEqual(self.ledger.report(), before)
        self.ledger.import_players({"players": [{"id": "p0", "previous_name": "新称呼", "name": "最终称呼"}]})
        self.assertEqual(self.player("p0")["name"], "最终称呼")
        self.assertEqual(sum(p["name"] == "选手0" for p in self.ledger.report()["players"]), 1)

    def test_names_and_accounts_must_agree_and_duplicates_roll_back(self):
        named = game()
        for index, row in enumerate(named["players"]):
            row["name"] = f"选手{index}"
            row.pop("account")
        self.ledger.import_games([named])
        self.assertTrue(all(not p["account"] for p in self.ledger.report()["games"]))
        self.assertEqual(self.ledger.import_games([game()])["games"][0]["status"], "unchanged")
        wrong = game(2)
        wrong["players"][0]["name"] = "选手1"
        with self.assertRaisesRegex(LedgerError, "归属不一致"):
            self.ledger.import_games([wrong])
        duplicate = copy.deepcopy(named)
        duplicate["game_number"] = 2
        duplicate["players"][0]["name"] = "选手1"
        with self.assertRaisesRegex(LedgerError, "出现两次"):
            self.ledger.import_games([duplicate])
        unknown = copy.deepcopy(named)
        unknown["game_number"] = 2
        unknown["players"][0]["name"] = "未登记"
        with self.assertRaisesRegex(LedgerError, "未登记"):
            self.ledger.import_games([unknown])
        self.assertEqual(self.ledger.report()["series"][0]["games"], 1)

    def test_duplicate_names_cannot_merge_or_move_rewards(self):
        before = self.ledger.report()
        with self.assertRaisesRegex(LedgerError, "姓名已属于另一人"):
            self.ledger.import_players({"players": [{"id": "new", "name": "选手0"}]})
        with self.assertRaisesRegex(LedgerError, "姓名已属于另一人"):
            self.ledger.import_players({"players": [{"previous_name": "选手1", "name": "选手0"}]})
        with self.assertRaisesRegex(LedgerError, "另一人"):
            self.ledger.import_players({"players": [{"name": "冒名者", "accounts": ["Account0"]}]})
        self.assertEqual(self.ledger.report(), before)
        # Old ledgers may already contain duplicate names; a name must not select either one.
        with self.ledger.db:
            self.ledger.db.execute("UPDATE players SET name='选手0' WHERE id='p1'")
        with self.assertRaisesRegex(LedgerError, "姓名重复"):
            self.ledger.import_players({"players": [{"name": "选手0"}]})
        self.ledger.import_games([game(), game(2)])
        with self.assertRaisesRegex(LedgerError, "姓名不唯一"):
            self.ledger.set_reward("s1", "选手0", "20.00")
        self.assertEqual(self.ledger.report()["rewards"], [])

    def test_kda_uses_totals_instead_of_average_of_each_game(self):
        first, second = game(), game(2)
        first["players"][0].update(kills=9, deaths=1, assists=1)
        second["players"][0].update(kills=0, deaths=9, assists=0)
        self.ledger.import_games([first, second])
        self.assertEqual(self.player("p0")["kda"], 1)

    def test_source_only_correction_is_explicit_idempotent_and_atomic(self):
        self.ledger.import_games([game()])
        changed = game()
        changed["source"] = "更正后的来源.png"
        self.assertEqual(self.ledger.import_games([changed])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report()["games"][0]["source"], "局1.png")
        with self.assertRaises(LedgerError):
            self.ledger.import_games([changed, game(3)], replace=True)
        self.assertEqual(self.ledger.report()["games"][0]["source"], "局1.png")
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "replaced")
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "unchanged")
        report = self.ledger.report()
        self.assertTrue(all(row["source"] == changed["source"] for row in report["games"]))
        self.assertEqual((len(report["games"]), self.player("p0")["kills"]), (10, 8))

    def test_atomic_batch_rollback_and_series_completion(self):
        with self.assertRaisesRegex(LedgerError, "已经结束"):
            self.ledger.import_games([game(), game(2), game(3)])
        self.assertEqual(self.player("p0")["games"], 0)
        with self.assertRaisesRegex(LedgerError, "连续"):
            self.ledger.import_games([game(2)])
        self.assertEqual(self.player("p0")["games"], 0)
        self.ledger.import_games([game(), game(2)])
        with self.assertRaises(LedgerError):
            self.ledger.import_games([game(3, "乙队")])
        self.assertEqual(self.player("p0")["games"], 2)

    def test_rejects_invalid_or_ambiguous_input(self):
        mutations = [lambda g: g["players"].pop(),
                     lambda g: g["players"][0].update(kills=True),
                     lambda g: g["players"][0].update(deaths=-1),
                     lambda g: g["players"][0].update(assists=None),
                     lambda g: g["players"][0].update(account="未知昵称"),
                     lambda g: g["players"][0].update(account="Account1"),
                     lambda g: g["players"][0].update(team="蓝色方"),
                     lambda g: g["players"][0].update(team="乙队"),
                     lambda g: g.update(winner="胜利"),
                     lambda g: g.update(source=""),
                     lambda g: g["players"].__setitem__(0, None)]
        for mutation in mutations:
            data = game()
            mutation(data)
            with self.subTest(data=data), self.assertRaises(LedgerError):
                self.ledger.import_games([data])
        self.assertEqual(self.player("p0")["games"], 0)

    def test_player_cannot_switch_sides_within_series(self):
        second = game(2, "乙队")
        second["players"][0]["team"], second["players"][5]["team"] = "乙队", "甲队"
        with self.assertRaisesRegex(LedgerError, "换到"):
            self.ledger.import_games([game(), second])
        self.assertEqual(self.player("p0")["games"], 0)

    def test_reward_updates_and_protects_against_invalid_corrections(self):
        with self.assertRaisesRegex(LedgerError, "结束"):
            self.ledger.set_reward("s1", "p0", "10")
        self.ledger.import_games([game(), game(2)])
        self.ledger.set_reward("s1", "p0", "10.10")
        self.ledger.set_reward("s1", "p0", "20.20")
        self.ledger.set_reward("s1", "p0", "20.20")
        self.assertEqual(self.player("p0")["reward"], "20.20")
        self.assertEqual(len(self.ledger.report()["rewards"]), 1)
        with self.assertRaisesRegex(LedgerError, "实际参加"):
            self.ledger.set_reward("s1", "p10", "10")
        with self.assertRaisesRegex(LedgerError, "已有奖金"):
            self.ledger.import_games([game(2, "乙队")], replace=True)
        with self.assertRaisesRegex(LedgerError, "已有奖金"):
            self.ledger.delete_game("s1", 2)
        self.assertEqual(self.ledger.report()["series"][0]["winner"], "甲队")
        self.ledger.delete_reward("s1", "p0")
        self.ledger.delete_game("s1", 2)
        self.assertEqual(self.player("p0")["games"], 1)

    def test_screenshot_roundtrip_conflict_and_manual_correction_preserve_raw_values(self):
        data = {**game(), "screenshot": screenshot()}
        self.ledger.import_games([data])
        context = entry_context(self.ledger.report(), "s1")
        raw = context["games"][0]["screenshot"]
        self.assertEqual(raw["players"][0]["gold"], "26.27k")
        self.assertEqual(raw["players"][0]["name"], "选手0")
        self.assertNotIn("player_id", raw["players"][0])
        self.assertEqual(self.ledger.import_games(context["games"])["games"][0]["status"], "unchanged")
        changed = copy.deepcopy(data)
        changed["screenshot"]["players"][0]["damage"] = "63.1k"
        with self.assertRaisesRegex(LedgerError, "截图数据冲突"):
            self.ledger.import_games([changed])
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "replaced")
        corrected = game()
        corrected["players"][0]["kills"] = 9
        self.ledger.import_games([corrected], replace=True)
        self.assertEqual(entry_context(self.ledger.report(), "s1")["games"][0]["screenshot"]["players"][0]["damage"], "63.1k")
        self.ledger.delete_game("s1", 1)
        self.assertEqual(self.ledger.report()["screenshots"], [])

    def test_name_only_game_accepts_screenshot_accounts_and_keeps_them_on_manual_edit(self):
        named = game()
        for index, row in enumerate(named["players"]):
            row["name"] = f"选手{index}"
            row.pop("account")
        self.ledger.import_games([named])
        original_digest = self.ledger.db.execute("SELECT digest FROM games").fetchone()[0]
        detailed = {**game(), "screenshot": screenshot()}
        self.assertEqual(self.ledger.import_games([detailed], replace=True)["games"][0]["status"], "replaced")
        self.assertEqual(self.ledger.db.execute("SELECT digest FROM games").fetchone()[0], original_digest)
        context = entry_context(self.ledger.report(), "s1")
        self.assertEqual({p["account"] for p in context["games"][0]["players"]}, {f"Account{i}" for i in range(10)})
        before = self.ledger.report()
        self.assertEqual(self.ledger.import_games(context["games"])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.import_games([detailed], replace=True)["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.import_games([named], replace=True)["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), before)
        named["players"][0]["kills"] = 9
        self.assertEqual(self.ledger.import_games([named], replace=True)["games"][0]["status"], "replaced")
        corrected = self.ledger.report()
        self.assertEqual({p["account"] for p in corrected["games"]}, {f"Account{i}" for i in range(10)})
        self.assertEqual(corrected["screenshots"], before["screenshots"])
        self.assertEqual(self.player("p0")["kills"], 9)
        self.assertEqual(self.ledger.import_games(entry_context(corrected, "s1")["games"])["games"][0]["status"], "unchanged")

    def test_account_only_correction_is_explicit_idempotent_and_atomic(self):
        self.ledger.import_games([game()])
        self.ledger.import_players({"players": [{"name": "选手0", "accounts": ["NewAlias"]}]})
        changed = game()
        changed["players"][0]["account"] = "NewAlias"
        self.assertEqual(self.ledger.import_games([changed])["games"][0]["status"], "unchanged")
        before = self.ledger.report()
        with self.assertRaisesRegex(LedgerError, "连续"):
            self.ledger.import_games([changed, game(3)], replace=True)
        self.assertEqual(self.ledger.report(), before)
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "replaced")
        self.assertEqual(next(p["account"] for p in self.ledger.report()["games"] if p["player_id"] == "p0"), "NewAlias")
        self.assertEqual(self.ledger.import_games([changed], replace=True)["games"][0]["status"], "unchanged")
        self.assertEqual(self.player("p0")["games"], 1)

    def test_screenshot_aliases_roundtrip_without_changing_current_performance_account(self):
        detailed = {**game(), "screenshot": screenshot()}
        self.ledger.import_games([detailed])
        original_screenshots = self.ledger.report()["screenshots"]
        self.ledger.import_players({"players": [{"name": "选手0", "accounts": ["NewAlias"]}]})
        changed = game()
        changed["players"][0]["account"] = "NewAlias"
        self.ledger.import_games([changed], replace=True)
        before = self.ledger.report()
        context = entry_context(before, "s1")
        current = next(p for p in context["games"][0]["players"] if p["name"] == "选手0")
        raw = next(p for p in context["games"][0]["screenshot"]["players"] if p["name"] == "选手0")
        self.assertEqual((current["account"], raw["account"]), ("NewAlias", "Account0"))
        self.assertEqual(before["screenshots"], original_screenshots)
        self.assertEqual(self.ledger.import_games(context["games"])["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.import_games(context["games"], replace=True)["games"][0]["status"], "unchanged")
        self.assertEqual(self.ledger.report(), before)

    def test_corrected_participant_keeps_original_screenshot_as_read_only_context(self):
        self.ledger.import_games([{**game(), "screenshot": screenshot()}])
        original_screenshots = self.ledger.report()["screenshots"]
        corrected = game()
        corrected["players"][0]["account"] = "Account10"
        self.ledger.import_games([corrected], replace=True)
        before = self.ledger.report()
        self.assertEqual(before["screenshots"], original_screenshots)
        context = entry_context(before, "s1")
        current = context["games"][0]
        self.assertNotIn("screenshot", current)
        self.assertEqual(current["original_screenshot"], public_report(before)["screenshots"][0]["screenshot"])
        self.assertIn("选手10", {p["name"] for p in current["players"]})
        self.assertIn("选手0", {p["name"] for p in current["original_screenshot"]["players"]})
        for replace in (False, True):
            with self.subTest(replace=replace):
                result = self.ledger.import_games(context["games"], replace=replace)
                self.assertEqual(result["games"][0]["status"], "unchanged")
                self.assertEqual(self.ledger.report(), before)

    def test_screenshot_accounts_reject_unknown_nonparticipant_and_duplicate_person_alias(self):
        self.ledger.import_players({"players": [{"name": "选手0", "accounts": ["NewAlias"]}]})
        before = self.ledger.report()
        for index, account in ((0, "Unknown"), (0, "Account10"), (1, "NewAlias")):
            with self.subTest(index=index, account=account):
                invalid = {**game(2, "乙队"), "screenshot": screenshot()}
                invalid["screenshot"]["players"][index]["account"] = account
                with self.assertRaisesRegex(LedgerError, "逐一对应"):
                    self.ledger.import_games([{**game(), "screenshot": screenshot()}, invalid])
                self.assertEqual(self.ledger.report(), before)

    def test_screenshot_normalization_accepts_original_two_argument_call(self):
        accounts = {f"account{i}": f"p{i}" for i in range(10)}
        normalized = normalize_game(game(), {"id": "s1", "team_a": "甲队", "team_b": "乙队"}, accounts)
        raw = normalize_screenshot(screenshot(), normalized)
        self.assertEqual({p["player_id"] for p in raw["players"]}, {f"p{i}" for i in range(10)})

    def test_invalid_screenshot_rolls_back_entire_batch_and_correction(self):
        first = {**game(), "screenshot": screenshot()}
        second = {**game(2, "乙队"), "screenshot": screenshot()}
        second["screenshot"]["players"][0]["account"] = "unknown"
        with self.assertRaisesRegex(LedgerError, "逐一对应"):
            self.ledger.import_games([first, second])
        self.assertEqual((self.ledger.report()["games"], self.ledger.report()["screenshots"]), ([], []))
        self.ledger.import_games([first])
        changed = copy.deepcopy(first)
        changed["screenshot"]["duration_minutes"] = 39
        with self.assertRaisesRegex(LedgerError, "连续"):
            self.ledger.import_games([changed, game(3)], replace=True)
        self.assertEqual(self.ledger.report()["screenshots"][0]["screenshot"]["duration_minutes"], 38)
        for mutation in (lambda s: s.update(time="25:90"), lambda s: s.update(duration_minutes=True),
                         lambda s: s["players"][0].update(gold="NaN"),
                         lambda s: s["teams"]["甲队"].update(objectives=[1, 2])):
            data = copy.deepcopy(first)
            mutation(data["screenshot"])
            with self.subTest(data=data), self.assertRaises(LedgerError):
                self.ledger.import_games([data], replace=True)

    def test_public_report_uses_names_without_mutating_internal_keys(self):
        self.ledger.import_games([{**game(), "screenshot": screenshot()}, game(2)])
        self.ledger.set_reward("s1", "选手0", "20.00")
        original = self.ledger.report()
        public = public_report(original)
        self.assertNotIn("id", public["players"][0])
        self.assertNotIn("player_id", public["games"][0])
        self.assertNotIn("player_id", public["rewards"][0])
        self.assertNotIn("player_id", public["screenshots"][0]["screenshot"]["players"][0])
        self.assertEqual(public["screenshots"][0]["screenshot"]["players"][0]["name"], "选手0")
        self.assertEqual(original["players"][0]["id"], "p0")
        self.assertEqual(self.ledger.report(), original)

    def test_old_ledger_opens_without_rewriting_games_or_legacy_payment_history(self):
        self.ledger.import_games([game(), game(2)])
        self.ledger.set_reward("s1", "p0", "12.34")
        with self.ledger.db:
            self.ledger.db.execute("UPDATE rewards SET paid_cents=200 WHERE player_id='p0'")
            self.ledger.db.execute("DROP TABLE game_screenshots")
        self.ledger.close()
        self.ledger = Ledger(Path(self.directory.name) / "ledger.sqlite3")
        self.ledger.set_reward("s1", "p0", "20.20")
        self.assertEqual(self.ledger.db.execute("SELECT paid_cents FROM rewards WHERE player_id='p0'").fetchone()[0], 200)
        report = self.ledger.report()
        self.assertEqual((len(report["games"]), report["screenshots"], self.player("p0")["reward"]), (20, [], "20.20"))
        self.assertEqual(set(report["rewards"][0]), {"series_id", "player_id", "name", "amount"})

    def test_roster_conflict_rolls_back_and_registered_nonplayers_have_blank_rates(self):
        data = {"players": [{"id": "new", "name": "新选手", "accounts": ["Account0"]}]}
        with self.assertRaisesRegex(LedgerError, "另一人"):
            self.ledger.import_players(data)
        self.assertNotIn("new", [p["id"] for p in self.ledger.report()["players"]])
        self.assertIsNone(self.player("p10")["game_win_rate"])
        self.assertIsNone(self.player("p10")["series_win_rate"])

    def test_reward_validation_prevents_concurrent_game_deletion(self):
        self.ledger.import_games([game(), game(2)])
        other = Ledger(Path(self.directory.name) / "ledger.sqlite3")
        other.db.execute("PRAGMA busy_timeout=0")
        original_state = self.ledger._state
        attempts = []

        def try_deleting_after_validation(series_id):
            state = original_state(series_id)
            try:
                other.delete_game(series_id, 2)
            except sqlite3.OperationalError:
                attempts.append("blocked")
            else:
                attempts.append("deleted")
            return state

        try:
            with patch.object(self.ledger, "_state", side_effect=try_deleting_after_validation):
                self.ledger.set_reward("s1", "p0", "30.00")
            self.assertEqual(attempts, ["blocked"])
            with self.assertRaisesRegex(LedgerError, "已有奖金"):
                other.delete_game("s1", 2)
            self.assertEqual(other.report()["series"][0]["status"], "completed")
            self.ledger.delete_reward("s1", "p0")
            other.delete_game("s1", 2)
            with self.assertRaisesRegex(LedgerError, "结束"):
                self.ledger.set_reward("s1", "p0", "30.00")
            self.assertFalse(self.ledger.db.in_transaction)
        finally:
            other.close()

    def test_report_keeps_one_snapshot_during_concurrent_import(self):
        self.ledger.db.execute("PRAGMA journal_mode=WAL")
        self.ledger.import_games([game(), game(2, "乙队")])
        other = Ledger(Path(self.directory.name) / "ledger.sqlite3")
        imports = []

        def append_after_series_read(statement):
            if "SELECT p.*, g.winner, g.source, n.name" in statement:
                try:
                    other.import_games([game(3)])
                    imports.append("saved")
                except Exception as error:
                    imports.append(error)

        try:
            self.ledger.db.set_trace_callback(append_after_series_read)
            report = self.ledger.report()
            self.ledger.db.set_trace_callback(None)
            self.assertEqual(imports, ["saved"])
            self.assertEqual((report["series"][0]["games"], report["series"][0]["status"]), (2, "in_progress"))
            self.assertEqual((report["players"][0]["games"], report["players"][0]["completed_series"]), (2, 0))
            self.assertEqual(len(report["games"]), 20)
            self.assertEqual(self.ledger.report()["series"][0]["status"], "completed")
            self.assertFalse(self.ledger.db.in_transaction)
        finally:
            self.ledger.db.set_trace_callback(None)
            other.close()

    def test_money_is_exact_and_rejects_invalid_values(self):
        self.assertEqual(money_cents("0.29"), 29)
        for value in ("NaN", "Infinity", "-1", "0.001", "abc", True, "1e99999"):
            with self.subTest(value=value), self.assertRaises(LedgerError):
                money_cents(value)

    def test_report_queries_do_not_grow_with_roster_size(self):
        self.ledger.import_games([game()])

        def reads():
            statements = []
            self.ledger.db.set_trace_callback(statements.append)
            try:
                report = self.ledger.report()
            finally:
                self.ledger.db.set_trace_callback(None)
            return report, sum(statement.lstrip().startswith("SELECT") for statement in statements)

        before, count_before = reads()
        self.ledger.import_players({"players": [{"id": f"extra{i}", "name": f"新增{i}", "accounts": [f"alias{i}"]}
                                               for i in range(100)]})
        after, count_after = reads()
        self.assertEqual(count_before, count_after)
        self.assertEqual(len(after["players"]), len(before["players"]) + 100)
        self.assertEqual(after["games"], before["games"])

    def test_money_rejects_rounding_and_accepts_exact_trailing_zeros(self):
        for value in ("0.00999999999999999999999999999999",
                      "0.2900000000000000000000000000000000001", "1e-1000000"):
            with self.subTest(value=value), self.assertRaisesRegex(LedgerError, "两位小数"):
                money_cents(value)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(money_cents("123.4500000000000000000000000000000000"), 12345)
            self.assertEqual(money_cents("10000000000.00"), 1000000000000)
            self.assertEqual(money_cents("0e-1000000"), 0)


if __name__ == "__main__":
    unittest.main()
