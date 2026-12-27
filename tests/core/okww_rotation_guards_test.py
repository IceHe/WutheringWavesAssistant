import unittest
from unittest.mock import Mock, patch

from src.core.combat.okww.characters.Aemeath import Aemeath
from src.core.combat.okww.characters.Camellya import Camellya
from src.core.combat.okww.characters.Carlotta import Carlotta
from src.core.combat.okww.characters.Cartethyia import Cartethyia
from src.core.combat.okww.characters.Changli import Changli
from src.core.combat.okww.characters.Hiyuki import Hiyuki
from src.core.combat.okww.characters.Iuno import Iuno
from src.core.combat.okww.characters.Jinhsi import Jinhsi
from src.core.combat.okww.characters.Linnai import Linnai
from src.core.combat.okww.characters.Lucy import Lucy
from src.core.combat.okww.characters.Phoebe import Phoebe, State
from src.core.combat.okww.characters.ShoreKeeper import ShoreKeeper
from src.core.combat.okww.characters.Verina import Verina
from src.core.combat.okww.characters.Xiangliyao import Xiangliyao
from src.core.exceptions import StopError


class RotationGuardTest(unittest.TestCase):
    def setUp(self):
        self.task = Mock(in_liberation=False, use_liberation=True, skip_combat_check=False)
        self.task.in_team.return_value = (True, 0, 3)
        self.task.get_liberation_key.return_value = "R"
        self.task.time_elapsed_accounting_for_freeze.return_value = 0.1
        self.task.is_con_full.return_value = False
        self.task.has_cd.return_value = False
        self.task.wait_until.return_value = False

    def test_lost_hud_or_changed_slot_does_not_count_as_heavy(self):
        char = Hiyuki(self.task, 0)
        for team in ((False, -1, 3), (True, 1, 3), (True, 0, 3)):
            def wait(condition, **kwargs):
                self.task.in_team.return_value = team
                return condition()

            self.task.in_team.return_value = (True, 0, 3)
            self.task.wait_until.side_effect = wait
            ready = Mock(side_effect=[True, False])
            self.assertEqual(char.heavy_click_forte(ready), team == (True, 0, 3))
        self.assertEqual(self.task.mouse_up.call_count, 3)

    def test_phoebe_counts_only_consumed_heavy_on_her_own_slot(self):
        char = Phoebe(self.task, 0)
        char.absolution_or_confession = Mock(return_value=State.UNAVAILABLE)
        char.heavy_attack_ready = Mock(return_value=False)
        self.assertFalse(char.perform_heavy_attack())
        self.task.mouse_down.assert_not_called()
        for slot in (1, 0):
            self.task.in_team.return_value = (True, slot, 3)
            char.heavy_attack_ready.side_effect = [True, False]
            self.assertEqual(char.perform_heavy_attack(), slot == 0)
        self.assertEqual(self.task.mouse_up.call_count, 2)

    def test_phoebe_releases_attack_when_capture_interrupted(self):
        char = Phoebe(self.task, 0)
        char.absolution_or_confession = Mock(return_value=State.UNAVAILABLE)
        char.heavy_attack_ready = Mock(return_value=True)
        self.task.next_frame.side_effect = StopError()
        with self.assertRaises(StopError):
            char.perform_heavy_attack()
        self.task.mouse_up.assert_called_once()

    def test_hiyuki_prioritizes_ready_heavy_over_resonance_and_counts_only_success(self):
        char = Hiyuki(self.task, 0)
        char.has_long_action2 = Mock(side_effect=[True, True, True, False])
        char.liberation_available = Mock(return_value=False)
        char.click_echo = Mock()
        char.click_resonance = Mock()
        char.lib_heavy_available = Mock(return_value=True)
        char.wait_locked = Mock(side_effect=[False, True, True])
        char.heavy_click_forte = Mock(side_effect=[False, True])
        self.assertFalse(char.perform_lib())
        self.assertEqual(char.lib2_count, 1)
        self.assertEqual(char.heavy_click_forte.call_count, 2)
        char.click_resonance.assert_not_called()

    def test_hiyuki_held_liberation_timeout_is_not_a_cast(self):
        char = Hiyuki(self.task, 0)
        char.liberation_available = Mock(return_value=True)
        self.task.get_cd.return_value = 0
        with patch("time.monotonic", side_effect=[10, 11, 19, 19]):
            self.assertFalse(char.hold_liberation())
        self.task.send_key_down.assert_called_once_with("R")
        self.task.send_key_up.assert_called_once_with("R")
        self.task.combat_event.assert_called_once_with("R_missed")
        self.task.add_freeze_duration.assert_not_called()

    def test_hiyuki_release_on_cancel_and_confirm_by_cooldown(self):
        char = Hiyuki(self.task, 0)
        char.liberation_available = Mock(return_value=True)
        self.task.next_frame.side_effect = StopError()
        with self.assertRaises(StopError):
            char.hold_liberation()
        self.task.send_key_up.assert_called_once_with("R")
        self.task.next_frame.side_effect = None
        self.task.get_cd.return_value = 20
        self.assertTrue(char.hold_liberation())
        self.task.combat_event.assert_called_once_with("R")

    def test_linnai_missing_prompt_skips_hold_and_followup(self):
        char = Linnai(self.task, 0)
        char.continues_normal_attack = Mock()
        char.click_echo = Mock()
        char.click_liberation = Mock()
        char.click_resonance = Mock()
        char.is_mouse_forte_full = Mock(return_value=False)
        char.perform_under_intro = Mock()
        char.charge_heavy()
        self.task.mouse_down.assert_not_called()
        char.perform_under_intro.assert_not_called()

    def test_shorekeeper_uses_forte_when_resonance_did_not_fire(self):
        char = ShoreKeeper(self.task, 0)
        char.click_echo = Mock()
        char.click_liberation = Mock()
        char.click_resonance = Mock(return_value=(False, 0, False))
        char.heavy_click_forte = Mock()
        char.switch_next_char = Mock()
        char.do_perform()
        char.heavy_click_forte.assert_called_once_with(char.is_mouse_forte_full)
        self.task.is_con_full.return_value = True
        char.do_perform()
        self.assertEqual(char.heavy_click_forte.call_count, 1)
        self.assertEqual(char.switch_next_char.call_count, 2)

    def test_verina_full_concerto_skips_remaining_attacks(self):
        char = Verina(self.task, 0)
        self.task.is_con_full.return_value = True
        char.switch_next_char = Mock()
        char.do_perform()
        char.switch_next_char.assert_called_once()
        self.task.click.assert_not_called()
        self.task.jump.assert_not_called()

    def test_stuck_carlotta_chain_stops_on_failed_shot(self):
        char = Carlotta(self.task, 0)
        char.liberation_available = Mock(return_value=True)
        cast = Mock(side_effect=[True, False])
        self.assertTrue(char.fire_liberation_chain(cast))
        self.assertEqual(cast.call_count, 2)
        self.assertFalse(char.fire_liberation_chain(Mock(return_value=False)))

    def test_changli_cancelling_during_animation_releases_hold(self):
        char = Changli(self.task, 0)
        char.begin_liberation = Mock(return_value=True)
        self.task.in_liberation = True
        self.task.in_team.return_value = (False, -1, 0)
        self.task.next_frame.side_effect = StopError()
        with patch("time.time", side_effect=[10, 12]), self.assertRaises(StopError):
            char.liberation_and_heavy()
        self.task.mouse_down.assert_called_once()
        self.task.mouse_up.assert_called_once()
        self.assertFalse(self.task.in_liberation)

    def test_iuno_stuck_heavy_cannot_mark_success(self):
        char = Iuno(self.task, 0)
        char.click_echo = Mock()
        char.heavy_attack = Mock()
        self.task.time_elapsed_accounting_for_freeze.side_effect = [0, 21, 21, 21]
        self.assertFalse(char.do_everything())
        self.assertEqual(char.heavy_attack.call_count, 2)
        self.assertEqual(char.last_heavy, 0)

    def test_jinhsi_intro_without_cooldown_returns_to_rotation(self):
        char = Jinhsi(self.task, 0)
        with patch("time.time", side_effect=[10, 11, 15]):
            char.handle_intro()
        self.assertFalse(char.incarnation)
        self.assertFalse(char.incarnation_cd)
        self.task.next_frame.assert_called_once()

    def test_xiangliyao_stuck_resonance_switches(self):
        char = Xiangliyao(self.task, 0)
        char.wait_down = Mock()
        char.click_liberation = Mock(return_value=False)
        char.click_resonance = Mock(return_value=(False, 0, False))
        char.continues_normal_attack = Mock()
        char.switch_next_char = Mock()
        with patch("time.monotonic", side_effect=[10, 11, 16]):
            char.do_perform()
        char.switch_next_char.assert_called_once()
        char.continues_normal_attack.assert_called_once()

    def test_camellya_does_not_enter_budding_on_stuck_skill(self):
        char = Camellya(self.task, 0)
        char.ephemeral_ready = Mock(return_value=True)
        self.assertFalse(char.ephemeral_cast())
        self.task.combat_event.assert_not_called()

    def test_cartethyia_dark_skill_before_first_input_is_bounded(self):
        with patch.object(Cartethyia, 'init_template'):
            char = Cartethyia(self.task, 0)
        char.current_resonance = Mock(return_value=0)
        char.try_lib_big = Mock(return_value=False)
        with patch("time.monotonic", side_effect=[0, 1, 9]):
            self.assertFalse(char.click_resonance_with_lib_big())
        self.task.send_key.assert_not_called()

    def test_aemeath_failed_enhanced_skill_cannot_renew_turn(self):
        char = Aemeath(self.task, 0)
        char.handle_heavy = Mock(return_value=False)
        char.lib = Mock(return_value=False)
        char.enhance_e_available = Mock(return_value=True)
        char.click_resonance = Mock(return_value=(False, 0, False))
        char.continue_after_action = Mock()
        self.task.time_elapsed_accounting_for_freeze.side_effect = [0, 0, 13]
        char.perform_everything()
        char.continue_after_action.assert_not_called()
        self.assertFalse(char.enhance_e_cast_this_turn)

    def test_lucy_failed_liberation_does_not_start_attack_sequence(self):
        char = Lucy(self.task, 0)
        char.resonance_available = Mock(return_value=False)
        char.is_mouse_forte_full = Mock(return_value=False)
        char.echo_available = Mock(return_value=False)
        char.liberation_available = Mock(return_value=True)
        char.click_liberation = Mock(return_value=False)
        char.perform_liberation()
        self.task.combat_event.assert_not_called()
        self.task.click.assert_not_called()
