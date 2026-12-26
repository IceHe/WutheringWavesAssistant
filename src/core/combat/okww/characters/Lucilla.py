import logging
import time

import cv2

from .BaseChar import BaseChar, SwitchPriority

logger = logging.getLogger(__name__)


def hud_strip(frame, left, top, width, height, *, centered=False):
    """Sample only the bottom-centred gauge or bottom-right skill keys at 720p scale."""
    h, w = frame.shape[:2]
    scale = min(w / 1280, h / 720)
    anchor = w / 2 if centered else w
    x = round(anchor + (left - (640 if centered else 1280)) * scale)
    y = h - round((720 - top) * scale)
    crop = frame[y:y + round(height * scale), x:x + round(width * scale)]
    return cv2.resize(crop, (width, height), interpolation=cv2.INTER_LINEAR)


def read_photos(frame):
    """Detect each blue photo and its bright lower border independently."""
    strip = hud_strip(frame, 554, 630, 160, 34, centered=True)
    scores = []
    for x, y in ((18, 18), (80, 12), (142, 18)):
        blue, green, red = strip[y - 2:y + 3, x - 4:x + 5].mean(axis=(0, 1))
        # Side photos tilt in opposite directions. Sample the central part of each rim.
        rim = strip[y + 8:y + 14, x - 4:x + 5, 2].mean(axis=1).max()
        scores.append(round(min(blue - green, rim - red, blue - 80)))
    return tuple(scores)


def skill_layout(frame):
    """The transformed action bar replaces E/Q/R with a mouse prompt and T/Q."""
    keys = hud_strip(frame, 1071, 665, 148, 22)
    # Require visible keycaps. Cutscenes, fades and hidden HUDs are inconclusive.
    if any(keys[7:16, x - 5:x + 6, 2].mean() < 145 for x in (10, 74, 138)):
        return "hidden"
    # The highlighted left mouse button is yellow. Q moves into the R slot,
    # whose centre becomes brighter than the right stroke of the former R.
    blue, green, red = keys[6:11, 5:15].mean(axis=(0, 1))
    icon = keys[9:14, :, 2]
    contrast = float(icon[:, 136:141].mean() - icon[:, 141:146].mean())
    if red - blue > 18 and green - blue > 18 and contrast > 5:
        return "transformed"
    if contrast < -5:
        return "normal"
    return "unknown"


