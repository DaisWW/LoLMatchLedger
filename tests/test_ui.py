import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.app import Application
from lol_match_ledger.config import Settings
from lol_match_ledger.errors import LedgerError
from lol_match_ledger.ledger import Ledger
from lol_match_ledger.web.server import create_server


ROOT = Path(__file__).resolve().parents[1]


class UiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        path = Path(self.directory.name)
        self.args = Settings(db=path / "ledger.sqlite3", credentials=path / "missing.json",
                             target=path / "target.json", port=0)
        self.server = create_server(self.args)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        with urllib.request.urlopen(self.url + "/", timeout=5) as response:
            self.page = response.read().decode("utf-8")
        self.token = re.search(r'<meta id="ledger-token" name="ledger-token" content="([^"]+)"', self.page)[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.directory.cleanup()

    def request(self, action, document=None, expected=200, headers=None, guarded=True):
        if guarded and document is not None and action in ("import", "delete-game", "reward", "delete-reward"):
            state = self.request("state")
            document = dict(document)
            if action == "import":
                document["games"] = [{"expected_revision": state["game_revisions"][g["series_id"]][str(g["game_number"])], **g}
                                     for g in document["games"]]
            elif action == "delete-game":
                document.setdefault("expected_revision", state["game_revisions"][document["series_id"]][str(document["game_number"])])
            elif "player_id" not in document:
                document.update(player_id=state["player_refs"][document["name"]], previous_name=document["name"])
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
        reward = {"series_id": "demo-bo3", "name": "小王", "amount": "30.00"}
        self.assertIn("paid", self.request("reward", {**reward, "paid": "10.00"}, expected=400)["error"])
        self.request("reward", reward)
        self.assertEqual(self.request("state")["report"]["series_rewards"], {"demo-bo3": 30.0})
        ledger = Ledger(self.args.db)
        try:
            ledger.import_players({"players": [{"name": "小王", "accounts": ["新的账号"]}]})
            player = next(p for p in ledger.report()["players"] if p["name"] == "小王")
            self.assertEqual((player["games"], player["kda"], player["reward"]), (3, 5, "30.00"))
        finally:
            ledger.close()
        player = next(p for p in self.request("state")["report"]["players"] if p["name"] == "小王")
        self.assertNotIn("id", player)
        self.assertIn("新的账号", player["accounts"])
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

    def test_name_only_human_entry_needs_no_id_or_game_account(self):
        people = self.demo("players")["players"]
        self.request("players", {"players":[{"name":p["name"]} for p in people]})
        self.request("series", self.demo("series"))
        names = {a:p["name"] for p in people for a in p["accounts"]}
        games = self.demo("games")
        for game in games:
            for row in game["players"]:
                row["name"] = names[row.pop("account")]
        self.request("import", {"games":games})
        result = self.request("reward", {"series_id":"demo-bo3","name":"小王","amount":"30.00"})
        self.assertEqual(result["name"],"小王")
        self.assertNotIn("player_id",result)
        self.assertIn("选填",self.page)

    def test_state_returns_edit_references_separately_and_rejects_cached_rename(self):
        self.request("players", {"players": [{"id": "new", "name": "new", "accounts": ["Original"]}]})
        loaded = self.request("state")
        self.assertEqual(loaded["player_refs"], {"new": "new"})
        self.assertNotIn("id", loaded["report"]["players"][0])
        cached = {"id": loaded["player_refs"]["new"], "previous_name": "new", "name": "草稿姓名",
                  "accounts": ["Draft"]}
        with Ledger(self.args.db) as ledger:
            ledger.import_players({"players": [{"id": "new", "previous_name": "new", "name": "已改名"},
                                               {"id": "other", "name": "new"}]})
        self.assertIn("已变化", self.request("players", {"players": [cached]}, expected=400)["error"])
        current = self.request("state")
        self.assertEqual(current["player_refs"], {"已改名": "new", "new": "other"})
        names = {p["name"]: p for p in current["report"]["players"]}
        self.assertEqual(names["已改名"]["accounts"], ["Original"])
        self.assertEqual(names["new"]["accounts"], [])
        app = Application(self.args)
        self.assertNotIn("player_refs", app.execute("report"))
        self.assertNotIn("player_refs", app.execute("context"))
        self.request("players", {"players": [{**cached, "previous_name": "已改名"}]})
        self.assertEqual(self.request("state")["player_refs"], {"草稿姓名": "new", "new": "other"})

    def test_missing_tencent_authorization_and_sync_failure_preserve_saved_data(self):
        self.seed()
        self.request("import", {"games": self.demo("games")})
        self.assertFalse(self.request("state")["tencent"]["configured"])
        result = self.request("sync", {}, expected=400)
        self.assertIn("腾讯授权", result["error"])
        with patch("lol_match_ledger.app.Application._publish", side_effect=LedgerError("网络中断")):
            self.assertEqual(self.request("sync", {}, expected=400)["error"], "网络中断")
        self.assertEqual(len(self.request("state")["report"]["games"]), 30)
        with patch("lol_match_ledger.app.Application._publish", return_value={"synced": True}) as publish:
            self.assertTrue(self.request("sync", {})["synced"])
            publish.assert_called_once()

    def test_web_requires_loaded_game_version_and_stable_reward_identity(self):
        self.seed()
        games = self.demo("games")
        self.assertIn("expected_revision", self.request("import", {"games": games}, expected=400, guarded=False)["error"])
        self.request("import", {"games": games})
        loaded = self.request("state")
        cached = {**games[0], "expected_revision": loaded["game_revisions"]["demo-bo3"]["1"]}
        changed = self.demo("games")[0]
        changed["players"][0]["kills"] += 10
        Application(self.args).execute("import", {"games": [changed], "replace": True})
        self.assertIn("已变化", self.request("import", {"games": [cached], "replace": True}, expected=400)["error"])
        deletion = {"series_id": "demo-bo3", "game_number": 1, "expected_revision": cached["expected_revision"]}
        self.assertIn("已变化", self.request("delete-game", deletion, expected=400)["error"])
        self.assertIn("expected_revision", self.request("delete-game", deletion | {"expected_revision": None}, expected=400)["error"])
        reward = {"series_id": "demo-bo3", "name": "小王", "amount": "30"}
        for action in ("reward", "delete-reward"):
            self.assertIn("人员引用", self.request(action, reward, expected=400, guarded=False)["error"])

    def test_external_assets_and_content_security_policy(self):
        self.assertIn('src="/static/app.js"', self.page)
        self.assertIn(f'nonce="{self.token}"', self.page)
        self.assertNotIn("<style>", self.page)
        for path, content_type in (("app.js", "text/javascript"), ("styles.css", "text/css")):
            with urllib.request.urlopen(self.url + "/static/" + path, timeout=5) as response:
                self.assertEqual(response.headers.get_content_type(), content_type)
                self.assertIn(f"script-src 'nonce-{self.token}'", response.headers["Content-Security-Policy"])
                self.assertIn("style-src 'self'", response.headers["Content-Security-Policy"])
                self.assertTrue(response.read())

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
