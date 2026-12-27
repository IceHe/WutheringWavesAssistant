import time
import cv2
import numpy as np

from ..compat import color_range_to_bound
from .BaseChar import BaseChar, RESONANCE_STILL_READY_TIME_OUT, SwitchPriority


class Carlotta(BaseChar):
    LIBERATION_INPUT_TIMEOUT = 0.4
    CLICK_DURING_LIBERATION_CONFIRMATION = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.switch_lock = -1
        self.press_w = -1
        self.char_zhezhi = None
        self.forte = 0
        self.continue_liberation = False
        self.liberation_ready = False

    def reset_state(self):
        super().reset_state()
        self.switch_lock = -1
        self.press_w = -1
        self.char_zhezhi = None
        self.forte = 0
        self.continue_liberation = False
        self.liberation_ready = False

    def do_perform(self):
        if self.press_w == -1:
            self.decide_teammate()
        if self.char_zhezhi is not None:
            return self.do_perform_interlock()
        self.bullet = 0
        if self.has_intro:
            self.logger.debug('has_intro wait click 1.3 sec')
            self.bullet = 1
            self.continues_normal_attack(1.3)
        if self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
            return self.switch_next_char()
        if self.liberation_available() and not self.need_fast_perform():
            if self.fire_liberation_chain(self.click_liberation_1):
                self.click_echo()
                self.switch_lock = time.time()
                return self.switch_next_char()
        if self.resonance_available():
            if self.bullet == 0:
                self.heavy_attack()
            if self.click_resonance()[0]:
                return self.switch_next_char()
        if self.click_echo():
            return self.switch_next_char()
        self.continues_normal_attack(0.31)
        self.switch_next_char()

    def fire_liberation_chain(self, cast):
        last_cast = None
        started = time.time()
        while self.liberation_available() and self.time_elapsed_accounting_for_freeze(started) < 10:
            if last_cast is not None and time.time() - last_cast > 0.5 and self.flying():
                self.shorekeeper_auto_dodge()
            if not cast():
                break
            last_cast = time.time()
            self.check_combat()
        return last_cast is not None

    def click_liberation_1(self):
        if self.press_w != 1:
            return self.click_liberation()
        self.task.send_key_down(key='w')
        try:
            return self.click_liberation()
        finally:
            self.task.send_key_up(key='w')

    def click_resonance(self, post_sleep=0, has_animation=False, send_click=True, animation_min_duration=0,
                        check_cd=False, time_out=0):
        clicked = False
        self.logger.debug(f'click_resonance start')
        last_click = 0
        last_op = 'click'
        resonance_click_time = 0
        animated = False
        start = time.time()
        while True:
            if time.time() - start > (time_out or RESONANCE_STILL_READY_TIME_OUT):
                self.task.in_liberation = False
                break
            self.check_combat()
            now = time.time()
            current_resonance = self.current_resonance()
            self.logger.debug(f'click_resonance break percent {current_resonance}')
            if self.has_cd('resonance'):
                self.logger.debug(f'click_resonance not available break')
                break
            self.logger.debug(f'click_resonance resonance_available click {current_resonance}')

            if now - last_click > 0.1:
                if send_click and (current_resonance == 0 or last_op == 'resonance'):
                    self.task.click()
                    last_op = 'click'
                    continue
                if current_resonance > 0 and self.resonance_available():
                    if resonance_click_time == 0:
                        clicked = True
                        resonance_click_time = now
                        self.record_resonance_use()
                    last_op = 'resonance'
                    self.send_resonance_key()
                    if has_animation:  # sleep if there will be an animation like Jinhsi
                        self.sleep(0.2, check_combat=False)
                last_click = now
            if self.task.skip_combat_check or self.task.in_liberation:
                self.task.next_frame()
        self.task.in_liberation = False
        if clicked:
            self.sleep(post_sleep)
        duration = time.time() - resonance_click_time if resonance_click_time != 0 else 0
        self.logger.debug(f'click_resonance end clicked {clicked} duration {duration} animated {animated}')
        return clicked, duration, animated

    def echo_available(self):
        if self.is_current_char:
            return not self.has_cd('echo')
        else:
            return not self.task.has_cd('echo', self.index)

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        if self.press_w == -1:
            self.decide_teammate()
        if has_intro and current_char and current_char.char_name in {'char_zhezhi'}:
            return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)

    def decide_teammate(self):
        from .Zhezhi import Zhezhi
        self.press_w = 0
        if self.task.name and self.task.name == "🌀 Farm 4C Echo in Dungeon/World":
            self.press_w = 1
        elif char := self.task.has_char(Zhezhi):
            self.char_zhezhi = char
            self.char_zhezhi.char_carlotta = self

    def get_forte(self):
        if self.is_mouse_forte_full():
            return 4
        box = self.task.box_of_screen_scaled(5120, 2880, 2164, 2670, 2900, 2680, name='carlotta_forte', hcenter=True)
        self.forte = self.calculate_forte_num(carlotta_forte_color, box, 4, 9, 11, 100)
        return self.forte

    def get_ready(self):
        self.logger.debug(f'carlotta_state :{self.forte},{self.resonance_available()}')
        return (self.forte > 2) or (self.resonance_available() and self.forte > 0) or self.liberation_ready

    def do_perform_interlock(self):
        self.bullet = 0
        if self.has_intro:
            self.bullet = 1
            self.continues_normal_attack(1.3)
            if self.check_outro() in {'char_zhezhi'}:
                self.do_perform_outro()
                return self.switch_next_char()
        if self.get_forte() < 4 and self.resonance_available() and not self.liberation_ready:
            if self.bullet == 0:
                self.heavy_attack()
            if self.click_resonance()[0]:
                self.forte += 2
                self.switch_lock = time.time()
                return self.switch_next_char()
        if self.get_ready():
            self.continue_liberation = False
        if self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
            self.liberation_ready = True
            return self.switch_next_char()
        if self.liberation_available() and self.continue_liberation:
            if self.fire_liberation_chain(self.click_liberation):
                self.continue_liberation = False
                self.liberation_ready = False
        if self.echo_available():
            self.click_echo()
        self.continues_normal_attack(0.31)
        self.switch_next_char()

    def do_perform_outro(self):
        res = True
        self.char_zhezhi.forte = 0
        self.get_forte()
        if not self.liberation_ready:
            while not self.is_mouse_forte_full():
                if self.resonance_available():
                    self.click_resonance()
                else:
                    self.click_with_interval()
                if self.time_elapsed_accounting_for_freeze(self.last_perform) > 6:
                    break
                self.check_combat()
        if self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
            self.liberation_ready = True
            self.forte = 0
        self.check_combat()
        self._liberation_available = False
        self._resonance_available = False
        click = False
        liber = False
        if self.liberation_ready:
            while self.time_elapsed_accounting_for_freeze(self.last_perform) < 14:
                if self.liberation_available() and not liber:
                    liber = self.fire_liberation_chain(self.click_liberation)
                    if liber:
                        self.liberation_ready = False
                        self.forte = 0
                        self.sleep(0.2)
                if self.click_resonance()[0]:
                    self.continues_normal_attack(0.8)
                    self.forte += 1
                    click = True
                self.click_with_interval(0.1)
                if not self.liberation_available() and not self.resonance_available() and click:
                    break
                self.check_combat()
        if self.click_echo(time_out=2):
            self.switch_lock = time.time()
        self.continue_liberation = not liber

    def wait_switch(self):
        if self.has_intro and self.time_elapsed_accounting_for_freeze(self.switch_lock, True) < 2.5:
            return True
        return False

    def judge_frequncy_and_amplitude(self, gray, min_freq, max_freq, min_amp):
        height, width = gray.shape[:]
        if height == 0 or width < 64 or not np.array_equal(np.unique(gray), [0, 255]):
            return 0

        profile = np.sum(gray == 255, axis=0).astype(np.float32)
        profile -= np.mean(profile)
        n = np.abs(np.fft.fft(profile))
        amplitude = 0
        frequncy = 0
        i = 1
        while i < width:
            if n[i] > amplitude:
                amplitude = n[i]
                frequncy = i
            i += 1
        self.logger.info(f'forte with freq {frequncy} & amp {amplitude}')
        return (min_freq <= frequncy <= max_freq) or amplitude >= min_amp

    def calculate_forte_num(self, forte_color, box, num=1, min_freq=39, max_freq=41, min_amp=50):
        cropped = box.crop_frame(self.task.frame)
        lower_bound, upper_bound = color_range_to_bound(forte_color)
        image = cv2.inRange(cropped, lower_bound, upper_bound)

        forte = 0
        height, width = image.shape
        step = int(width / num)

        forte = num
        left = step * (forte - 1)
        while forte > 0:
            gray = image[:, left:left + step]
            score = self.judge_frequncy_and_amplitude(gray, min_freq, max_freq, min_amp)
            if score:
                break
            left -= step
            forte -= 1
        self.logger.info(f'Frequncy analysis with forte {forte}')
        return forte

    def shorekeeper_auto_dodge(self):
        from .ShoreKeeper import ShoreKeeper
        for i, char in enumerate(self.task.chars):
            if isinstance(char, ShoreKeeper):
                return char.auto_dodge(condition=self.flying)


carlotta_forte_color = {
    'r': (70, 100),  # Red range
    'g': (195, 225),  # Green range
    'b': (235, 255)  # Blue range
}  # 85,209,251
