import time
from .BaseChar import BaseChar, SwitchPriority

class Hiyuki(BaseChar):
    # 在场/阶段总超时 (秒)
    FIELD_TIME_OUT: float = 16.0
    OPENING_TIME_OUT: float = 3.0
    # Linnai BUFF 时长 (秒)
    LINNAI_FIELD_TIME_OUT: float = 18.0
    # hold_liberation 长按的总超时 (秒)
    HOLD_LIB_TIME_OUT: float = 8.0
    # lib1 CD ≤ 此值 (秒) 才进 perform_standard
    STANDARD_LIB_CD_MAX: float = 3.5
    # 入场起手普攻时长 (秒)
    INTRO_NORMAL_ATTACK_TIME: float = 1.0
    # 共鸣后接的普攻时长 (秒)
    POST_RES_NORMAL_ATTACK_TIME: float = 0.3
    # 放完大招后、切人前的 settle (秒)
    POST_LIB_SETTLE: float = 0.5
    # 居合计数达此值才放 lib2 二命以下改为3
    LIB2_KENDO_COUNT: int = 4
    # lib2 CD 等待时间 (秒)
    HOLD_LIB_CD_WAIT: float = 1.5
    # 重击/大招前等"重新锁定敌人(has_long_action2)"的最长等待 (秒): 超时仍未锁上则跳过本次, 不空招
    WAIT_LOCK_TIME_OUT: float = 2.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lib_permission = True
        # 记录 Lib2 居合判定的次数
        self.lib2_count = 0

    def switch_out(self, con_full=False):
        """角色切出时重置状态"""
        super().switch_out(con_full)
        self.lib2_count = 0

    def do_perform(self):
        if self.has_intro:
            self.continues_normal_attack(self.INTRO_NORMAL_ATTACK_TIME)

        if self.has_long_action() and self.task.get_cd('liberation') <= self.STANDARD_LIB_CD_MAX:
            if self.task.warming_up and any(c and c is not self and self.task.is_slot_alive(c.index)
                                           for c in self.task.chars):
                self.perform_opening()
            else:
                self.perform_standard()

        if self.has_long_action2() and self.perform_lib():
            self.sleep(self.POST_LIB_SETTLE)
        self.switch_next_char()

    def perform_opening(self):
        # Skip the long forte/energy wait, but let an available liberation play out.
        while self.has_long_action() and time.time() - self.last_perform < self.OPENING_TIME_OUT:
            if self.liberation_available() and self.click_liberation():
                return
            self.click_echo(time_out=0)
            self.click_resonance(send_click=False, time_out=0)
            self.click(interval=0.1)
            self.sleep(0.05)
        self.logger.info("Hiyuki opening ended after %.2fs", time.time() - self.last_perform)

    def perform_standard(self):
        timeout = self.FIELD_TIME_OUT
        if self.has_intro and self.check_outro() == 'char_linnai':
            timeout = self.LINNAI_FIELD_TIME_OUT

        while self.has_long_action() and self.time_elapsed_accounting_for_freeze(self.last_perform) < timeout:
            self.click_echo(time_out=0)
            if self.liberation_available():
                if self.click_liberation():
                    self.logger.debug('hiyuki perform lib1')
                    return

            if self.is_mouse_forte_full():
                self.task.click(key="right")
                if not self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
                    self.task.next_frame()
                    continue
                if self.task.wait_until(self.liberation_available, post_action=self.click_with_interval, time_out=0.5):
                    if self.click_liberation():
                        self.logger.debug('hiyuki perform lib1')
                        return
            elif not self.click_resonance(send_click=False, time_out=0)[0]:
                if self.fallback_attack():
                    break
            self.sleep(0.05)
            self.task.next_frame()

    def perform_lib(self):
        start = time.time()
        timeout = self.FIELD_TIME_OUT
        if self.has_intro and self.check_outro() == 'char_linnai':
            timeout = self.LINNAI_FIELD_TIME_OUT

        while self.has_long_action2() and self.time_elapsed_accounting_for_freeze(start) < timeout:
            self.f_break()
            self.click_echo(time_out=0)

            is_timeout = self.time_elapsed_accounting_for_freeze(start) >= timeout - 0.5
            if self.lib_permission and self.liberation_available() and (self.lib2_count >= self.LIB2_KENDO_COUNT or is_timeout):
                if self.hold_liberation():
                    self.logger.info(f'hiyuki perform lib2 after heavy (count: {self.lib2_count}, timeout: {is_timeout})')
                    self.lib2_count = 0
                    return True

            if is_timeout:
                break
            if self.lib_heavy_available():
                if not self.wait_locked(self.WAIT_LOCK_TIME_OUT):
                    continue
                if not self.heavy_click_forte(check_fun=self.lib_heavy_available):
                    self.task.next_frame()
                    continue
                self.lib2_count += 1
                self.logger.debug(f"hiyuki heavy count: {self.lib2_count}")
                if self.task.wait_until(self.liberation_available, post_action=self.click, time_out=0.5):
                    if self.wait_locked(self.WAIT_LOCK_TIME_OUT) and self.hold_liberation():
                        self.logger.debug('hiyuki perform lib2 (after heavy)')
                        self.lib2_count = 0
                        return True
                self.sleep(0.1)
            elif self.click_resonance(send_click=False, time_out=0)[0]:
                self.continues_normal_attack(self.POST_RES_NORMAL_ATTACK_TIME)
            elif self.task.find_one('hiyuki_left', threshold=0.5):
                self.click(interval=0.1)
            elif bool(self.task.find_one('hiyuki_right', threshold=0.5)):
                self.task.click(key="right", interval=1.0)
                self.sleep(0.1)
            elif self.fallback_attack():
                return False

            self.sleep(0.05)
            self.task.next_frame()

        # 循环外的兜底判定
        if self.lib_permission and self.liberation_available() and self.wait_locked(self.WAIT_LOCK_TIME_OUT):
            if self.hold_liberation():
                self.logger.warning('hiyuki perform lib2 (final fallback)')
                self.lib2_count = 0
                return True

        return False

    def lib_heavy_available(self):
        return bool(self.task.find_one('hiyuki_lib_forte', threshold=0.7))

    def wait_locked(self, time_out):
        """等到重新锁定敌人(has_long_action2 为真)再返回 True; 等满 time_out 仍未锁上返回 False。

        期间用 post_action=self.click 持续普攻——既维持/重新锁定敌人, 又不空转。
        用于重击/大招前: 避免在"敌人刚死、新敌未锁"的窗口里空放。
        """
        return bool(self.task.wait_until(self.has_long_action2, post_action=self.click, time_out=time_out))

    def hold_liberation(self):
        if (not self.task.use_liberation or self.task.in_team()[:2] != (True, self.index)
                or not self.liberation_available()):
            return False
        key = self.get_liberation_key()
        deadline = time.monotonic() + self.HOLD_LIB_TIME_OUT
        self.task.send_key_down(key)
        try:
            while time.monotonic() < deadline:
                self.task.next_frame()
                if self.task.in_team()[:2] != (True, self.index):
                    break
                if self.task.get_cd('liberation') > self.HOLD_LIB_CD_WAIT:
                    break
        finally:
            self.task.send_key_up(key)

        if not self.task.in_team()[0]:
            start = time.time()
            self.task.in_liberation = True
            try:
                if not self.task.wait_until(lambda: self.task.in_team()[0], time_out=7):
                    self.task.combat_event("R_unknown")
                    self.task.liberation_timeout(self)
                    return False
            finally:
                self.task.in_liberation = False
            self.add_freeze_duration(start, time.time() - start)
        elif self.task.get_cd('liberation') <= self.HOLD_LIB_CD_WAIT:
            self.record_liberation_miss()
            return False
        if self.task.in_team()[:2] != (True, self.index):
            return False
        self.record_liberation_use()
        return True

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        if has_intro and current_char and current_char.char_name in {'char_linnai', 'char_lucilla'}:
            return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)
