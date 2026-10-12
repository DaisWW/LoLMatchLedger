import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lol_match_ledger.ledger import Ledger, LedgerError
from lol_match_ledger.ui import create_server


ROOT = Path(__file__).resolve().parents[1]


class UiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        path = Path(self.directory.name)
        self.args = SimpleNamespace(db=path / "ledger.sqlite3", credentials=path / "missing.json",
                                    target=path / "target.json", port=0)
        self.server = create_server(self.args)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        with urllib.request.urlopen(self.url + "/", timeout=5) as response:
            self.page = response.read().decode("utf-8")
        self.token = re.search(r'const TOKEN = "([^"]+)";', self.page)[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.directory.cleanup()

    def request(self, action, document=None, expected=200, headers=None):
        request = urllib.request.Request(self.url + "/api/" + action,
                                         data=None if document is None else json.dumps(document).encode("utf-8"),
                                         headers={"Content-Type": "application/json", "X-Ledger-Token": self.token,
                                                  **(headers or {})})
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, expected)
            return json.loads(response.read().decode("utf-8"))

    def demo(self, name):
        return json.loads((ROOT / "examples" / (name + ".json")).read_text(encoding="utf-8"))

    def seed(self):
        self.request("players", self.demo("players"))
        self.request("series", self.demo("series"))

    def test_human_entry_shares_ledger_with_cli_and_can_correct_and_set_rewards(self):
        self.seed()
        games = self.demo("games")
        result = self.request("import", {"games": games})
        self.assertEqual(result["series"][0]["winner"], "甲队")
        reward = {"series_id": "demo-bo3", "player_id": "p01", "amount": "30.00", "paid": "10.00"}
        self.request("reward", reward)
        ledger = Ledger(self.args.db)
        try:
            ledger.import_players({"players": [{"id": "p01", "name": "小王", "accounts": ["新的账号"]}]})
            player = next(p for p in ledger.report()["players"] if p["id"] == "p01")
            self.assertEqual((player["games"], player["kda"], player["unpaid"]), (3, 5, "20.00"))
        finally:
            ledger.close()
        self.assertIn("新的账号", self.request("state")["report"]["players"][0]["accounts"])
        self.assertTrue(all(g["status"] == "unchanged" for g in self.request("import", {"games": games})["games"]))
        changed = games[0]
        changed["players"][0]["kills"] += 1
        self.assertIn("冲突", self.request("import", {"games": [changed]}, expected=400)["error"])
        result = self.request("import", {"games": [changed], "replace": True})
        self.assertEqual(result["games"][0]["status"], "replaced")
        self.assertIn("已有奖金", self.request("delete-game", {"series_id": "demo-bo3", "game_number": 3}, expected=400)["error"])
        self.request("delete-reward", reward)
        self.request("delete-game", {"series_id": "demo-bo3", "game_number": 3})
        self.assertEqual(self.request("state")["report"]["series"][0]["status"], "in_progress")

    def test_rejects_missing_numbers_and_rolls_back_batch(self):
        self.seed()
        games = self.demo("games")
        games[1]["players"][0]["deaths"] = None
        self.assertIn("整数", self.request("import", {"games": games}, expected=400)["error"])
        self.assertEqual(self.request("state")["report"]["games"], [])
        self.assertIn("布尔", self.request("import", {"games": games, "replace": "false"}, expected=400)["error"])

    def test_missing_tencent_authorization_and_sync_failure_preserve_saved_data(self):
        self.seed()
        self.request("import", {"games": self.demo("games")})
        self.assertFalse(self.request("state")["tencent"]["configured"])
        result = self.request("sync", {}, expected=400)
        self.assertIn("腾讯授权", result["error"])
        with patch("lol_match_ledger.ui.publish", side_effect=LedgerError("网络中断")):
            self.assertEqual(self.request("sync", {}, expected=400)["error"], "网络中断")
        self.assertEqual(len(self.request("state")["report"]["games"]), 30)
        with patch("lol_match_ledger.ui.publish", return_value={"synced": True}) as publish:
            self.assertTrue(self.request("sync", {})["synced"])
            self.assertEqual(publish.call_args.args[0], self.args)

    def test_loopback_access_requires_page_token_and_same_origin(self):
        self.assertIn("人员登记", self.page)
        self.assertIn("录入小局", self.page)
        self.assertNotIn("__LEDGER_TOKEN__", self.page)
        self.request("state", headers={"X-Ledger-Token": ""}, expected=403)
        self.request("players", self.demo("players"), headers={"Origin": "https://example.com"}, expected=403)
        self.request("state", headers={"Host": "example.com"}, expected=403)
        self.assertEqual(self.request("state")["report"]["players"], [])
        self.request("players", self.demo("players"), headers={"Origin": self.url})
        self.request("unknown", {}, expected=404)


if __name__ == "__main__":
    unittest.main()
