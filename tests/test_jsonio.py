import tempfile
import unittest
from pathlib import Path

from lol_match_ledger.errors import LedgerError
from lol_match_ledger.jsonio import load_json, save_json


class JsonFileTests(unittest.TestCase):
    def test_utf8_bom_and_atomic_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"name":"选手"}', encoding="utf-8-sig")
            self.assertEqual(load_json(path), {"name": "选手"})
            save_json(path, {"name": "新名字"})
            self.assertEqual(load_json(path), {"name": "新名字"})
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_failed_serialization_preserves_previous_file_and_removes_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            save_json(path, {"complete": True})
            with self.assertRaises(TypeError):
                save_json(path, {"unsupported": object()})
            self.assertEqual(load_json(path), {"complete": True})
            self.assertEqual(list(path.parent.iterdir()), [path])
            path.write_text("bad json", encoding="utf-8")
            with self.assertRaises(LedgerError):
                load_json(path)


if __name__ == "__main__":
    unittest.main()
