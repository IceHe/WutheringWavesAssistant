import time
from .BaseChar import BaseChar, SwitchPriority

class Lucy(BaseChar):
    FORTE_TIMEOUT = 8.5
    LIB_CD_WAIT = 1.5
    NORMAL_ATTACK_DURATION = 0.1
    HEAVY_ATTACK_DURATION = 0.4
    CLICK_INTERVAL = 0.1
    ENHANCED_HEAVY_INTERVAL = 0.2
    LIB_CLICK_COUNT = 11 #包含冗余点击

    def do_perform(self):
        # 切入时立即执行处决（协同角色已关闭自动处决）
        self.task.f_break()
        if not self.is_forte_full():
            self.perform_standard()
        self.perform_liberation()
        return self.switch_next_char()

    def perform_standard(self):
        """标准攒能量流程"""
        if self.is_forte_full():
            self.logger.info("Lucy forte is already full, skip standard build-up.")
            return False

        start_time = time.time()
        while not self.is_forte_full():
            # 防卡死超时机制
            if time.time() - start_time > self.FORTE_TIMEOUT:
                self.logger.warning("Lucy failed to fill forte, timeout reached.")
                break

            if self.resonance_available():
                self.click_resonance()

            self.heavy_attack(self.HEAVY_ATTACK_DURATION)

            if self.resonance_available():
                self.click_resonance()

        self.continues_normal_attack(self.NORMAL_ATTACK_DURATION)
        return True

    def perform_liberation(self):
        """大招释放及后续连击流程"""
        if self.resonance_available():
            self.click_resonance()
        self.f_break()
        self.perform_enhanced_heavy()

        if not self.is_mouse_forte_full():
            self.continues_click_until(self.is_mouse_forte_full, time_out=6)
        if self.is_mouse_forte_full():
            self.task.mouse_down()
            try:
                self.sleep(2.5, check_combat=False)
            finally:
                self.task.mouse_up()
            self.sleep(0.1)
            self.task.wait_until(self.liberation_available, time_out=2)
        if self.echo_available():
            self.click_echo(time_out=0)

        if self.liberation_available() and self.click_liberation(send_click=True, wait_if_cd_ready=self.LIB_CD_WAIT):
            self.logger.info('Lucy perform lib: Started')
            for _ in range(self.LIB_CLICK_COUNT):
                self.click()
                self.sleep(self.CLICK_INTERVAL, check_combat=False)
            self.logger.info('Lucy perform lib: Ended')
        else:
            self.logger.debug("Liberation not available, skipping.")

        return True

    def perform_enhanced_heavy(self):
        """强化重击执行逻辑"""
        if self.is_mouse_forte_full():
            self.heavy_attack(self.HEAVY_ATTACK_DURATION)
            self.logger.info('Lucy perform enhanced heavy attack 1')
            self.sleep(self.ENHANCED_HEAVY_INTERVAL, check_combat=False)

            self.heavy_attack(self.HEAVY_ATTACK_DURATION)
            self.logger.info('Lucy perform enhanced heavy attack 2')

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        if has_intro and current_char and current_char.char_name in {'char_rebecca'}:
            return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)
