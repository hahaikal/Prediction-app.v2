"""
Unit tests for `src/engine/state_machine.py` covering all mandatory scenarios
specified in Section 5 & Section 7 of the Project Specification.
"""

from __future__ import annotations

import unittest

from src.engine.state_machine import MatchTrackingState


class TestStateMachineScenarios(unittest.TestCase):
    """Verify baseline schedule, Goal-Trigger transitions, cancellations, and hard cutoff > 50."""

    def test_scenario_1_normal_match_without_goals(self) -> None:
        """
        Scenario 1 (Section 7):
        Laga normal tanpa gol (PRE_5H -> PRE_1H -> PRE_30M -> PRE_10M ->
        LIVE_M1 -> LIVE_M10 -> LIVE_M20 -> LIVE_HT -> LIVE_M50 -> awaiting_ft).
        """
        state = MatchTrackingState()

        # Pre-match progression
        for minutes_left, expected_tag in [
            (295, "PRE_5H"),
            (58, "PRE_1H"),
            (29, "PRE_30M"),
            (9, "PRE_10M"),
        ]:
            due = state.get_due_prematch_checkpoints(minutes_left)
            self.assertEqual(due, [expected_tag])
            state.mark_checkpoint_completed(expected_tag)

        # Live progression without goals
        for minute, is_ht, expected_tag in [
            (1, False, "LIVE_M1"),
            (10, False, "LIVE_M10"),
            (20, False, "LIVE_M20"),
            (45, True, "LIVE_HT"),
            (50, False, "LIVE_M50"),
        ]:
            due, goals = state.evaluate_live_tick(
                match_minute=minute,
                score_home=0,
                score_away=0,
                is_halftime=is_ht,
                AutoCompleteDue=True,
            )
            self.assertEqual(goals, [])
            self.assertEqual(due, [expected_tag])

        # Minute 51 -> transitions to awaiting_ft
        due_after, _ = state.evaluate_live_tick(51, 0, 0)
        self.assertEqual(due_after, [])
        self.assertEqual(state.status, "awaiting_ft")
        self.assertEqual(
            state.completed_checkpoints,
            [
                "PRE_5H",
                "PRE_1H",
                "PRE_30M",
                "PRE_10M",
                "LIVE_M1",
                "LIVE_M10",
                "LIVE_M20",
                "LIVE_HT",
                "LIVE_M50",
            ],
        )

    def test_scenario_2_goal_at_minute_7_first_half(self) -> None:
        """
        Scenario 2 (Section 7):
        Gol di menit ke-7 (LIVE_M10 & LIVE_M20 dibatalkan; GOAL_1_INSTANT,
        GOAL_1_PLUS_10 (17'), GOAL_1_PLUS_15 (22'), LIVE_HT, dan LIVE_M50 tetap terekam).
        """
        state = MatchTrackingState()

        # Minute 1 baseline recorded
        due, _ = state.evaluate_live_tick(1, 0, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["LIVE_M1"])

        # Minute 7: Goal 1-0 scored!
        due, goals = state.evaluate_live_tick(7, 1, 0, AutoCompleteDue=True)
        self.assertEqual(len(goals), 1)
        self.assertEqual(goals[0]["goal_number"], 1)
        self.assertEqual(goals[0]["minute_scored"], 7)
        self.assertEqual(due, ["GOAL_1_INSTANT"])
        self.assertIn("LIVE_M10", state.cancelled_checkpoints)
        self.assertIn("LIVE_M20", state.cancelled_checkpoints)

        # Minute 10: LIVE_M10 was cancelled, nothing due
        due, _ = state.evaluate_live_tick(10, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, [])

        # Minute 17: GOAL_1_PLUS_10 fires
        due, _ = state.evaluate_live_tick(17, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_1_PLUS_10"])

        # Minute 20: LIVE_M20 was cancelled, nothing due
        due, _ = state.evaluate_live_tick(20, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, [])

        # Minute 22: GOAL_1_PLUS_15 fires
        due, _ = state.evaluate_live_tick(22, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_1_PLUS_15"])

        # Halftime: LIVE_HT fires
        due, _ = state.evaluate_live_tick(45, 1, 0, is_halftime=True, AutoCompleteDue=True)
        self.assertEqual(due, ["LIVE_HT"])

        # Minute 50 (no new goal in 2nd half): LIVE_M50 fires
        due, _ = state.evaluate_live_tick(50, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["LIVE_M50"])

        # Minute 51: closes to awaiting_ft
        state.evaluate_live_tick(51, 1, 0)
        self.assertEqual(state.status, "awaiting_ft")
        self.assertEqual(
            state.completed_checkpoints,
            [
                "LIVE_M1",
                "GOAL_1_INSTANT",
                "GOAL_1_PLUS_10",
                "GOAL_1_PLUS_15",
                "LIVE_HT",
                "LIVE_M50",
            ],
        )

    def test_scenario_3_goal_at_minute_47_and_cutoff_goal_at_minute_52(self) -> None:
        """
        Scenario 3 (Section 7):
        Gol di menit ke-47 (LIVE_M50 dibatalkan; GOAL_1_INSTANT, PLUS_10, PLUS_15
        dijadwalkan; jika muncul gol baru di menit 52, langsung berhenti total
        dan pindah ke awaiting_ft).
        """
        state = MatchTrackingState()
        state.evaluate_live_tick(1, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(10, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(20, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(45, 0, 0, is_halftime=True, AutoCompleteDue=True)

        # Minute 47 (Early 2nd half): Goal 0-1 scored
        due, goals = state.evaluate_live_tick(47, 0, 1, AutoCompleteDue=True)
        self.assertEqual(len(goals), 1)
        self.assertEqual(due, ["GOAL_1_INSTANT"])
        self.assertIn("LIVE_M50", state.cancelled_checkpoints)
        # GOAL_1_PLUS_10 (57') and GOAL_1_PLUS_15 (62') are scheduled
        self.assertEqual(len(state.active_goal_schedule), 2)

        # Minute 52: Follow-up goal (0-2) above minute 50 while +10/+15 cycle is active!
        due, goals = state.evaluate_live_tick(52, 0, 2, AutoCompleteDue=True)
        self.assertEqual(len(goals), 1)
        self.assertEqual(due, [])
        self.assertEqual(state.active_goal_schedule, [])
        self.assertIn("GOAL_1_PLUS_10", state.cancelled_checkpoints)
        self.assertIn("GOAL_1_PLUS_15", state.cancelled_checkpoints)
        self.assertEqual(state.status, "awaiting_ft")

    def test_scenario_4_first_goal_at_minute_55_ignored_completely(self) -> None:
        """
        Scenario 4 (Section 7):
        Gol pertama di menit ke-55 (diabaikan total, tidak ada rekaman baru).
        """
        state = MatchTrackingState()
        state.evaluate_live_tick(1, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(10, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(20, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(45, 0, 0, is_halftime=True, AutoCompleteDue=True)
        state.evaluate_live_tick(50, 0, 0, AutoCompleteDue=True)

        # Minute 55: First goal occurs at minute 55 (> 50)
        due, goals = state.evaluate_live_tick(55, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, [])
        self.assertEqual(state.active_goal_schedule, [])
        self.assertEqual(state.status, "awaiting_ft")
        for tag in state.completed_checkpoints:
            self.assertFalse(tag.startswith("GOAL_"))

    def test_scenario_5_late_first_half_goal_cancelled_at_halftime(self) -> None:
        """
        Section 5.B.3.a:
        Jika jadwal T+10 atau T+15 melewati peluit akhir Babak 1, hentikan sisa
        jadwal gol Babak 1 tersebut saat memasuki jeda. LIVE_HT dan LIVE_M50 tetap terekam.
        """
        state = MatchTrackingState()
        state.evaluate_live_tick(1, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(10, 0, 0, AutoCompleteDue=True)
        state.evaluate_live_tick(20, 0, 0, AutoCompleteDue=True)

        # Goal at minute 38 -> INSTANT at 38', PLUS_10 at 48', PLUS_15 at 53'
        due, _ = state.evaluate_live_tick(38, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_1_INSTANT"])
        self.assertEqual(len(state.active_goal_schedule), 2)

        # Halftime whistle -> cancels GOAL_1_PLUS_10 and GOAL_1_PLUS_15, triggers LIVE_HT
        due, _ = state.evaluate_live_tick(45, 1, 0, is_halftime=True, AutoCompleteDue=True)
        self.assertEqual(due, ["LIVE_HT"])
        self.assertEqual(state.active_goal_schedule, [])
        self.assertIn("GOAL_1_PLUS_10", state.cancelled_checkpoints)
        self.assertIn("GOAL_1_PLUS_15", state.cancelled_checkpoints)

        # Second half minute 50 -> LIVE_M50 still fires
        due, _ = state.evaluate_live_tick(50, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["LIVE_M50"])

    def test_scenario_6_consecutive_goals_under_minute_50_override_previous_cycle(self) -> None:
        """
        Section 5.B.3.c:
        Jika terjadi gol baru (T_baru <= 50) sebelum siklus +10/+15 dari gol
        sebelumnya selesai, batalkan sisa jadwal +10/+15 gol lama dan mulai
        rangkaian baru GOAL_{N+1}_INSTANT, PLUS_10, PLUS_15.
        """
        state = MatchTrackingState()
        # Goal 1 at minute 8
        due, _ = state.evaluate_live_tick(8, 1, 0, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_1_INSTANT"])

        # Goal 2 at minute 15 (before GOAL_1_PLUS_10 at 18' could fire)
        due, _ = state.evaluate_live_tick(15, 1, 1, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_2_INSTANT"])
        self.assertIn("GOAL_1_PLUS_10", state.cancelled_checkpoints)
        self.assertIn("GOAL_1_PLUS_15", state.cancelled_checkpoints)

        # Minute 25 -> GOAL_2_PLUS_10 fires
        due, _ = state.evaluate_live_tick(25, 1, 1, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_2_PLUS_10"])

        # Minute 30 -> GOAL_2_PLUS_15 fires
        due, _ = state.evaluate_live_tick(30, 1, 1, AutoCompleteDue=True)
        self.assertEqual(due, ["GOAL_2_PLUS_15"])

    def test_state_serialization_roundtrip_resilience(self) -> None:
        """Ensure `tracking_state` JSONB serialization survives worker restarts."""
        state = MatchTrackingState()
        state.evaluate_live_tick(12, 1, 0, AutoCompleteDue=True)
        serialized = state.to_dict()
        restored = MatchTrackingState.from_dict(serialized, status=state.status)

        self.assertEqual(restored.status, "live")
        self.assertEqual(restored.goal_count, 1)
        self.assertIn("GOAL_1_INSTANT", restored.completed_checkpoints)
        self.assertEqual(len(restored.active_goal_schedule), 2)
        self.assertEqual(restored.active_goal_schedule[0].tag, "GOAL_1_PLUS_10")

    def test_cancel_checkpoint_removes_dynamic_goal_schedule_without_retry_loop(self) -> None:
        """
        Regression test: if markets are locked/empty when `GOAL_N_PLUS_10` or `PLUS_15`
        becomes due (`_cancel_checkpoint`), it must be removed from `active_goal_schedule`
        so subsequent 22s ticks do not repeatedly re-trigger warnings, and `check_and_finalize_cutoff`
        transitions cleanly to `awaiting_ft`.
        """
        state = MatchTrackingState()
        due, _ = state.evaluate_live_tick(48, 1, 0, AutoCompleteDue=False)
        self.assertEqual(due, ["GOAL_1_INSTANT"])
        state.mark_checkpoint_completed("GOAL_1_INSTANT")

        # At minute 64, both GOAL_1_PLUS_10 (58') and GOAL_1_PLUS_15 (63') are due,
        # and bookmaker has closed handicap lines (`saved == False` -> `_cancel_checkpoint`).
        due_late, _ = state.evaluate_live_tick(64, 1, 0, AutoCompleteDue=False)
        self.assertEqual(due_late, ["GOAL_1_PLUS_10", "GOAL_1_PLUS_15"])
        for tag in due_late:
            state._cancel_checkpoint(tag)

        self.assertEqual(state.active_goal_schedule, [])
        self.assertTrue(state.check_and_finalize_cutoff(64))
        self.assertEqual(state.status, "awaiting_ft")


if __name__ == "__main__":
    unittest.main()
