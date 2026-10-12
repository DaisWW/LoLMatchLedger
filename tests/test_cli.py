import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Path(self.directory.name) / "ledger.sqlite3"

    def tearDown(self):
        self.directory.cleanup()

    def run_cli(self, *arguments, expected=0):
        process = subprocess.run([sys.executable, "-m", "lol_match_ledger", "--db", str(self.db),
                                  "--credentials", str(Path(self.directory.name) / "missing.json"), *arguments],
                                 cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(process.returncode, expected, process.stdout + process.stderr)
        return json.loads(process.stdout if expected == 0 else process.stderr)

    def test_complete_demo_duplicate_and_missing_authorization(self):
        self.run_cli("players", "examples/players.json")
        self.run_cli("series", "examples/series.json")
        self.run_cli("import", "examples/games.json")
        self.run_cli("reward", "demo-bo3", "p01", "30.00", "--paid", "10.00")
        repeat = self.run_cli("import", "examples/games.json")
        self.assertTrue(all(g["status"] == "unchanged" for g in repeat["games"]))
        result = self.run_cli("report", "--summary")
        player = next(p for p in result["players"] if p["id"] == "p01")
        self.assertEqual((player["games"], player["kda"], player["unpaid"]), (3, 5, "20.00"))
        preview = self.run_cli("sync-preview")
        self.assertEqual(len(preview["tables"]["小局明细"]), 31)
        failed = self.run_cli("import", "examples/games.json", "--sync", expected=1)
        self.assertTrue(failed["local_saved"])
        self.assertFalse(failed["synced"])
        self.assertIn("腾讯授权", failed["error"])
        self.assertEqual(self.run_cli("report", "--summary")["series"][0]["winner"], "甲队")

    def test_invalid_input_returns_json_without_traceback(self):
        file = Path(self.directory.name) / "invalid.json"
        file.write_text('{"players": [null]}', encoding="utf-8")
        self.assertIn("JSON 对象", self.run_cli("players", str(file), expected=1)["error"])


if __name__ == "__main__":
    unittest.main()