class Lucilla(BaseChar):
    """Collect three photos and verify the transformation before pulsing heavy attacks."""

    HOLD_TIME = 1.4
    CHARGE_TIME_OUT = 7.2
    LIBERATION_CD_SKIP = 1.5
    SWITCH_IN_SETTLE = 0.5
    PHOTO_THRESHOLD = 60
    TRANSFORM_TIMEOUT = 6.0
    HEAVY_PULSE_TIME = 0.6
    LIBERATION_HEAVY_TIME = 15.0

    def do_perform(self):
        self.task.wait_until(lambda: self.task.in_team()[0], time_out=0.8)
        self.sleep(self.SWITCH_IN_SETTLE, check_combat=False)
        self.task.next_frame()
        self.perform_combat()
        self.switch_next_char()

    def photos_ready(self, phase):
        scores = read_photos(self.task.frame)
        filled = tuple(score >= self.PHOTO_THRESHOLD for score in scores)
        logger.info("Lucilla %s photos=%s count=%d scores=%s", phase, filled, sum(filled), scores)
        return all(filled)

    def perform_combat(self):
        if not self.task.use_liberation:
            logger.info("Lucilla liberation disabled, switch")
            return
        deadline = time.monotonic() + self.CHARGE_TIME_OUT
        echo_attempted = False
        while True:
            if self.task.in_team()[:2] != (True, self.index):
                logger.info("Lucilla active slot unavailable, switch")
                return
            if skill_layout(self.task.frame) == "transformed":
                logger.info("Lucilla already transformed, skip R")
                return
            full = self.photos_ready("charge")
            if self.task.get_cd('liberation') > self.LIBERATION_CD_SKIP:
                logger.info("Lucilla liberation on long cooldown, switch")
                return
            if full:
                # Recheck after echo and cooldown OCR. Both can outlive the original frame.
                if not echo_attempted and self.liberation_available() and self.echo_available():
                    echo_attempted = True
                    self.click_echo(time_out=0)
                self.sleep(0.1, check_combat=False)
                self.task.next_frame()
                if self.ready_to_cast("confirm") and self.liberation_available():
                    self.perform_liberation()
                    return
                if time.monotonic() >= deadline:
                    logger.info("Lucilla full reading not confirmed or R unavailable, switch")
                    return
                self.sleep(0.15, check_combat=False)
                self.task.next_frame()
                continue
            if time.monotonic() >= deadline:
                logger.info("Lucilla charge timeout, switch")
                return
            self.charge_once()

    def charge_once(self):
        """攒 1 格回路能量: E 可用优先长按 E、否则蓄力重击.
        """
        if self.resonance_available():
            self.hold_resonance(self.HOLD_TIME)
        else:
            self.heavy_attack(self.HOLD_TIME)
        self.task.next_frame()

    def ready_to_cast(self, phase):
        return (self.task.in_team()[:2] == (True, self.index)
                and skill_layout(self.task.frame) == "normal"
                and self.photos_ready(phase))

    def perform_liberation(self):
        previous = self.task.in_liberation
        self.task.in_liberation = True
        try:
            for attempt in (1, 2):
                logger.info("Lucilla R attempt=%d", attempt)
                self.send_liberation_key()
                if self.wait_for_transform(attempt):
                    self.record_liberation_use()
                    logger.info("Lucilla transform confirmed attempt=%d", attempt)
                    self.pulse_heavy_attack(self.LIBERATION_HEAVY_TIME)
                    return
                if attempt == 2 or not self.ready_to_cast("retry"):
                    break
            logger.warning("Lucilla transformation unconfirmed, switch without heavy attacks")
        finally:
            self.task.in_liberation = previous

    def wait_for_transform(self, attempt):
        start = time.monotonic()
        consecutive = 0
        previous = None
        while time.monotonic() - start < self.TRANSFORM_TIMEOUT:
            self.sleep(0.1, check_combat=False)
            self.task.next_frame()
            layout = skill_layout(self.task.frame)
            elapsed = time.monotonic() - start
            if layout != previous:
                logger.info("Lucilla R attempt=%d elapsed=%.2f layout=%s", attempt, elapsed, layout)
                previous = layout
            consecutive = consecutive + 1 if layout == "transformed" else 0
            if consecutive >= 2:
                return True
            # Only retry while the original HUD and all photos are still present.
            if elapsed >= 1.5 and layout == "normal" and self.photos_ready("post-R"):
                return False
        return False

    def pulse_heavy_attack(self, total_time):
        deadline = time.monotonic() + total_time
        last_seen = time.monotonic()
        while time.monotonic() < deadline:
            self.task.mouse_down()
            try:
                self.sleep(min(self.HEAVY_PULSE_TIME, max(0, deadline - time.monotonic())), check_combat=False)
            finally:
                self.task.mouse_up()
            self.task.next_frame()
            layout = skill_layout(self.task.frame)
            if layout == "transformed":
                last_seen = time.monotonic()
            elif layout == "normal" or time.monotonic() - last_seen >= 1.2:
                logger.info("Lucilla stop heavy attacks layout=%s", layout)
                return
        logger.info("Lucilla heavy attack time limit reached")

    def hold_resonance(self, duration):
        self.task.send_key_down(self.get_resonance_key())
        try:
            self.sleep(duration, check_combat=False)
        finally:
            self.task.send_key_up(self.get_resonance_key())
        self.record_resonance_use()

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        if has_intro and current_char and current_char.char_name in {'char_verina', 'char_shorekeeper'}:
            return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)
