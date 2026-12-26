import time

from ..labels import Labels
from .BaseChar import BaseChar, SwitchPriority


class Suisui(BaseChar):
    ATTACK_INTERVAL = 0.1
    FORTE_TIMEOUT = 4.0
    CONCERTO_TIMEOUT = 2.0
    FORTE3_SWITCH_LOCKOUT = 16.0
    MAIN_DPS_FORTE3_SWITCH_LOCKOUT = 32

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_forte3_switch = -1
        self.should_heavy = False

    def reset_state(self):
        super().reset_state()
        self.last_forte3_switch = -1
        self.should_heavy = False

    def do_perform(self):
        if not self.should_heavy:
            self.should_heavy = self.has_intro
        self.perform_forte3_rotation()
        self.switch_next_char()

    def perform_forte3_rotation(self):
        start = time.time()
        if self.should_heavy:
            if self.has_intro:
                self.heavy_attack(1.5)
            self.click_resonance()
            self.should_heavy = False
        # Missing HUD templates must not prevent a ready liberation or a switch.
        next_log = 0.0
        forte2_at = None
        while True:
            self.cycle_start()
            self.task.next_frame()
            elapsed = self.time_elapsed_accounting_for_freeze(start)
            f2 = self.match_score(Labels.suisui_forte2)
            f3 = self.match_score(Labels.suisui_forte3)
            e = self.match_score(Labels.suisui_e1)
            con = self.task.get_current_con()
            ready = self.task.use_liberation and self.liberation_available()
            if f2 >= 0.75 and forte2_at is None:
                forte2_at = elapsed
            finish = (f3 >= 0.75 or con == 1 or elapsed >= self.FORTE_TIMEOUT
                      or (forte2_at is not None and elapsed - forte2_at >= 0.7))
            if elapsed >= next_log or finish or e >= 0.8:
                self.logger.info(
                    "Suisui intro=%s elapsed=%.2f forte2=%.3f forte3=%.3f e1=%.3f "
                    "con=%.3f ring=%s liberation_ready=%s",
                    self.has_intro, elapsed, f2, f3, e, con, self.ring_index, ready)
                next_log = elapsed + 1
            if e >= 0.8:
                self.try_e()
                self.task.next_frame()
                ready = self.task.use_liberation and self.liberation_available()
                break
            if finish:
                break
            self.click()
            self.cycle_sleep(self.ATTACK_INTERVAL)

        if ready:
            cast = self.click_liberation(wait_if_cd_ready=0)
            self.logger.info("Suisui liberation cast=%s", cast)
        if con == 1 or (f3 < 0.75 and forte2_at is None):
            return
        start = time.time()
        while self.time_elapsed_accounting_for_freeze(start) < self.CONCERTO_TIMEOUT:
            if self.is_con_full():
                return
            if self.match_score(Labels.suisui_e1) >= 0.8:
                self.try_e()
                return
            self.click(after_sleep=0.1)

    def match_score(self, label):
        match = self.task.find_one(label, threshold=-1)
        return match.confidence if match is not None else -1.0

    def try_e(self):
        # Recheck the refreshed icon before retrying to avoid spamming E.
        for attempt in range(3):
            self.send_resonance_key()
            self.sleep(0.15)
            self.task.next_frame()
            score = self.match_score(Labels.suisui_e1)
            self.logger.info("Suisui E attempt=%d e1_after=%.3f", attempt + 1, score)
            if score < 0.8:
                return

    def switch_out(self, con_full=False):
        super().switch_out(con_full=con_full)
        if con_full:
            self.last_forte3_switch = time.time()

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        since_last = self.time_elapsed_accounting_for_freeze(self.last_forte3_switch)
        if since_last > 40:
            return SwitchPriority.MUST
        elif since_last < self.FORTE3_SWITCH_LOCKOUT:
            return SwitchPriority.NO
        has_main_dps = any(
            char and char != self and char.is_main_dps
            for char in getattr(self.task, 'chars', [])
        )
        if has_main_dps:
            if current_char and current_char.is_main_dps and has_intro:
                return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)
