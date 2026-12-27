import unittest
from unittest.mock import Mock, patch

from src.core.combat.okww.characters.BaseChar import BaseChar
from src.core.combat.okww.rotation import CombatWarmup
from src.core.combat.okww.runtime import CombatRuntime, CombatPartyHudUnavailable


class ProgressTest(unittest.TestCase):
    def setUp(self):
        self.task = CombatRuntime(Mock(), Mock(), None, lambda: None, open_world=True)
        self.task.warmup = CombatWarmup()
        self.task.warmup.completed = True
        self.char = BaseChar(self.task, 0)
        self.task.chars = [self.char, Mock()]
        self.stats = self.task.warmup.stats
        self.stats.enter(self.char)
        self.char.is_forte_full = Mock(return_value=False)
        self.char.echo_available = Mock(return_value=False)
        self.task.in_team = Mock(return_value=(True, 0, 2))
        self.task.target_state = Mock(return_value=True)
        self.task.get_current_con = Mock(return_value=1)

    def sample(self, first, end):
        actions = []
        with patch("time.monotonic") as clock:
            for i in range(first, end):
                clock.return_value = i * 0.2
                action = self.task.basic_recovery(self.char)
                if action:
                    actions.append(action)
        return actions

    def test_only_yield_after_sustained_flat_full_concerto(self):
        self.assertEqual(self.sample(0, 25), [])
        self.assertEqual(self.sample(25, 30), ["switch"])
        self.task.get_current_con.return_value = 0.7
        self.assertEqual(self.sample(30, 65), [])

    def test_echo_once_then_progress_resets_timer(self):
        self.char.echo_available.return_value = True
        self.assertEqual(self.sample(0, 24), ["echo"])
        self.char.record_echo_use()
        self.assertEqual(self.sample(24, 37), [])
        self.assertEqual(self.stats.characters[self.stats.active]["Q"], 1)

    def test_hud_wave_animation_and_holds_reset_stall(self):
        for name, value in (("target_state", False), ("target_state", None),
                            ("in_team", (False, -1, 0)), ("in_team", (True, 1, 2))):
            with self.subTest(name=name, value=value):
                self.task.progress.reset()
                self.assertEqual(self.sample(0, 22), [])
                with patch.object(self.task, name, return_value=value):
                    self.assertEqual(self.sample(22, 60), [])
                self.assertEqual(self.sample(60, 75), [])
        self.task.mouse_down()
        self.assertEqual(self.sample(75, 110), [])
        self.task.mouse_up()
        self.task.send_key_down("e")
        self.assertEqual(self.sample(110, 150), [])
        self.task.release_inputs()
        self.assertFalse(self.task.charging)
        self.task.in_liberation = True
        self.assertEqual(self.sample(150, 190), [])
        self.task.in_liberation = False
        self.assertEqual(self.sample(190, 205), [])

    def test_forte_and_concerto_progress_protect_turn(self):
        self.assertEqual(self.sample(0, 24), [])
        self.task.get_current_con.return_value = 0.5
        self.assertEqual(self.sample(24, 46), [])
        self.task.get_current_con.return_value = 1
        self.assertEqual(self.sample(46, 66), [])
        self.char.is_forte_full.return_value = True
        self.assertEqual(self.sample(66, 110), [])

    def test_long_liberation_unwinds_action_without_claiming_kill(self):
        self.task.in_liberation = True
        self.task.in_team.return_value = (False, -1, 0)
        with patch("time.time", side_effect=[10, 10, 18]):
            with self.assertRaises(CombatPartyHudUnavailable):
                self.char.click_liberation(click_f=False)
        self.assertFalse(self.task.in_liberation)
        self.assertEqual(self.stats.characters[self.stats.active]["R_unknown"], 1)
        self.task.in_team.return_value = (True, 0, 2)
        self.task.has_cd = Mock(return_value=True)
        self.task.resolve_liberation(self.char)
        self.assertIsNone(self.task.pending_liberation)
        self.assertEqual(self.stats.characters[self.stats.active]["R_recovered"], 1)
        self.assertEqual(self.stats.characters[self.stats.active]["R"], 1)

    def test_liberation_cooldown_confirms_when_animation_is_missed(self):
        self.char.liberation_available = Mock(side_effect=[True, False])
        self.char.send_liberation_key = Mock()
        self.task.next_frame = Mock()
        self.task.wait_until = Mock(return_value=False)
        self.task.has_cd = Mock(return_value=True)
        self.assertTrue(self.char.click_liberation())
        self.assertEqual(self.stats.characters[self.stats.active]["R"], 1)
        self.assertFalse(self.task.in_liberation)

    def test_summary_tracks_relock_and_distinct_entries(self):
        self.stats.lock(1, False)
        self.stats.lock(2, False)
        self.stats.lock(3, True)
        self.stats.enter(self.char)
        self.char.record_resonance_use()
        with self.assertLogs("src.core.combat.okww.progress", level="INFO") as logs:
            self.stats.report("stop")
        self.assertEqual(self.stats.team["losses"], 1)
        self.assertEqual(self.stats.team["recovery_seconds"], 2)
        self.assertIn("entries=1", logs.output[-1])
        self.assertIn("E=1", logs.output[-1])
