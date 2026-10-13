import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lol_match_ledger.config import load_settings
from lol_match_ledger.errors import LedgerError


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def config(self, source, name="config.toml"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return path

    def test_defaults_need_no_configuration_file_or_directories(self):
        with patch("lol_match_ledger.config.Path.cwd", return_value=self.root):
            settings = load_settings()
        self.assertEqual(settings.db, self.root / "data/ledger.sqlite3")
        self.assertEqual((settings.port, settings.sqlite_timeout, settings.tencent_timeout), (8765, 5, 30))
        self.assertEqual(settings.sync_state, self.root / "data/tencent-sync.json")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_auto_load_and_command_line_overrides(self):
        self.config('[ledger]\npath="season.sqlite3"\ntimeout=8\n[web]\nport=8766\n')
        with patch("lol_match_ledger.config.Path.cwd", return_value=self.root):
            automatic = load_settings()
            override = load_settings(db="manual.sqlite3", port=8767)
        self.assertEqual(automatic.db, self.root / "season.sqlite3")
        self.assertEqual((automatic.port, override.port), (8766, 8767))
        self.assertEqual(override.db, self.root / "manual.sqlite3")
        self.assertEqual(override.sqlite_timeout, 8)

    def test_explicit_config_paths_stay_relative_to_config_and_flags_to_caller(self):
        path = self.config('[tencent]\ntarget="season.json"\ntimeout=12\n', "nested/settings.toml")
        with patch("lol_match_ledger.config.Path.cwd", return_value=self.root):
            settings = load_settings(path, credentials="tokens.json")
        self.assertEqual(settings.db, path.parent / "data/ledger.sqlite3")
        self.assertEqual(settings.target, path.parent / "season.json")
        self.assertEqual(settings.sync_state, path.parent / "season-sync.json")
        self.assertEqual(settings.credentials, self.root / "tokens.json")
        self.assertEqual(settings.tencent_timeout, 12)

    def test_invalid_or_misspelled_settings_fail_before_opening_ledger(self):
        for source in ('[web]\nporrt=1', '[unknown]\npath="x"', '[ledger]\npath=""',
                       '[web]\nport=true', '[web]\nport=65536', '[ledger]\ntimeout=0',
                       '[tencent]\ntimeout=nan', '[ledger]\ntimeout="5"', '[broken'):
            with self.subTest(source=source), self.assertRaises(LedgerError):
                load_settings(self.config(source))
        self.assertFalse((self.root / "data").exists())

    def test_explicit_missing_config_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            load_settings(self.root / "missing.toml")


if __name__ == "__main__":
    unittest.main()
