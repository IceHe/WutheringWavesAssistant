import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import numpy as np
import win32api
import win32con

from src.config.config import ControlsConfig
from src.core.combat.okww.backend import OKWWCombatSystem
from src.core.combat.okww.characters.Aemeath import Aemeath
from src.core.combat.okww.characters.Anna import Anna
from src.core.combat.okww.characters.Hiyuki import Hiyuki
from src.core.combat.okww.characters.BaseChar import BaseChar, Elements, SwitchPriority
from src.core.combat.okww.post_message import PostMessageCombatInput
from src.core.combat.okww.registry import char_dict
from src.core.combat.okww.rotation import CombatWarmup, NotInCombatException, con_colors
from src.core.combat.okww.runtime import CombatRuntime
from src.core.combat.okww.vision import template_index
from src.core.exceptions import StopError
from src.core.runtime import ControlsRuntimeConfig

FRAMES = Path(__file__).with_name("okww_frames")


def replay(name="in_combat"):
    data = np.frombuffer((FRAMES / f"{name}.png").read_bytes(), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def runtime_for(frame):
    runtime = CombatRuntime(None, None, None, lambda: None)
    runtime.frame = frame
    return runtime


def locked_replay(*, party_visible=True):
    frame = replay("all_cd_1080p")
    vision = runtime_for(frame)
    target = vision.get_feature_by_name(vision.get_target_names()[0])
    target.box.crop_frame(frame)[:] = target.mat
    if not party_visible:
        for i in range(1, 4):
            vision.get_box_by_name(f"char_{i}_text").scale(2).crop_frame(frame)[:] = 0
    return frame


class CycleFrameTest(unittest.TestCase):
    def test_one_capture_per_checked_cycle_even_when_animation_hides_team(self):
        runtime = runtime_for(locked_replay())
        runtime.images = Mock()
        runtime.images.screenshot.return_value = runtime.frame
        char = BaseChar(runtime, 0)
        char.refresh_combat_frame()
        runtime.images.screenshot.assert_called_once()
        runtime.in_liberation = True
        char.refresh_combat_frame()
        self.assertEqual(runtime.images.screenshot.call_count, 2)

    def test_target_cache_expires_on_capture_even_for_reused_image_buffers(self):
        frame = np.zeros_like(locked_replay())
        runtime = runtime_for(frame)
        runtime.images = Mock()
        runtime.images.screenshot.return_value = frame
        unlocked = runtime.get_feature_by_name(runtime.get_target_names()[1])
        with patch.object(runtime, "find_best_match_in_box", wraps=runtime.find_best_match_in_box) as match:
            for expected in (None, False, True):
                if expected is False:
                    unlocked.box.crop_frame(frame)[:] = unlocked.mat
                elif expected is True:
                    frame[:] = locked_replay()
                runtime.next_frame()
                match.reset_mock()
                self.assertIs(runtime.target_state(), expected)
                self.assertTrue(match.called)
                match.reset_mock()
                self.assertIs(runtime.target_state(), expected)
                match.assert_not_called()

    def test_short_cycle_refreshes_stale_frame_and_reuses_recent_capture(self):
        runtime = runtime_for(np.zeros((10, 10, 3), dtype=np.uint8))
        runtime.images = Mock()
        runtime.images.screenshot.return_value = np.ones_like(runtime.frame)
        char = BaseChar(runtime, 0)
        with patch("time.monotonic", return_value=10.0) as clock:
            runtime.next_frame()
            clock.return_value = 10.01
            char.cycle_start()
            runtime.images.screenshot.assert_called_once()
            clock.return_value = 10.1
            char.cycle_start()
            self.assertEqual(runtime.images.screenshot.call_count, 2)


class RecognitionTest(unittest.TestCase):
    def test_anna_hint_and_enhanced_skill_icons(self):
        runtime = runtime_for(np.zeros((1080, 1920, 3), dtype=np.uint8))
        runtime.hints = ("安娜",)
        anna = runtime._identify_slot(0)
        self.assertIsInstance(anna, Anna)
        self.assertEqual((anna.is_sub_dps, anna.ring_index, anna.buff_time), (True, Elements.FIRE, 16))
        for name, ready in (("anna_pyre", anna.pyre_ready), ("anna_eclipse", anna.eclipse_ready),
                            ("anna_phantom", anna.in_phantom)):
            runtime.frame.fill(0)
            self.assertFalse(ready())
            feature = runtime.get_feature_by_name(name)
            feature.box.crop_frame(runtime.frame)[:] = feature.mat
            self.assertTrue(ready())

    def test_dim_cooldowns_spanning_two_slots_are_read_separately(self):
        runtime = runtime_for(replay("all_cd_1080p"))
        self.assertTrue(runtime.load_chars())
        left = runtime.width_of_screen(0.84)
        runtime.ocr = Mock(side_effect=[[], [SimpleNamespace(x=left, width=70, name="10.0 12.0")],
                                        [SimpleNamespace(name="10.0")], [SimpleNamespace(name="12.0")]])
        runtime.refresh_cd()
        cds = runtime.cds[runtime.get_current_char().index]
        self.assertEqual((cds["resonance"], cds["echo"], cds["liberation"]), (10, 12, 0))

    def test_all_builtin_characters_and_portraits(self):
        runtime = runtime_for(replay())
        classes = {info["cls"]: info for info in char_dict.values()}
        self.assertEqual(len(classes), 59)
        for label in char_dict:
            with self.subTest(label=label):
                self.assertIn(label, template_index())
                self.assertTrue(runtime.get_feature_by_name(label).mat.size)
        for cls, info in classes.items():
            with self.subTest(cls=cls):
                self.assertIsInstance(cls(runtime, 0, char_name=info["canonical_name"]), BaseChar)

    def test_three_party_members_and_skill_hud(self):
        runtime = runtime_for(replay())
        self.assertEqual(runtime.in_team(), (True, 0, 3))
        self.assertTrue(runtime.load_chars())
        self.assertEqual([c.char_name for c in runtime.chars],
                         ["char_iuno", "char_roccia", "char_shorekeeper"])
        self.assertTrue(runtime.box_highlighted("resonance"))
        self.assertTrue(runtime.is_con_full())

    def test_two_members_with_unknown_occupied_slot(self):
        frame = replay()
        runtime = runtime_for(frame)
        marker = runtime.get_box_by_name("char_3_text").scale(2)
        marker.crop_frame(frame)[:] = 0
        portrait = runtime.get_box_by_name("box_char_2").scale(1.12)
        portrait.crop_frame(frame)[:] = 0
        runtime.hints = ("Iuno", "Rover", None)
        self.assertTrue(runtime.load_chars())
        self.assertEqual(runtime.in_team(), (True, 0, 2))
        self.assertEqual([c.char_name for c in runtime.chars], ["char_iuno", "unknown"])

    def test_rover_portrait_and_element_from_screen(self):
        runtime = runtime_for(replay("all_cd_1080p"))
        self.assertTrue(runtime.load_chars())
        rover = runtime.chars[1]
        self.assertEqual(rover.char_name, "char_rover")
        for char in runtime.chars:
            char.is_current_char = char is rover
        colors = con_colors[Elements.HAVOC]
        hue = [sum(colors[c]) // 2 for c in "bgr"]
        runtime.get_con_box().crop_frame(runtime.frame)[:] = hue
        self.assertEqual(runtime.get_known_ring_index(rover), Elements.HAVOC)
        self.assertEqual(rover.display_name, "Rover: Havoc")

    def test_no_team_in_blank_frame(self):
        runtime = runtime_for(np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertFalse(runtime.load_chars())
        self.assertEqual(runtime.chars, [])

    def test_skill_highlight_cache_expires_on_next_frame(self):
        runtime = runtime_for(replay("all_cd_1080p"))
        runtime.images = Mock()
        runtime.images.screenshot.return_value = runtime.frame
        runtime.calculate_color_percentage = Mock(side_effect=[0.1, 0.0])
        self.assertEqual(runtime.box_highlighted("resonance"), 1)
        self.assertEqual(runtime.box_highlighted("resonance"), 1)
        runtime.next_frame()
        self.assertEqual(runtime.box_highlighted("resonance"), 0)

    def test_cooldown_ocr_is_attributed_to_current_slot(self):
        runtime = runtime_for(replay("all_cd_1080p"))
        self.assertTrue(runtime.load_chars())
        x = runtime.width_of_screen(0.84)
        # The OCR engine returns coordinates relative to the cropped skill strip.
        local_x = x - runtime.width_of_screen(runtime._cd_ocr_relative_x(0.82))
        box = SimpleNamespace(x1=local_x, x2=local_x + 30, y1=5, y2=25, text="3.2", score=0.99)
        engine = Mock()
        engine.query.return_value = SimpleNamespace(results=[box])
        runtime._ocr = lambda: engine
        self.assertGreater(runtime.get_cd("resonance", char_index=2), 3)
        self.assertLess(engine.query.call_args.args[0].size, runtime.frame.size / 10)
        self.assertEqual(runtime.get_cd("resonance", char_index=0), 0)


class ChisaTest(unittest.TestCase):
    def test_failed_liberation_and_held_e_resume_attacks(self):
        from src.core.combat.okww.characters.Chisa import Chisa
        task = Mock()
        char = Chisa(task, 1)
        char.flying = Mock(return_value=False)
        char.click_echo = Mock()
        char.is_con_full = Mock(return_value=False)
        char.liberation_available = Mock(return_value=True)
        char.click_liberation = Mock(return_value=False)
        char.is_forte_full = Mock(return_value=True)
        char.click_resonance = Mock(return_value=(False, 0, False))
        char.time_elapsed_accounting_for_freeze = Mock(side_effect=[0, 0.3, 2])
        char.cycle_sleep = Mock()
        char.switch_next_char = Mock()
        char.do_support_perform()
        char.click_liberation.assert_called_once()
        task.send_key.assert_called_once()
        self.assertEqual(task.next_frame.call_args_list, [
            call(reuse_recent=True), call(), call(reuse_recent=True)])
        self.assertEqual(task.click.call_count, 2)
        char.switch_next_char.assert_called_once()


class SuisuiTest(unittest.TestCase):
    def setUp(self):
        from src.core.combat.okww.characters.Suisui import Suisui
        self.task = Mock()
        self.char = Suisui(self.task, 2)
        self.char.click_liberation = Mock(return_value=True)
        self.char.liberation_available = Mock(return_value=True)
        self.char.switch_next_char = Mock()
        self.char.time_elapsed_accounting_for_freeze = Mock(return_value=0)
        self.task.get_current_con.return_value = 0.1
        self.task.find_one.return_value = None

    def test_missing_templates_still_cast_and_switch(self):
        self.char.time_elapsed_accounting_for_freeze = Mock(side_effect=[0, 4.1])
        self.char.do_perform()
        self.task.click.assert_called_once()
        self.char.click_liberation.assert_called_once()
        self.char.switch_next_char.assert_called_once()

    def test_short_attack_cycles_refresh_the_hud(self):
        self.task.get_current_con.side_effect = lambda: float(self.task.next_frame.call_count >= 2)
        self.char.time_elapsed_accounting_for_freeze.side_effect = [0, 0.1, 4.1]
        self.char.do_perform()
        self.task.click.assert_called_once()
        self.assertEqual(self.task.next_frame.call_count, 2)

    def test_full_con_exits_without_forte(self):
        self.task.get_current_con.return_value = 1
        self.char.liberation_available.return_value = False
        self.char.do_perform()
        self.task.click.assert_not_called()
        self.char.switch_next_char.assert_called_once()

    def test_intro_can_use_enhanced_e_after_initial_skill(self):
        self.char.has_intro = True
        self.char.heavy_attack = Mock()
        self.char.click_resonance = Mock()
        self.char.send_resonance_key = Mock()
        self.char.sleep = Mock()
        self.task.find_one.side_effect = [None, None, SimpleNamespace(confidence=0.91), None]
        self.char.do_perform()
        self.char.send_resonance_key.assert_called_once()
        self.char.click_liberation.assert_called_once()
        self.char.switch_next_char.assert_called_once()


class RotationTest(unittest.TestCase):
    def setUp(self):
        self.runtime = runtime_for(replay())
        self.assertTrue(self.runtime.load_chars())
        self.active, self.sub, self.healer = self.runtime.chars
        self.runtime.is_slot_alive = Mock(return_value=True)

    def test_intro_prefers_unbuffed_healer_at_equal_priority(self):
        with (patch.object(self.sub, "get_switch_priority", return_value=SwitchPriority.LOW),
              patch.object(self.healer, "get_switch_priority", return_value=SwitchPriority.LOW)):
            self.assertIs(self.runtime._choose_switch_target(self.active, True), self.healer)

    def test_downed_slot_is_excluded_and_must_priority_wins(self):
        self.runtime.is_slot_alive.side_effect = lambda index: index != self.healer.index
        with patch.object(self.sub, "get_switch_priority", return_value=SwitchPriority.MUST):
            self.assertIs(self.runtime._choose_switch_target(self.active, True), self.sub)

    def test_opening_prefers_healer_and_ends_after_confirmed_full_con_switch(self):
        runtime = self.runtime
        runtime.warmup = CombatWarmup()
        main = Hiyuki(runtime, 0)
        runtime.chars[0] = main
        with (patch.object(self.sub, "get_switch_priority", return_value=SwitchPriority.LOW),
              patch.object(self.healer, "get_switch_priority", return_value=SwitchPriority.LOW)):
            self.assertIs(runtime._choose_switch_target(main, False), self.healer)
        runtime.warmup.switched(main, self.healer, False, runtime.chars)
        runtime.warmup.switched(self.healer, self.sub, False, runtime.chars)
        self.assertTrue(runtime.warming_up)
        runtime.update_lib_portrait_icon = Mock()
        runtime.in_team = Mock(return_value=(True, self.sub.index, 3))
        runtime._choose_switch_target = Mock(return_value=self.sub)
        self.healer.get_current_con = Mock(return_value=1)
        runtime.switch_next_char(self.healer)
        self.assertFalse(runtime.warming_up)

    def test_hiyuki_opening_has_short_budget_and_preserves_ready_liberation(self):
        char = Hiyuki(self.runtime, 0)
        self.runtime.warmup = CombatWarmup()
        self.runtime.chars[0] = char
        self.runtime.get_cd = Mock(return_value=0)
        char.has_long_action = Mock(return_value=True)
        char.has_long_action2 = Mock(return_value=False)
        char.liberation_available = Mock(return_value=False)
        char.click_liberation = Mock(return_value=True)
        char.click_echo = Mock()
        char.click_resonance = Mock()
        char.click = Mock()
        char.sleep = Mock()
        char.switch_next_char = Mock()
        char.perform_standard = Mock()
        with patch("time.time", side_effect=[10, 10.1, 13.1, 13.1]):
            char.perform()
        char.switch_next_char.assert_called_once()
        char.click_liberation.assert_not_called()
        char.perform_standard.assert_not_called()
        char.liberation_available.return_value = True
        char.perform()
        char.click_liberation.assert_called_once()
        self.runtime.warmup.finish("test")
        char.perform()
        char.perform_standard.assert_called_once()

    def test_switch_waits_through_hidden_hud_without_extra_inputs(self):
        runtime = self.runtime
        runtime._choose_switch_target = Mock(return_value=self.sub)
        runtime.update_lib_portrait_icon = Mock()
        runtime.check_combat = Mock()
        runtime.send_key = Mock()
        runtime.click = Mock()
        self.active.f_break = Mock()
        self.sub.wait_switch = Mock(return_value=False)
        frames = iter([(False, -1, 0), (False, -1, 0), (True, self.sub.index, 3)])
        runtime.in_team = Mock(return_value=(True, self.active.index, 3))
        runtime.next_frame = Mock(side_effect=lambda: setattr(runtime.in_team, "return_value", next(frames)))
        runtime.switch_next_char(self.active, free_intro=True)
        runtime.send_key.assert_called_once_with(self.sub.index + 1)
        runtime.click.assert_not_called()
        self.assertTrue(self.sub.is_current_char)
        self.assertFalse(self.active.is_current_char)

    def test_switch_failure_does_not_mark_target_current(self):
        runtime = self.runtime
        runtime._choose_switch_target = Mock(return_value=self.sub)
        runtime.update_lib_portrait_icon = Mock()
        runtime.check_combat = Mock()
        runtime.next_frame = Mock()
        runtime.sleep = Mock()
        runtime.send_key = Mock()
        runtime.click = Mock()
        self.sub.wait_switch = Mock(return_value=True)
        self.active.f_break = Mock()
        clock = iter(range(100, 150))
        with patch("src.core.combat.okww.rotation.time.time", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(NotInCombatException, "failed switch"):
                runtime.switch_next_char(self.active, free_intro=True)
        self.assertTrue(self.active.is_current_char)
        self.assertFalse(self.sub.is_current_char)


class PostMessageInputTest(unittest.TestCase):
    def setUp(self):
        self.window = SimpleNamespace(window=42)
        controls = ControlsRuntimeConfig(ControlsConfig(teamMember2="K"))
        self.inputs = PostMessageCombatInput(self.window, controls)
        post = patch("src.core.combat.okww.post_message.win32gui.PostMessage")
        self.post = post.start()
        self.addCleanup(post.stop)

    def test_mapped_switch_key_has_scan_code_and_matching_release(self):
        self.inputs.key_down("2")
        self.window.window = 43
        self.inputs.key_up("2")
        vk = ord("K")
        params = (win32api.MapVirtualKey(vk, 0) << 16) | 1
        self.assertEqual(self.post.call_args_list, [
            call(42, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0),
            call(42, win32con.WM_KEYDOWN, vk, params),
            call(42, win32con.WM_KEYUP, vk, params | (3 << 30)),
        ])

    def test_click_moves_then_waits_before_pressing_and_releases_on_stop(self):
        sequence = Mock()
        sequence.attach_mock(self.post, "post")
        wait = Mock(side_effect=[None, StopError()])
        sequence.attach_mock(wait, "wait")
        pos = win32api.MAKELONG(640, 360)
        with self.assertRaises(StopError):
            self.inputs.click("middle", 0.02, wait, position=(640, 360))
        self.assertEqual(sequence.mock_calls, [
            call.post(42, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0),
            call.post(42, win32con.WM_MOUSEMOVE, 0, pos),
            call.wait(0.02),
            call.post(42, win32con.WM_MBUTTONDOWN, win32con.MK_MBUTTON, pos),
            call.wait(0.02),
            call.post(42, win32con.WM_MBUTTONUP, 0, pos),
        ])

    def test_stop_during_click_lead_in_skips_button_down(self):
        with self.assertRaises(StopError):
            self.inputs.click("left", 0.02, Mock(side_effect=StopError()))
        self.assertEqual([args[1] for args, _ in self.post.call_args_list],
                         [win32con.WM_ACTIVATE, win32con.WM_MOUSEMOVE])

    def test_heavy_attack_keeps_original_coordinates_even_after_another_click(self):
        self.inputs.click("middle", 0.01, Mock(), position=(640, 360))
        self.post.reset_mock()
        self.inputs.mouse_down("left")
        self.inputs.click("middle", 0.01, Mock(), position=(100, 200))
        self.window.window = 43
        self.inputs.release_inputs()
        pos = win32api.MAKELONG(640, 360)
        self.post.assert_any_call(42, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, pos)
        self.post.assert_called_with(42, win32con.WM_LBUTTONUP, 0, pos)


class RotationRecoveryTest(unittest.TestCase):
    def test_healer_can_leave_when_dps_blocks_reentry_and_other_healer_is_locked(self):
        runtime = runtime_for(replay())
        runtime.hints = ("Phrolova", "Cantarella", "ShoreKeeper")
        runtime.find_best_match_in_box = Mock(return_value=None)
        main, other, healer = runtime.chars = [runtime._identify_slot(i) for i in range(3)]
        runtime.is_slot_alive = Mock(return_value=True)
        with patch("time.time", return_value=100):
            main.last_liberation = 95
            other.last_full_con_switch_time = 97
            other.last_switch_time = 97
            healer.last_switch_in_time = 99
            self.assertIs(runtime._choose_switch_target(healer, False), healer)
            healer.last_switch_in_time = 97
            self.assertIs(runtime._choose_switch_target(healer, False), other)
            runtime.is_slot_alive = lambda index: index != other.index
            self.assertIs(runtime._choose_switch_target(healer, False), healer)

    def test_unbuffed_supports_return_to_main_after_one_handoff(self):
        runtime = runtime_for(replay())
        runtime.hints = ("Aemeath", "Anna", "ShoreKeeper")
        runtime.find_best_match_in_box = Mock(return_value=None)
        main, sub, healer = runtime.chars = [runtime._identify_slot(i) for i in range(3)]
        runtime.is_slot_alive = Mock(return_value=True)
        self.assertIs(runtime._choose_switch_target(sub, False), healer)
        runtime._record_switch_chain(sub, healer, False)
        self.assertIs(runtime._choose_switch_target(healer, False), main)
        runtime._record_switch_chain(healer, main, False)
        self.assertIs(runtime._choose_switch_target(healer, False), sub)

    def test_aemeath_with_only_a_healer_attacks_without_intro(self):
        char = Aemeath(Mock(), 0)
        char.task.chars = [char, SimpleNamespace(is_healer=True)]
        char.perform_everything = Mock()
        char.switch_next_char = Mock()
        char.do_perform()
        char.perform_everything.assert_called_once()

    def test_minimum_threshold_does_not_match_suppressed_region_again(self):
        frame = np.arange(27, dtype=np.uint8).reshape(3, 3, 3)
        runtime = runtime_for(frame)
        locate = cv2.minMaxLoc
        calls = 0

        def bounded_locate(scores):
            nonlocal calls
            calls += 1
            self.assertLessEqual(calls, 2)
            return locate(scores)

        with patch.object(cv2, "minMaxLoc", side_effect=bounded_locate):
            self.assertEqual(len(runtime.find_feature(template=frame, threshold=-1)), 1)

    def test_target_state_distinguishes_unlocked_from_unknown(self):
        frame = np.zeros_like(replay("all_cd_1080p"))
        vision = runtime_for(frame)
        self.assertIsNone(vision.target_state())
        unlocked = vision.get_feature_by_name(vision.get_target_names()[1])
        unlocked.box.crop_frame(frame)[:] = unlocked.mat
        self.assertIs(vision.target_state(), False)
        self.assertIs(runtime_for(locked_replay()).target_state(), True)

    def test_aemeath_attacks_before_leaving_without_intro(self):
        task = Mock()
        char = Aemeath(task, 0)
        task.chars = [char, SimpleNamespace(is_sub_dps=True), SimpleNamespace(is_sub_dps=False)]
        task.time_elapsed_accounting_for_freeze.return_value = 0.05
        char.has_long_action = Mock(return_value=False)
        char.continues_normal_attack = task.attack
        char.switch_next_char = task.switch
        char.perform()
        task.assert_has_calls([call.attack(0.95), call.switch()])

    def test_stuck_liberation_returns_to_rotation(self):
        task = Mock(in_liberation=False, use_liberation=True)
        task.in_team.return_value = (True, 0, 3)
        task.wait_until.return_value = False
        char = BaseChar(task, 0)
        char.liberation_available = Mock(return_value=True)
        char.send_liberation_key = Mock()
        with patch("src.core.combat.okww.characters.BaseChar.time") as clock:
            clock.monotonic.return_value = 10
            clock.time.side_effect = [10, 10.1, 10.2, 11.4, 11.6]
            self.assertFalse(char.click_liberation())
        self.assertEqual(char.send_liberation_key.call_count, 2)
        task.raise_not_in_combat.assert_not_called()
        self.assertFalse(task.in_liberation)

    def test_relock_requires_two_explicit_misses_and_respects_cooldown(self):
        backend = OKWWCombatSystem(Mock(), Mock(), SimpleNamespace(window=42), None, None)
        backend.check_boss_hp = False
        backend._checkpoint = Mock()
        runtime = backend._runtime = Mock(combat_check_suspended=False)
        runtime.has_target.return_value = True
        runtime.target_state.side_effect = [False, None, False, True, False, False, False, False]
        turns = []
        runtime.click.side_effect = lambda **kwargs: turns.append(runtime.next_frame.call_count)
        runtime.get_current_char.return_value.perform.side_effect = [None] * 8 + [StopError()]
        with self.assertRaises(StopError):
            backend._run_rotation((), True)
        self.assertEqual(turns, [7])
        runtime.click.assert_called_once_with(key="middle")


class CombatLifecycleTest(unittest.TestCase):
    @patch("src.core.combat.okww.post_message.win32gui.PostMessage")
    def test_extension_timeout_and_cancel_release_inputs(self, post):
        control = Mock()
        owner = threading.Event()
        owner.set()
        started = threading.Event()
        backend = OKWWCombatSystem(control, Mock(screenshot=replay), SimpleNamespace(window=42), None, owner)
        backend.is_async = True
        backend.check_boss_hp = False

        def hold(character):
            character.task.send_key_down("E")
            character.task.mouse_down()
            started.set()
            character.task._wait(5)

        with patch.object(BaseChar, "perform", hold):
            backend.start(2)
            try:
                self.assertTrue(started.wait(2.0))
                worker = backend._thread
                backend.start(0.1)
                self.assertIs(backend._thread, worker)
                worker.join(1)
                self.assertTrue(backend.is_paused)
                params = (win32api.MapVirtualKey(ord("E"), 0) << 16) | 1 | (3 << 30)
                post.assert_any_call(42, win32con.WM_KEYUP, ord("E"), params)
                post.assert_any_call(42, win32con.WM_LBUTTONUP, 0, 0)
                post.assert_any_call(42, win32con.WM_MBUTTONUP, 0, 0)

                post.reset_mock()
                started.clear()
                backend.start(2)
                self.assertTrue(started.wait(2.0))
                owner.clear()
                backend.stop(join=True)
                self.assertTrue(backend.is_paused)
                post.assert_any_call(42, win32con.WM_KEYUP, ord("E"), params)
                post.assert_any_call(42, win32con.WM_LBUTTONUP, 0, 0)
                self.assertEqual(control.mock_calls, [])
            finally:
                backend.stop(join=True)

    def test_unconfirmed_team_does_not_send_input(self):
        control = Mock()
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        backend = OKWWCombatSystem(control, Mock(screenshot=lambda: blank), None, None, None)
        backend.start(0.2)
        self.assertTrue(backend.is_paused)
        self.assertEqual(control.mock_calls, [])

    @patch("src.core.combat.okww.post_message.win32gui.PostMessage")
    def test_open_world_attacks_only_with_lock_and_skill_hud_until_party_returns(self, post):
        self._check_missing_party(post, open_world=True)

    @patch("src.core.combat.okww.post_message.win32gui.PostMessage")
    def test_multi_wave_attacks_only_with_lock_and_skill_hud_until_party_returns(self, post):
        self._check_missing_party(post, open_world=False)

    def _check_missing_party(self, post, open_world):
        party_missing = locked_replay(party_visible=False)
        vision = runtime_for(party_missing)
        target = vision.get_feature_by_name(vision.get_target_names()[0])
        lock_only = np.zeros_like(party_missing)
        target.box.crop_frame(lock_only)[:] = target.mat
        unlocked = party_missing.copy()
        target.box.crop_frame(unlocked)[:] = 0
        images = Mock(screenshot=Mock(side_effect=[lock_only, party_missing, unlocked, locked_replay()]))
        window = SimpleNamespace(window=42, is_foreground_window=lambda: True)
        backend = OKWWCombatSystem(Mock(), images, window, None, None, open_world=open_world)
        backend.check_boss_hp = False
        backend.set_resonators(("Iuno", "Rover", "Shorekeeper"))

        attacked_at = []

        def record_attack(hwnd, message, wparam, lparam):
            if message == win32con.WM_LBUTTONDOWN:
                attacked_at.append(images.screenshot.call_count)

        post.side_effect = record_attack
        with patch.object(BaseChar, "perform", side_effect=StopError) as perform:
            backend.start(3)

        self.assertEqual(attacked_at, [2])
        self.assertEqual(images.screenshot.call_count, 4)
        perform.assert_called_once()

    @patch("src.core.combat.okww.post_message.win32gui.PostMessage")
    def test_open_world_releases_interrupted_rotation_and_resumes_when_party_returns(self, post):
        party = locked_replay()
        party_missing = locked_replay(party_visible=False)
        images = Mock(screenshot=Mock(side_effect=[party, party_missing, party_missing, party]))
        window = SimpleNamespace(window=42, is_foreground_window=lambda: True)
        backend = OKWWCombatSystem(Mock(), images, window, None, None, open_world=True)
        backend.set_resonators(("Iuno", "Rover", "Shorekeeper"))
        runtime = backend._runtime

        def perform(character):
            if images.screenshot.call_count == 1:
                runtime.send_key_down("E")
                runtime._last_team -= 2
                runtime.check_combat()
            raise StopError()

        with patch.object(BaseChar, "perform", autospec=True, side_effect=perform) as rotation:
            backend.start(3)

        self.assertEqual(rotation.call_count, 2)
        self.assertIs(rotation.call_args_list[0].args[0], rotation.call_args_list[1].args[0])
        messages = [args[1] for args, _ in post.call_args_list]
        self.assertLess(messages.index(win32con.WM_KEYUP), messages.index(win32con.WM_LBUTTONDOWN))

    @patch("src.core.combat.okww.post_message.win32gui.PostMessage")
    def test_short_focus_loss_releases_held_input_then_rechecks_party(self, post):
        owner = threading.Event()
        owner.set()
        focus = threading.Event()
        focus.set()
        pressed = threading.Event()
        released = threading.Event()
        resumed = threading.Event()
        actions = []
        frame = replay()
        vision = runtime_for(frame)
        target = vision.get_feature_by_name("has_target_169")
        target.box.crop_frame(frame)[:] = target.mat
        self.assertTrue(vision.has_target())
        images = Mock(screenshot=Mock(return_value=frame))
        window = SimpleNamespace(window=42, is_foreground_window=focus.is_set)
        backend = OKWWCombatSystem(Mock(), images, window, None, owner, open_world=True)
        backend.is_async = True
        backend.check_boss_hp = False

        def track_input(hwnd, message, key, params):
            if message == win32con.WM_KEYUP and key == ord("E"):
                released.set()

        def perform(character):
            actions.append(character)
            character.task.send_key_down("E")
            if len(actions) == 1:
                pressed.set()
            else:
                resumed.set()
            character.task._wait(3)

        post.side_effect = track_input
        with patch.object(BaseChar, "perform", perform):
            backend.start(5, reset_camera=True)
            try:
                self.assertTrue(pressed.wait(2))
                focus.clear()
                self.assertTrue(released.wait(2))
                self.assertFalse(resumed.is_set())
                self.assertFalse(backend.is_paused)
                self.assertEqual(images.screenshot.call_count, 1)
                focus.set()
                self.assertTrue(resumed.wait(2))
                self.assertIsNot(actions[0], actions[1])
                self.assertEqual(images.screenshot.call_count, 2)
                self.assertNotIn(win32con.WM_MBUTTONDOWN, [args[1] for args, _ in post.call_args_list])
            finally:
                backend.stop(join=True)

    def test_background_rotation_accepts_checkpoint_without_focus(self):
        window = SimpleNamespace(window=42, is_foreground_window=lambda: False)
        backend = OKWWCombatSystem(Mock(), Mock(), window, None, None, open_world=True)
        backend.allow_background = True
        with patch.object(backend, "_check_session") as check:
            backend._checkpoint()
        check.assert_called_once()

    def test_persistent_focus_loss_exits_without_screenshot_or_input(self):
        images = Mock()
        window = SimpleNamespace(window=42, is_foreground_window=lambda: False)
        backend = OKWWCombatSystem(Mock(), images, window, None, None, open_world=True)
        with (patch("src.core.combat.okww.backend._FOREGROUND_GRACE_SECONDS", 0.03),
              patch("src.core.combat.okww.post_message.win32gui.PostMessage") as post,
              self.assertLogs("src.core.combat.okww.backend") as logs):
            backend.start(1)
        self.assertTrue(backend.is_paused)
        self.assertIn("stayed out of the foreground", logs.output[-1])
        images.screenshot.assert_not_called()
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
