import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.core.combat.okww.characters.Lucilla import Lucilla, read_photos, skill_layout


def hud(photos=3, transformed=False):
    frame = np.full((720, 1280, 3), (170, 125, 32), dtype=np.uint8)
    for x, y in [(572, 648), (634, 642), (696, 648)][:photos]:
        frame[y - 6:y + 9, x - 7:x + 8] = (180, 85, 25)
        frame[y + 9:y + 13, x - 7:x + 8] = (255, 241, 210)
    for x in (1081, 1145, 1209):
        frame[669:683, x - 7:x + 7] = 245
    if transformed:
        frame[669:677, 1076:1086] = (80, 220, 230)
        frame[673:680, 1212:1215] = 40
    else:
        frame[673:680, 1207:1211] = 40
    return frame


class LucillaTest(unittest.TestCase):
    def setUp(self):
        self.task = Mock()
        self.task.in_team.return_value = (True, 1, 3)
        self.task.in_liberation = False
        self.task.get_cd.return_value = 0
        self.task.frame = hud()
        self.char = Lucilla(self.task, 1)
        self.char.liberation_available = Mock(return_value=True)
        self.char.echo_available = Mock(return_value=False)
        self.char.send_liberation_key = Mock()
        self.char.record_liberation_use = Mock()
        self.char.switch_next_char = Mock()
        self.char.sleep = Mock()

    def test_photo_count_on_blue_background(self):
        for count in range(4):
            for size in [(640, 360), (1280, 720), (1920, 1080), (2560, 1440)]:
                frame = cv2.resize(hud(count), size)
                self.assertEqual(sum(s >= Lucilla.PHOTO_THRESHOLD for s in read_photos(frame)), count)
        self.assertEqual(skill_layout(hud()), "normal")
        self.assertEqual(skill_layout(hud(0, True)), "transformed")

    def test_third_photo_required_even_if_icon_is_lit(self):
        self.task.frame = hud(2)
        self.char.charge_once = Mock(side_effect=lambda: setattr(self.task, "frame", hud()))
        self.char.wait_for_transform = Mock(return_value=True)
        self.char.pulse_heavy_attack = Mock()
        self.char.do_perform()
        self.char.charge_once.assert_called_once()
        self.char.send_liberation_key.assert_called_once()
        self.char.record_liberation_use.assert_called_once()
        self.char.switch_next_char.assert_called_once()

    def test_only_two_photos_at_timeout_switch_without_cast(self):
        self.task.frame = hud(2)
        with patch("time.monotonic", side_effect=[0, 8]):
            self.char.do_perform()
        self.char.send_liberation_key.assert_not_called()
        self.char.switch_next_char.assert_called_once()

    def test_no_second_cast_after_photos_consumed(self):
        self.char.wait_for_transform = Mock(side_effect=lambda _: setattr(self.task, "frame", hud(0)))
        self.char.do_perform()
        self.char.send_liberation_key.assert_called_once()
        self.task.mouse_down.assert_not_called()
        self.char.switch_next_char.assert_called_once()

    def test_two_missed_casts_switch_without_heavy(self):
        self.char.wait_for_transform = Mock(return_value=False)
        self.char.do_perform()
        self.assertEqual(self.char.send_liberation_key.call_count, 2)
        self.char.record_liberation_use.assert_not_called()
        self.task.mouse_down.assert_not_called()
        self.assertFalse(self.task.in_liberation)
        self.char.switch_next_char.assert_called_once()

    def test_retry_needs_two_transformed_frames_then_stop_on_normal_hud(self):
        frames = iter([hud(), hud(), hud(), np.zeros_like(hud()), hud(0, True),
                       hud(0, True), hud(0)])
        self.task.next_frame.side_effect = lambda: setattr(self.task, "frame", next(frames))
        with patch("time.monotonic", side_effect=range(100)):
            self.char.do_perform()
        self.assertEqual(self.char.send_liberation_key.call_count, 2)
        self.char.record_liberation_use.assert_called_once()
        self.task.mouse_down.assert_called_once()
        self.task.mouse_up.assert_called_once()
        self.char.switch_next_char.assert_called_once()

    def test_hidden_hud_never_confirms_transformation(self):
        self.task.next_frame.side_effect = lambda: setattr(self.task, "frame", np.zeros_like(hud()))
        with patch("time.monotonic", side_effect=range(100)):
            self.char.perform_liberation()
        self.char.record_liberation_use.assert_not_called()
        self.task.mouse_down.assert_not_called()
        self.assertFalse(self.task.in_liberation)
