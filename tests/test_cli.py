import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_tencent_images import PNG


ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Path(self.directory.name) / "ledger.sqlite3"

    def tearDown(self):
        self.directory.cleanup()

    def run_cli(self, *arguments, expected=0, cwd=ROOT):
        process = subprocess.run([sys.executable, "-m", "lol_match_ledger", "--db", str(self.db),
                                  "--credentials", str(Path(self.directory.name) / "missing.json"), *arguments],
                                 cwd=cwd, env={**os.environ, "PYTHONPATH": str(ROOT)},
                                 capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(process.returncode, expected, process.stdout + process.stderr)
        return json.loads(process.stdout if expected == 0 else process.stderr)

    def test_complete_demo_duplicate_and_missing_authorization(self):
        self.run_cli("players", "examples/players.json")
        self.run_cli("series", "examples/series.json")
        self.run_cli("import", "examples/games.json")
        self.run_cli("reward", "demo-bo3", "小王", "30.00")
        repeat = self.run_cli("import", "examples/games.json")
        self.assertTrue(all(g["status"] == "unchanged" for g in repeat["games"]))
        result = self.run_cli("report", "--summary")
        player = next(p for p in result["players"] if p["name"] == "小王")
        self.assertNotIn("id", player)
        self.assertEqual((player["games"], player["kda"], player["reward"]), (3, 5, "30.00"))
        preview = self.run_cli("sync-preview")
        self.assertEqual(len(preview["tables"]["小局明细"]), 2)
        failed = self.run_cli("import", "examples/games.json", "--sync", expected=1)
        self.assertTrue(failed["local_saved"])
        self.assertFalse(failed["synced"])
        self.assertEqual(failed["retry_args"][3:5], ["--db", str(self.db)])
        self.assertEqual(failed["retry_args"][-1], "sync")
        self.assertIn("腾讯授权", failed["error"])
        self.assertEqual(self.run_cli("report", "--summary")["series"][0]["winner"], "甲队")

    def test_invalid_input_returns_json_without_traceback(self):
        file = Path(self.directory.name) / "invalid.json"
        file.write_text('{"players": [null]}', encoding="utf-8")
        self.assertIn("JSON 对象", self.run_cli("players", str(file), expected=1)["error"])

    def test_entry_cli_previews_and_imports_one_reusable_document(self):
        directory = Path(self.directory.name)
        self.run_cli("players", str(ROOT / "examples/players.json"), cwd=directory)
        source = directory / "original.png"
        source.write_bytes(PNG)
        document = json.loads((ROOT / "examples/entry.json").read_text(encoding="utf-8"))
        for game in document["games"]:
            game["source"] = str(source)
        path = directory / "entry.json"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        before = self.db.read_bytes()
        preview = self.run_cli("entry", str(path), "--dry-run", cwd=directory)
        self.assertFalse(preview["local_saved"])
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse((directory / "screenshots").exists())
        result = self.run_cli("entry", str(path), cwd=directory)
        self.assertTrue(result["local_saved"])
        self.assertEqual((result["series"]["score_a"], result["series"]["score_b"]), (2, 1))
        self.assertEqual(len(result["rewards"]), 5)
        repeat = self.run_cli("entry", str(path), cwd=directory)
        self.assertTrue(all(g["status"] == "unchanged" for g in repeat["games"]))
        self.assertIn("不能", self.run_cli("entry", str(path), "--dry-run", "--sync", expected=1, cwd=directory)["error"])
        path.write_text("[]", encoding="utf-8")
        self.assertIn("JSON 对象", self.run_cli("entry", str(path), expected=1, cwd=directory)["error"])

    def test_positions_only_cli_patches_existing_games_and_preserves_local_data_on_sync_failure(self):
        self.run_cli("players", "examples/players.json")
        self.run_cli("series", "examples/series.json")
        self.run_cli("import", "examples/games.json")
        path = Path(self.directory.name) / "positions.json"
        data = {"series_id": "demo-bo3", "game_number": 1, "players": [{"name": "小王", "position": "中单"}]}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.run_cli("positions", str(path))
        self.assertEqual(self.run_cli("positions", str(path))["games"][0]["status"], "unchanged")
        data["players"][0]["position"] = "辅助"
        path.write_text(json.dumps([data], ensure_ascii=False), encoding="utf-8")
        self.assertIn("位置冲突", self.run_cli("positions", str(path), expected=1)["error"])
        failed = self.run_cli("positions", str(path), "--replace", "--sync", expected=1)
        self.assertTrue(failed["local_saved"])
        self.assertEqual(failed["retry_args"][-1], "sync")
        report = self.run_cli("report")
        self.assertEqual(next(p for p in report["games"] if p["name"] == "小王" and p["game_number"] == 1)["position"], "辅助")
        player = next(p for p in report["players"] if p["name"] == "小王")
        self.assertEqual(player["common_positions"], [{"position": "辅助", "games": 1, "rate": 1 / 3}])
        self.assertEqual(player["unknown_position_games"], 2)
        self.assertEqual(len(report["games"]), 30)

    def test_context_returns_complete_reusable_inputs_for_ai(self):
        self.run_cli("players", "examples/players.json")
        self.run_cli("series", "examples/series.json")
        before = self.run_cli("context", "--series", "demo-bo3")
        self.assertEqual((before["next_game"], before["games"]), (1, []))
        self.assertEqual(set(before["players"][0]), {"name", "accounts", "game_ids"})
        self.run_cli("import", "examples/games.json")
        context = self.run_cli("context", "--series", "demo-bo3")
        self.assertIsNone(context["next_game"])
        self.assertEqual([len(game["players"]) for game in context["games"]], [10, 10, 10])
        path = Path(self.directory.name) / "roundtrip.json"
        path.write_text(json.dumps(context["games"], ensure_ascii=False), encoding="utf-8")
        self.assertTrue(all(game["status"] == "unchanged" for game in self.run_cli("import", str(path))["games"]))
        self.assertIn("不存在", self.run_cli("context", "--series", "missing", expected=1)["error"])

    def test_name_only_context_can_be_reimported_and_reward_removed_by_name(self):
        self.run_cli("players", "examples/players.json")
        self.run_cli("series", "examples/series.json")
        self.run_cli("import", "examples/games.json")
        context = self.run_cli("context", "--series", "demo-bo3")
        for game in context["games"]:
            for player in game["players"]:
                player.pop("account")
        path = Path(self.directory.name) / "names.json"
        path.write_text(json.dumps(context["games"],ensure_ascii=False),encoding="utf-8")
        self.assertTrue(all(g["status"]=="unchanged" for g in self.run_cli("import",str(path))["games"]))
        self.run_cli("reward","demo-bo3","小王","30.00")
        self.run_cli("delete-reward","demo-bo3","小王")
        self.assertEqual(self.run_cli("report")["rewards"],[])

    def test_configuration_and_argument_errors_return_json(self):
        config = Path(self.directory.name) / "config.toml"
        config.write_text('[web]\nport=8766\n', encoding="utf-8")
        self.assertTrue(self.run_cli("--config", str(config), "init")["initialized"])
        self.assertTrue(self.db.exists())
        config.write_text('[web]\nport="invalid"\n', encoding="utf-8")
        self.assertIn("web.port", self.run_cli("--config", str(config), "init", expected=1)["error"])
        self.assertFalse(self.run_cli("delete-game", "s1", "not-a-number", expected=1)["ok"])
        self.assertIn("--paid", self.run_cli("reward", "s1", "p0", "30", "--paid", "10", expected=1)["error"])


if __name__ == "__main__":
    unittest.main()
