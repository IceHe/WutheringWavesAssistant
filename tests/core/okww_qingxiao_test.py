import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from src.core.combat.okww.characters.Qingxiao import Qingxiao
from src.core.combat.okww.inputs import CombatInput
from src.core.combat.okww.labels import Labels


class QingxiaoTest(unittest.TestCase):
    def setUp(self):
        self.task = Mock(use_liberation=True, skip_combat_check=False)
        self.task.in_team.return_value = (True, 0, 3)
        self.char = Qingxiao(self.task, 0)
        self.task.chars = [self.char, Mock(buff_time=10), Mock(buff_time=10)]
        self.char.sleep = Mock()
        self.char.switch_next_char = Mock()
        self.char.cast_enhanced_resonance = Mock(return_value=False)
        self.char.liberation_available = Mock(return_value=True)
        self.char.click_liberation = Mock(return_value=True)
        self.char.time_elapsed_accounting_for_freeze = Mock(return_value=0)
        self.scores = {Labels.qingxiao_h1: 0.2, Labels.qingxiao_h2: 0.91}
        self.task.find_one.side_effect = self.match
        self.task.mouse_down.side_effect = lambda: self.scores.clear()
        self.task.attach_mock(self.char.click_liberation, "cast")
        self.task.attach_mock(self.char.switch_next_char, "switch")

    def match(self, name, threshold):
        score = self.scores.get(name, 0.1)
        if score >= threshold:
            return SimpleNamespace(name=name, confidence=score)

    def test_no_intro_uses_h2_before_e_and_switch(self):
        self.char.has_intro = False
        with self.assertLogs("src.core.combat.okww.characters.Qingxiao", level="INFO") as logs:
            self.char.do_perform()
        self.assertIn("h2=0.910", str(logs.output))
        self.char.cast_enhanced_resonance.assert_not_called()
        self.task.mouse_down.assert_called_once()
        self.task.mouse_up.assert_called_once()
        self.assertLess(self.task.mock_calls.index(call.mouse_up()), self.task.mock_calls.index(call.cast()))
        self.task.cast.assert_called_once()
        self.task.switch.assert_called_once()
        self.assertLess(self.task.mock_calls.index(call.cast()), self.task.mock_calls.index(call.switch()))

    def test_missing_buff_rechecks_after_enhanced_e(self):
        self.char.has_intro = True
        self.task.chars[1].has_buff.return_value = False
        self.scores.clear()

        def cast_e():
            self.scores[Labels.qingxiao_h2] = 0.82
            return True

        self.char.cast_enhanced_resonance.side_effect = cast_e
        self.char.liberation_available.return_value = False
        self.task.wait_until.return_value = True
        self.char.do_perform()
        self.assertIn(1.5, [c.kwargs["time_out"] for c in self.task.wait_until.call_args_list])
        self.task.cast.assert_called_once()
        self.task.switch.assert_called_once()

    def test_h1_alone_uses_short_rotation_before_switch(self):
        self.scores = {Labels.qingxiao_h1: 0.98, Labels.qingxiao_h2: 0.699}
        self.task.wait_until.return_value = False
        self.char.do_perform()
        self.task.mouse_down.assert_called_once()
        self.char.cast_enhanced_resonance.assert_not_called()
        self.task.cast.assert_not_called()
        self.task.switch.assert_called_once()

    def test_rotation_timeout_chains_h1_directly_into_h2_and_r(self):
        self.char.has_intro = True
        self.char.time_elapsed_accounting_for_freeze.side_effect = [18, 0, 0]
        self.scores = {Labels.qingxiao_h1: 0.94}

        def hold():
            self.scores.clear()
            if self.task.mouse_down.call_count == 1:
                self.scores[Labels.qingxiao_h2] = 0.95

        self.task.mouse_down.side_effect = hold
        self.char.do_perform()
        self.assertEqual(self.task.mouse_up.call_count, 2)
        self.task.cast.assert_called_once()
        self.assertLess(self.task.mock_calls.index(call.cast()), self.task.mock_calls.index(call.switch()))

    def test_h1_still_lit_after_timeout_does_not_repeat_hold(self):
        self.char.has_intro = True
        self.scores = {Labels.qingxiao_h1: 0.96}
        self.char.time_elapsed_accounting_for_freeze.side_effect = [0, 2.04]
        self.task.mouse_down.side_effect = None
        self.task.wait_until.side_effect = [True, False]
        self.char.do_perform()
        self.task.mouse_down.assert_called_once()
        self.task.mouse_up.assert_called_once()
        self.task.cast.assert_not_called()
        self.task.switch.assert_called_once()
        self.assertFalse(self.task.skip_combat_check)

    def test_h1_timeout_waits_for_party_and_delayed_h2(self):
        self.scores = {Labels.qingxiao_h1: 0.96}
        self.char.time_elapsed_accounting_for_freeze.side_effect = [2.04, 0]
        self.task.wait_until.side_effect = lambda condition, **kw: CombatInput.wait_until(self.task, condition, **kw)
        clock = [0.0]

        def advance():
            if self.task.mouse_up.call_count == 1 and self.task.mouse_down.call_count == 1:
                clock[0] += 0.1
                self.task.in_team.return_value = (False, -1, 0) if clock[0] < 1 else (True, 0, 3)
                if clock[0] > 1.5:
                    self.scores[Labels.qingxiao_h2] = 0.91

        self.task.next_frame.side_effect = advance
        with patch("time.monotonic", side_effect=lambda: clock[0]):
            self.char.do_perform()
        self.assertEqual(self.task.mouse_down.call_count, 2)
        self.assertEqual(self.task.mouse_up.call_count, 2)
        self.task.cast.assert_called_once()
        self.task.switch.assert_called_once()
        self.assertFalse(self.task.skip_combat_check)

    def test_full_rotation_prioritizes_h2_on_overlap(self):
        self.char.has_intro = True
        self.scores[Labels.qingxiao_h1] = 0.95
        self.char.do_perform()
        self.task.cast.assert_called_once()
        self.task.switch.assert_called_once()

    def test_full_rotation_sees_h2_on_next_attack_cycle(self):
        self.char.has_intro = True
        self.scores.clear()
        self.char.time_elapsed_accounting_for_freeze.side_effect = [0, 0.1, 0]
        self.task.wait_until.return_value = False

        def refresh(**kwargs):
            if self.task.click.called and not self.task.mouse_down.called:
                self.scores[Labels.qingxiao_h2] = 0.95

        self.task.next_frame.side_effect = refresh
        self.char.do_perform()
        self.task.click.assert_called_once()
        self.task.cast.assert_called_once()
        self.task.switch.assert_called_once()

    def test_timeout_finisher_also_casts(self):
        self.char.has_intro = True
        self.char.time_elapsed_accounting_for_freeze.side_effect = [18, 0]
        self.char.do_perform()
        self.task.cast.assert_called_once()
        self.task.switch.assert_called_once()

    def test_h2_release_recovers_after_hidden_party_then_casts_before_switch(self):
        # Reproduce 00:21:31: H2 stays lit while held, party disappears on release.
        self.char.time_elapsed_accounting_for_freeze.return_value = 2.04
        self.task.mouse_down.side_effect = None
        self.task.wait_until.side_effect = lambda condition, **kw: CombatInput.wait_until(self.task, condition, **kw)
        self.char.liberation_available.side_effect = [False, True]
        clock = [0.0]

        def advance():
            if self.task.mouse_up.called:
                clock[0] += 0.1
                if clock[0] < 1.2:
                    self.task.in_team.return_value = (False, -1, 0)
                else:
                    self.task.in_team.return_value = (True, 0, 3)
                    self.scores[Labels.qingxiao_h2] = 0.058

        self.task.next_frame.side_effect = advance
        with patch("time.monotonic", side_effect=lambda: clock[0]), self.assertLogs(
                "src.core.combat.okww.characters.Qingxiao", level="INFO") as logs:
            self.char.do_perform()
        self.assertIn("h2=0.058 consumed=True", str(logs.output))
        self.task.mouse_up.assert_called_once()
        self.task.cast.assert_called_once()
        self.assertLess(self.task.mock_calls.index(call.mouse_up()), self.task.mock_calls.index(call.cast()))
        self.assertLess(self.task.mock_calls.index(call.cast()), self.task.mock_calls.index(call.switch()))
        self.assertFalse(self.task.skip_combat_check)

    def test_hidden_party_during_h2_does_not_count_as_release(self):
        self.task.in_team.return_value = (False, -1, 0)
        self.char.time_elapsed_accounting_for_freeze.side_effect = [0, 2.1]
        self.task.wait_until.return_value = False
        self.char.do_perform()
        self.task.mouse_up.assert_called_once()
        self.task.cast.assert_not_called()
        self.task.switch.assert_not_called()
        self.assertFalse(self.task.skip_combat_check)

    def test_timeout_with_h2_still_lit_skips_r(self):
        self.task.mouse_down.side_effect = None
        self.char.time_elapsed_accounting_for_freeze.return_value = 2.1
        self.char.do_perform()
        self.task.mouse_up.assert_called_once()
        self.task.cast.assert_not_called()
        self.task.switch.assert_called_once()

    def test_timeout_with_changed_slot_skips_r_and_switch(self):
        self.char.time_elapsed_accounting_for_freeze.return_value = 2.1
        self.task.in_team.return_value = (True, 1, 3)
        self.char.do_perform()
        self.task.cast.assert_not_called()
        self.task.switch.assert_not_called()

    def test_recovery_interrupted_restores_combat_checks(self):
        self.char.time_elapsed_accounting_for_freeze.return_value = 2.1
        self.task.wait_until.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            self.char.do_perform()
        self.task.mouse_up.assert_called_once()
        self.assertFalse(self.task.skip_combat_check)

    def test_disabled_liberation_still_performs_h2(self):
        self.task.use_liberation = False
        self.char.do_perform()
        self.task.mouse_down.assert_called_once()
        self.task.cast.assert_not_called()
        self.task.switch.assert_called_once()

    def test_liberation_unavailable_after_wait(self):
        self.char.liberation_available.return_value = False
        self.task.wait_until.return_value = False
        self.char.do_perform()
        self.task.cast.assert_not_called()
        self.task.switch.assert_called_once()
