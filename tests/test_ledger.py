import tempfile
import unittest
from pathlib import Path

from lol_match_ledger.ledger import Ledger, LedgerError, money_cents


def roster():
    return {"players": [{"id": f"p{i}", "name": f"选手{i}", "accounts": [f"Account{i}"]} for i in range(11)]}


def game(number=1, winner="甲队", series_id="s1"):
    return {"series_id": series_id, "game_number": number, "winner": winner, "source": f"局{number}.png",
            "players": [{"account": f"Account{i}", "team": "甲队" if i < 5 else "乙队", "champion": "盖伦",
                         "kills": 8 if i == 0 else 1, "deaths": 0 if i == 0 else 2, "assists": 4} for i in range(10)]}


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
        self.ledger.set_reward("s1", "p0", "12.34", "2.01")
        player = self.player("p0")
        self.assertEqual((player["games"], player["series"], player["completed_series"]), (2, 1, 1))
        self.assertEqual(player["game_win_rate"], 1)
        self.assertEqual(player["series_win_rate"], 1)
        self.assertIsNone(player["kda"])
        self.assertEqual((player["reward"], player["paid"], player["unpaid"]), ("12.34", "2.01", "10.33"))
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

    def test_kda_uses_totals_instead_of_average_of_each_game(self):
        first, second = game(), game(2)
        first["players"][0].update(kills=9, deaths=1, assists=1)
        second["players"][0].update(kills=0, deaths=9, assists=0)
        self.ledger.import_games([first, second])
        self.assertEqual(self.player("p0")["kda"], 1)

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
        self.ledger.set_reward("s1", "p0", "20.20", "5.05")
        self.assertEqual(self.player("p0")["reward"], "20.20")
        with self.assertRaisesRegex(LedgerError, "实际参加"):
            self.ledger.set_reward("s1", "p10", "10")
        with self.assertRaisesRegex(LedgerError, "超过"):
            self.ledger.set_reward("s1", "p0", "1", "2")
        with self.assertRaisesRegex(LedgerError, "已有奖金"):
            self.ledger.import_games([game(2, "乙队")], replace=True)
        with self.assertRaisesRegex(LedgerError, "已有奖金"):
            self.ledger.delete_game("s1", 2)
        self.assertEqual(self.ledger.report()["series"][0]["winner"], "甲队")
        self.ledger.delete_reward("s1", "p0")
        self.ledger.delete_game("s1", 2)
        self.assertEqual(self.player("p0")["games"], 1)

    def test_roster_conflict_rolls_back_and_registered_nonplayers_have_blank_rates(self):
        data = {"players": [{"id": "new", "name": "新选手", "accounts": ["Account0"]}]}
        with self.assertRaisesRegex(LedgerError, "另一人"):
            self.ledger.import_players(data)
        self.assertNotIn("new", [p["id"] for p in self.ledger.report()["players"]])
        self.assertIsNone(self.player("p10")["game_win_rate"])
        self.assertIsNone(self.player("p10")["series_win_rate"])

    def test_money_is_exact_and_rejects_invalid_values(self):
        self.assertEqual(money_cents("0.29"), 29)
        for value in ("NaN", "Infinity", "-1", "0.001", "abc", True, "1e99999"):
            with self.subTest(value=value), self.assertRaises(LedgerError):
                money_cents(value)


if __name__ == "__main__":
    unittest.main()
