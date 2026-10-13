import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "前端脚本回归测试需要 Node.js")
class WebTests(unittest.TestCase):
    def run_case(self, case):
        result = subprocess.run(["node", "tests/web_regressions.cjs", case], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_refresh_keeps_unchanged_draft(self):
        self.run_case("unchanged")

    def test_refresh_completed_series_keeps_draft_and_blocks_submission(self):
        self.run_case("completed")

    def test_refresh_advances_available_games_without_moving_draft(self):
        self.run_case("appended")

    def test_refresh_corrected_game_requires_confirmation_to_reload(self):
        self.run_case("corrected")

    def test_rating_or_mvp_correction_blocks_stale_form_until_reloaded(self):
        self.run_case("metrics-corrected")

    def test_screenshot_view_preserves_units_escapes_text_and_detects_changes(self):
        self.run_case("screenshot")

    def test_game_form_preserves_accounts_and_saves_rating_and_three_state_mvp(self):
        self.run_case("names")

    def test_person_named_new_does_not_collide_with_new_person_mode(self):
        self.run_case("person-sentinel")

    def test_cached_name_change_keeps_loaded_stable_reference_and_previous_name(self):
        self.run_case("cached-person-rename")

    def test_game_id_list_escapes_display_and_preserves_separate_editor_values(self):
        self.run_case("game-ids")

    def test_game_id_change_rejects_cached_snapshot_and_keeps_person_draft(self):
        self.run_case("game-ids-stale")

    def test_statistics_layout_ranking_and_series_rosters_match_shared_views(self):
        self.run_case("statistics")

    def test_stale_game_save_delete_or_new_slot_keep_draft_without_refresh(self):
        for case in ("save-without-refresh", "delete-without-refresh", "new-without-refresh"):
            with self.subTest(case=case):
                self.run_case(case)

    def test_reward_form_keeps_loaded_identity_and_draft_after_name_reuse(self):
        self.run_case("cached-reward-rename")


if __name__ == "__main__":
    unittest.main()
