import time

from .BaseChar import BaseChar


class Xiangliyao(BaseChar):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.liberation_time = 0

    def do_perform(self):
        self.wait_down()
        if self.click_liberation():
            self.liberation_time = time.time()
        if self.still_in_liberation():
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and self.still_in_liberation():
                if self.click_resonance(send_click=True)[0] or self.is_con_full():
                    break
                self.continues_normal_attack(0.5, until_con_full=True)
        elif self.echo_available():
            self.logger.debug('click_echo')
            self.click_echo()
        else:
            self.click_resonance(send_click=True)
        self.switch_next_char()

    def still_in_liberation(self):
        return self.time_elapsed_accounting_for_freeze(self.liberation_time) < 25
