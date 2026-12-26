import logging
import time

from ..labels import Labels
from .BaseChar import BaseChar

logger = logging.getLogger(__name__)


class Qingxiao(BaseChar):
    HEAVY_THRESHOLD = 0.7
    HEAVY_TIMEOUT = 2
    H2_HUD_TIMEOUT = 2.5
    # 图标连续"暗"满该时长才确认释放(去抖)
    HEAVY_CONFIRM = 0.25

    def do_perform(self):
        full_rotation = self.has_all_buff()
        buffs = [(char.char_name, char.has_buff()) for char in self.task.chars if char and char is not self]
        logger.info("Qingxiao intro=%s full_rotation=%s teammate_buffs=%s", self.has_intro, full_rotation, buffs)
        if full_rotation:
            self.perform_rotation()
        else:
            self.task.next_frame()
            if not self.try_heavy("entry", h2_only=True):
                cast = self.cast_enhanced_resonance()
                # Allow the skill icon to settle after the swap or enhanced E.
                self.task.wait_until(
                    lambda: self.task.find_one(Labels.qingxiao_h2, threshold=self.HEAVY_THRESHOLD),
                    time_out=0.25)
                self.try_heavy("after-E" if cast else "before-switch", h2_only=True)
        if self.task.in_team()[:2] == (True, self.index):
            self.switch_next_char()
        else:
            logger.info("Qingxiao skip switch while party HUD is missing or active slot changed")

    def perform_rotation(self):
        start = time.time()
        while self.time_elapsed_accounting_for_freeze(start) < 18:
            self.cycle_start()
            heavy = self.try_heavy("rotation")
            if heavy == Labels.qingxiao_h2:
                return
            if not heavy and not self.cast_enhanced_resonance():
                self.click()
            self.cycle_sleep()
        self.task.next_frame()
        self.try_heavy("rotation-timeout", h2_only=True)

    def try_heavy(self, phase, *, h2_only=False):
        # Both templates cover the same button. Prefer the enhanced action on overlap.
        first = self.task.find_one(Labels.qingxiao_h1, threshold=-1)
        second = self.task.find_one(Labels.qingxiao_h2, threshold=-1)
        h1 = first.confidence if first else -1.0
        h2 = second.confidence if second else -1.0
        action = None
        if h2 >= self.HEAVY_THRESHOLD:
            action = Labels.qingxiao_h2
        elif not h2_only and h1 >= self.HEAVY_THRESHOLD:
            action = Labels.qingxiao_h1
        if phase != "rotation" or action:
            logger.info("Qingxiao phase=%s h1=%.3f h2=%.3f threshold=%.2f action=%s",
                        phase, h1, h2, self.HEAVY_THRESHOLD, action)
        if not action:
            return None
        is_h2 = action == Labels.qingxiao_h2
        previous = self.task.skip_combat_check
        try:
            # The H2 animation can hide the party longer than the normal HUD grace period.
            if is_h2:
                self.task.skip_combat_check = True
            confirmed = self.handle_heavy(is_h2)
            logger.info("Qingxiao heavy=%s confirmed=%s", action, confirmed)
            if is_h2 and not confirmed:
                confirmed = self.recheck_released_h2()
        finally:
            self.task.skip_combat_check = previous
        if confirmed:
            self.f_break()
            if is_h2:
                self.follow_up_liberation()
        return action

    def recheck_released_h2(self):
        # The hit can land on mouse-up. Only trust the skill icon on a stable party HUD.
        start = time.monotonic()
        restored = self.task.wait_until(lambda: self.task.in_team()[0], time_out=self.H2_HUD_TIMEOUT,
                                        settle_time=self.HEAVY_CONFIRM)
        _, slot, _ = self.task.in_team()
        if not restored or slot != self.index:
            logger.info("Qingxiao H2 timeout HUD restored=%s slot=%s elapsed=%.2f skip R",
                        bool(restored), slot, time.monotonic() - start)
            return False
        match = self.task.find_one(Labels.qingxiao_h2, threshold=-1)
        if match is None:
            logger.info("Qingxiao H2 post-release score unavailable, skip R")
            return False
        score = match.confidence
        logger.info("Qingxiao H2 post-release elapsed=%.2f h2=%.3f consumed=%s",
                    time.monotonic() - start, score, score < self.HEAVY_THRESHOLD)
        return score < self.HEAVY_THRESHOLD

    def follow_up_liberation(self):
        # Later hits can finish charging R after the heavy icon disappears.
        def ready_to_cast():
            return self.task.in_team()[:2] == (True, self.index) and self.liberation_available()

        ready = self.task.use_liberation and ready_to_cast()
        if self.task.use_liberation and not ready:
            logger.info("Qingxiao after H2 waiting for liberation up to 1.5s")
            ready = self.task.wait_until(ready_to_cast, time_out=1.5)
        cast = bool(ready and self.click_liberation())
        logger.info("Qingxiao after H2 liberation_enabled=%s ready=%s cast=%s",
                    self.task.use_liberation, bool(ready), cast)
        # The landing animation can hide the party even when R was unavailable.
        self.task.wait_until(lambda: self.task.in_team()[0], time_out=1.0)

    def enhanced_resonance_available(self):
        return bool(self.task.find_one(Labels.qingxiao_e, threshold=0.7))

    def cast_enhanced_resonance(self):
        if not self.enhanced_resonance_available():
            return False
        return self.click_resonance(
            has_animation=True,
            animation_min_duration=0.5,
            time_out=1.5,
        )[0]

    def heavy_available(self):
        return (self.task.find_one(Labels.qingxiao_h2, threshold=self.HEAVY_THRESHOLD)
                or self.task.find_one(Labels.qingxiao_h1, threshold=self.HEAVY_THRESHOLD))

    def handle_heavy(self, is_h2):
        start = time.time()
        self.task.mouse_down()
        try:
            while self.time_elapsed_accounting_for_freeze(start) < self.HEAVY_TIMEOUT:
                self.task.next_frame()
                if (is_h2 and not self.task.in_team()[0]) or self.heavy_available():
                    continue
                self.sleep(self.HEAVY_CONFIRM)
                self.task.next_frame()
                if (not is_h2 or self.task.in_team()[0]) and not self.heavy_available():
                    return True
            return False
        finally:
            self.task.mouse_up()
            self.sleep(0.01)
