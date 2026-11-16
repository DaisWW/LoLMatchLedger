import copy
import tempfile
import unittest
from pathlib import Path

from lol_match_ledger.ledger import Ledger
from lol_match_ledger.reports import public_report, series_date_labels
from lol_match_ledger.tencent.tables import tables
from test_ledger import game, roster


def player(name, reward="200.00", series_rate=0.5, game_rate=0.5, games=4, rating=None):
    return {"name": name, "game_ids": [], "reward": reward, "series": 2, "completed_series": 2,
            "series_wins": 1, "series_win_rate": series_rate,
            "games": games, "game_wins": 2, "game_win_rate": game_rate,
            "kills": 6, "deaths": 3, "assists": 8, "kda": 14 / 3,
            "avg_kills": 6 / games if games else None, "avg_deaths": 3 / games if games else None,
            "avg_assists": 8 / games if games else None, "avg_rating": rating,
            "winner_mvp": None, "loser_mvp": None, "mvp_rate": None,
            "common_positions": [], "position_games": 0, "unknown_position_games": games}


def report(players):
    return {"players": players, "series": [], "games": [], "rewards": []}


class TableViewTests(unittest.TestCase):
    def test_roster_shows_explicit_game_ids_without_historical_aliases_or_internal_keys(self):
        known = {**player("甲"), "id": "hidden-1", "accounts": ["历史截断…", "完整账号#12345", "另一个ID#67890"],
                 "game_ids": ["完整账号#12345", "另一个ID#67890"]}
        source = report([known, {**player("乙"), "accounts": ["旧简称"]}])
        original = copy.deepcopy(source)
        self.assertEqual(tables(source)["人员名单"], [["姓名", "游戏ID"], ["甲", "完整账号#12345\n另一个ID#67890"], ["乙", ""]])
        self.assertEqual(source, original)

    def test_personal_statistics_put_series_first_and_drop_completed_count(self):
        source = report([player("甲")])
        original = copy.deepcopy(source)
        rows = tables(source)["个人统计"]
        self.assertEqual(rows[0], ["姓名", "奖金(元)", "参赛场次", "系列赛胜场", "系列赛胜率(%)",
                                   "出场局数", "小局胜场", "小局胜率(%)", "击杀", "死亡", "助攻", "累计KDA",
                                   "场均击杀", "场均死亡", "场均助攻", "场均评分", "胜方MVP(次)", "败方MVP(次)", "场均MVP(%)",
                                   "常用3个位置出场比例"])
        self.assertEqual(rows[1], ["甲", 200.0, 2, 1, 50.0, 4, 2, 50.0, 6, 3, 8, 4.67, 1.5, 0.75, 2.0, "", "", "", "",
                                   "待确认 4/4局（100.00%）"])
        self.assertEqual(source, original)

    def test_averages_and_mvp_keep_unknown_blank_and_zero_numeric(self):
        known = player("甲")
        known.update(avg_kills=8 / 3, avg_deaths=0, avg_assists=10 / 3, avg_rating=11.2345,
                     winner_mvp=2, loser_mvp=0, mvp_rate=2 / 3)
        unknown = player("乙", games=0)
        source = report([known, unknown])
        original = copy.deepcopy(source)
        indexed = {row[0]: row[12:19] for row in tables(source)["个人统计"][1:]}
        self.assertEqual(indexed["甲"], [2.67, 0, 3.33, 11.23, 2, 0, 66.67])
        self.assertEqual(indexed["乙"], [""] * 7)
        self.assertEqual(source, original)

    def test_common_positions_show_all_appearance_denominator_and_unknown_count(self):
        known = player("甲")
        known.update(common_positions=[{"position": "上单", "games": 2, "rate": 0.5},
                                       {"position": "中单", "games": 1, "rate": 0.25}],
                     position_games=3, unknown_position_games=1)
        source = report([known, player("乙", games=0)])
        original = copy.deepcopy(source)
        indexed = {row[0]: row[-1] for row in tables(source)["个人统计"][1:]}
        self.assertEqual(indexed["甲"], "上单 50.00%（2/4局）\n中单 25.00%（1/4局）\n待确认 1/4局（25.00%）")
        self.assertEqual(indexed["乙"], "")
        self.assertEqual(source, original)

    def test_rank_uses_reward_then_average_rating_before_display_rounding(self):
        source = report([
            player("低分高奖金", reward="1000", series_rate=1, game_rate=1, games=30, rating=8),
            player("高分低奖金", reward="99.99", series_rate=0, game_rate=0, games=1, rating=20),
            player("相近评分", reward="200.0", series_rate=1, game_rate=1, games=20, rating=12.341),
            player("同奖金高评分", rating=12.344),
            player("中间评分", rating=10),
        ])
        original = copy.deepcopy(source)
        expected = ["低分高奖金", "同奖金高评分", "相近评分", "中间评分", "高分低奖金"]
        self.assertEqual([row[0] for row in tables(source)["个人统计"][1:]], expected)
        self.assertEqual(source, original)
        source["players"].reverse()
        self.assertEqual([row[0] for row in tables(source)["个人统计"][1:]], expected)

    def test_equal_rewards_and_ratings_keep_input_order(self):
        source = report([
            player("B", reward="0", series_rate=0, game_rate=0, games=1, rating=10),
            player("A", reward="0.00", series_rate=1, game_rate=1, games=30, rating=10),
        ])
        self.assertEqual([row[0] for row in tables(source)["个人统计"][1:]], ["B", "A"])
        source["players"].reverse()
        self.assertEqual([row[0] for row in tables(source)["个人统计"][1:]], ["A", "B"])

    def test_missing_ratings_sort_after_zero_within_equal_rewards_and_remain_blank(self):
        source = report([
            player("无评分高奖金", reward="1000", series_rate=None, game_rate=None, games=0),
            player("零分", series_rate=0, game_rate=0, rating=0),
            player("正评分", rating=1),
            player("无评分", series_rate=1, game_rate=1),
        ])
        source["players"][0]["kda"] = None
        rows = tables(source)["个人统计"][1:]
        self.assertEqual([row[0] for row in rows], ["无评分高奖金", "正评分", "零分", "无评分"])
        self.assertEqual((rows[0][4], rows[0][7], rows[0][11], rows[0][15]), ("", "", "", ""))
        self.assertEqual((rows[2][4], rows[2][7], rows[2][15]), (0, 0, 0))

    def test_series_rosters_include_substitutes_and_winners_follow_fixed_ab_mapping(self):
        with tempfile.TemporaryDirectory() as directory, Ledger(Path(directory) / "ledger.sqlite3") as ledger:
            ledger.import_players(roster())
            ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})
            ledger.add_series({"id": "s2", "date": "2026-10-13", "format": "BO3", "teams": ["乙队", "甲队"]})
            ledger.add_series({"id": "s3", "date": "2026-10-14", "format": "BO3", "teams": ["乙队", "甲队"]})
            second = game(2, "乙队")
            second["players"][0]["account"] = "Account10"
            ledger.import_games([game(), second, game(3), game(1, series_id="s2"), game(2, series_id="s2"),
                                 game(1, series_id="s3")])
            ledger.set_reward("s1", "p0", "500")
            ledger.set_reward("s1", "p10", "500")
            ledger.set_reward("s2", "p0", "0")
            ledger.set_reward("s2", "p1", "12.34")
            internal = ledger.report()
            original = copy.deepcopy(internal)
            content = tables(internal)
            self.assertEqual(content, tables(public_report(internal)))
            self.assertEqual(internal, original)
        rows = content["比赛记录"]
        self.assertEqual(rows[0], ["日期", "赛制", "A队队员", "B队队员", "A胜局", "B胜局", "胜方", "每人奖金(元)"])
        indexed = {row[0]: row for row in rows[1:]}
        self.assertEqual(indexed["2026-10-12"][2], "、".join(sorted(f"选手{i}" for i in [0, 1, 2, 3, 4, 10])))
        self.assertEqual(indexed["2026-10-12"][3], "、".join(sorted(f"选手{i}" for i in range(5, 10))))
        self.assertEqual(indexed["2026-10-12"][4:], [2, 1, "A队", 500.0])
        self.assertEqual(indexed["2026-10-13"][2], indexed["2026-10-12"][3])
        self.assertEqual(indexed["2026-10-13"][3], "、".join(sorted(f"选手{i}" for i in range(5))))
        self.assertEqual(indexed["2026-10-13"][4:], [0, 2, "B队", "选手0：0.00\n选手1：12.34"])
        self.assertEqual(indexed["2026-10-14"][4:], [0, 1, "", ""])

    def test_screenshots_form_one_row_per_series_without_merging_same_day_matches(self):
        with tempfile.TemporaryDirectory() as directory, Ledger(Path(directory) / "ledger.sqlite3") as ledger:
            ledger.import_players(roster())
            for sid, date, mode in (("2026-10-10", "2026-10-10", "BO3"), ("early", "2026-10-12", "BO3"),
                                    ("late", "2026-10-12", "BO5"), ("empty", "2026-10-13", "BO5")):
                ledger.add_series({"id": sid, "date": date, "format": mode, "teams": ["甲队", "乙队"]})
            entries = []
            for sid, wins in (("2026-10-10", ["甲队", "甲队"]), ("early", ["甲队"]),
                              ("late", ["甲队", "乙队", "甲队", "乙队", "甲队"])):
                for number, winner in enumerate(wins, 1):
                    source = "人工录入" if sid == "early" else f"{sid}-{number}.png"
                    entries.append({**game(number, winner, series_id=sid), "source": source})
            ledger.import_games(entries)
            raw = ledger.report()
            original = copy.deepcopy(raw)
            content = tables(raw)
            public = public_report(raw)
            self.assertEqual(content, tables(public))
            self.assertEqual(raw, original)
        self.assertEqual(content["小局明细"], [
            ["日期", "第1局", "第2局", "第3局", "第4局", "第5局"],
            ["2026-10-12\n第2场", *[{"image": f"late-{number}.png"} for number in range(1, 6)]],
            ["2026-10-12\n第1场", "未提供原图", "", "", "", ""],
            ["2026-10-10", {"image": "2026-10-10-1.png"}, {"image": "2026-10-10-2.png"}, "", "", ""],
        ])
        self.assertEqual([row[0] for row in content["比赛记录"][1:]],
                         ["2026-10-13", "2026-10-12\n第2场", "2026-10-12\n第1场", "2026-10-10"])
        self.assertEqual(public["series_labels"], {"2026-10-10": "2026-10-10", "early": "2026-10-12\n第1场",
                                                   "late": "2026-10-12\n第2场", "empty": "2026-10-13"})

    def test_date_based_ids_show_match_numbers_without_repeating_the_date(self):
        source = [{"id": "2026-10-16-2", "played_on": "2026-10-16"},
                  {"id": "2026-10-15", "played_on": "2026-10-15"},
                  {"id": "2026-10-16", "played_on": "2026-10-16"}]
        original = copy.deepcopy(source)
        self.assertEqual(series_date_labels(source), {
            "2026-10-15": "2026-10-15",
            "2026-10-16": "2026-10-16\n第1场",
            "2026-10-16-2": "2026-10-16\n第2场",
        })
        self.assertEqual(source, original)

    def test_series_rewards_recalculate_amount_changes_and_distinguish_zero_from_unregistered(self):
        with tempfile.TemporaryDirectory() as directory, Ledger(Path(directory) / "ledger.sqlite3") as ledger:
            ledger.import_players(roster())
            ledger.add_series({"id": "s1", "date": "2026-10-12", "format": "BO3", "teams": ["甲队", "乙队"]})
            ledger.import_games([game(), game(2)])
            self.assertEqual(tables(ledger.report())["比赛记录"][1][-1], "")
            for amount in ("0", "12.34", "200"):
                ledger.set_reward("s1", "p0", amount)
                report = ledger.report()
                self.assertEqual(tables(report)["比赛记录"][1][-1], float(amount))
                self.assertEqual(public_report(report)["series_rewards"], {"s1": float(amount)})
            ledger.delete_reward("s1", "p0")
            self.assertEqual(tables(ledger.report())["比赛记录"][1][-1], "")
            self.assertEqual(public_report(ledger.report())["series_rewards"], {})


if __name__ == "__main__":
    unittest.main()
