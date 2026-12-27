import logging
from functools import lru_cache
import re
import time
from decimal import Decimal, ROUND_DOWN, ROUND_UP

import cv2
import numpy as np

from .characters.BaseChar import BaseChar, SwitchPriority
from .progress import CombatStats
from .compat import binarize_for_matching, isolate_dim_text_to_black, isolate_white_text_to_black, text_white_color

logger = logging.getLogger(__name__)
cd_regex = re.compile(r'\d{1,2}\.\d')


class NotInCombatException(Exception):
    """A character action could not continue on the current combat screen."""


@lru_cache(maxsize=8)
def _con_ring_geometry(h, w):
    # Pixel positions and angle bins depend only on the HUD crop size.
    center_y, center_x = (h - 1) / 2, (w - 1) / 2
    yy, xx = np.mgrid[0:h, 0:w]
    distance = np.hypot(yy - center_y, xx - center_x)
    band = (distance >= h * CON_RING_INNER_RATIO) & (distance <= h * CON_RING_OUTER_RATIO + 1)
    angles = (np.degrees(np.arctan2(xx - center_x, center_y - yy)) + 360) % 360
    bin_size = 360 / CON_ANGLE_BINS
    return band, (angles / bin_size).astype(int) % CON_ANGLE_BINS


class CombatWarmup:
    """One opening rotation, shared across worker restarts in the same encounter."""

    def __init__(self):
        self.started = time.monotonic()
        self.completed = False
        self.visited = set()
        self.stats = CombatStats()
        self.stats.team["openings"] = 1

    @property
    def active(self):
        if not self.completed and time.monotonic() - self.started >= 20:
            self.finish("20s timeout")
        return not self.completed

    def finish(self, reason):
        self.completed = True
        logger.info("OKWW warmup complete: %s", reason)

    def switched(self, current, target, full_con, team):
        if not self.active:
            return
        self.visited.add(current.index)
        if current.is_healer and full_con:
            self.finish("healer outro")
        elif target.is_main_dps and current.is_sub_dps and full_con:
            self.finish("sub DPS outro to main DPS")
        elif target.is_main_dps and all(c.index in self.visited for c in team if c is not None):
            self.finish("full rotation")


class Rotation:
    warmup: CombatWarmup | None = None

    @property
    def warming_up(self):
        return self.warmup is not None and self.warmup.active

    CD_OCR_REFERENCE_ASPECT_RATIO = 16 / 9
    CD_OCR_SLOTS = (
        ('resonance', 0.82, 0.86),
        ('echo', 0.86, 0.91),
        ('liberation', 0.91, 0.97),
    )

    def add_freeze_duration(self, start, duration=-1.0, freeze_time=0.1):
        """添加冻结持续时间。用于精确计算技能冷却等。

        Args:
            start (float): 冻结开始时间。
            duration (float, optional): 冻结持续时间。如果为-1.0, 则根据当前时间计算。默认为 -1.0。
            freeze_time (float, optional): 认为发生冻结的最小持续时间。默认为 0.1。
        """
        if duration < 0:
            duration = time.time() - start
        if start > 0 and duration > freeze_time:
            current_time = time.time()
            self.freeze_durations = [item for item in self.freeze_durations if item[0] > current_time - 60]
            self.freeze_durations.append((start, duration, freeze_time))

    def time_elapsed_accounting_for_freeze(self, start, intro_motion_freeze=False):
        """计算扣除冻结时间后经过的时间。

        Args:
            start (float): 开始时间戳。
            intro_motion_freeze (bool, optional): 是否考虑角色入场动画的特殊冻结。默认为 False。

        Returns:
            float: 扣除冻结后实际经过的时间 (秒)。
        """
        if start < 0:
            return 10000
        to_minus = 0
        for freeze_start, duration, freeze_time in self.freeze_durations:
            if start < freeze_start:
                if intro_motion_freeze:
                    if freeze_time == -100:
                        freeze_time = 0
                elif freeze_time == -100:
                    continue
                to_minus += duration - freeze_time
        if to_minus != 0:
            self.log_debug(f'time_elapsed_accounting_for_freeze to_minus {to_minus}')
        return time.time() - start - to_minus

    def refresh_cd(self):
        current = self.get_current_char()
        if current is None or not self.in_team()[0]:
            return
        index = current.index
        previous = self.cds.get(index)
        if previous and time.time() - previous['time'] < 0.35:
            return
        cds = self.cds.get(index)
        if cds is None:
            cds = {}
            self.cds[index] = cds
        cds['time'] = time.time()
        cds['resonance'] = 0
        cds['liberation'] = 0
        cds['echo'] = 0
        cd_x = self._cd_ocr_relative_x
        texts = self._cd_ocr_text(cd_x(0.82), 0.86, cd_x(0.97), 0.93)
        resonance_boundary = self.width_of_screen(cd_x(0.86))
        liberation_boundary = self.width_of_screen(cd_x(0.91))
        crossed_slots = set()
        for text in texts:
            left = text.x
            right = left + max(0, getattr(text, 'width', 0))
            if left < resonance_boundary < right or left < liberation_boundary < right:
                for slot_name, slot_x1, slot_x2 in self.CD_OCR_SLOTS:
                    if left < self.width_of_screen(cd_x(slot_x2)) and right > self.width_of_screen(cd_x(slot_x1)):
                        crossed_slots.add(slot_name)
                continue
            cd = convert_cd(text)
            if left < resonance_boundary:
                cds['resonance'] = cd
            elif left > liberation_boundary:
                cds['liberation'] = cd
            else:
                cds['echo'] = cd
        slot_processor = (
            isolate_dim_text_to_black
            if getattr(self, '_cd_dim_text', False)
            else isolate_white_text_to_black
        )
        for slot_name, slot_x1, slot_x2 in self.CD_OCR_SLOTS:
            if slot_name not in crossed_slots:
                continue
            slot_texts = self.ocr(cd_x(slot_x1), 0.86, cd_x(slot_x2), 0.93,
                                  frame_processor=slot_processor, match=cd_regex)
            if slot_texts:
                cds[slot_name] = convert_cd(slot_texts[0])
        self.log_debug(f'cd refreshed: {cds} {time.time() - cds["time"]}')

    def _cd_ocr_text(self, x1, y1, x2, y2):
        """读取 CD 数字: 先按近白阈值, 一个数字都没有时再按暗态阈值补读。

        技能图标冷却时会被整体压暗, CD 数字从纯白降到约 137 灰度(半透明白);
        近白阈值(240)会把它们和背景一起抹掉, 于是 CD 读成 0、技能被误判为可用
        而空按。命中暗态后记住状态, 稳态下每帧仍然只做一次 OCR。
        """
        dim = getattr(self, '_cd_dim_text', False)
        if dim:
            texts = self.ocr(x1, y1, x2, y2,
                             frame_processor=isolate_dim_text_to_black, match=cd_regex)
            if texts:
                return texts
            self._cd_dim_text = False
            return self.ocr(x1, y1, x2, y2,
                            frame_processor=isolate_white_text_to_black, match=cd_regex)
        texts = self.ocr(x1, y1, x2, y2,
                         frame_processor=isolate_white_text_to_black, match=cd_regex)
        if texts:
            return texts
        dim_texts = self.ocr(x1, y1, x2, y2,
                             frame_processor=isolate_dim_text_to_black, match=cd_regex)
        if dim_texts:
            self._cd_dim_text = True
        return dim_texts

    def _cd_ocr_relative_x(self, x):
        """Translate a 16:9 HUD x-coordinate to the current screen width.

        The skill row keeps its size relative to screen height, so ultrawide
        displays add horizontal space outside the 16:9 HUD layout.
        """
        screen_width = self.width_of_screen(1)
        reference_width = min(screen_width, self.height_of_screen(1) * self.CD_OCR_REFERENCE_ASPECT_RATIO)
        return 1 - (1 - x) * reference_width / screen_width

    def get_cd(self, box_name, char_index=None):
        self.refresh_cd()
        if char_index is None:
            current = self.get_current_char()
            if current is None:
                return 0
            char_index = current.index
        if cds := self.cds.get(char_index):
            time_elapsed = self.time_elapsed_accounting_for_freeze(cds['time'])
            return max(0, cds.get(box_name, 0) - time_elapsed)
        else:
            return 0

    def available(self, name, check_color=True, check_cd=True):
        """检查指定名称的技能或动作是否可用 (通过颜色百分比和冷却时间判断)。

        Args:
            name (str): 技能或动作的名称 (例如 'resonance', 'echo')。

        Returns:
            bool: 如果可用则返回 True, 否则 False。
        """
        if check_color:
            current = self.box_highlighted(name)
        else:
            current = 1
        if current > 0 and (not check_cd or not self.has_cd(name)):
            return True

    def box_highlighted(self, name):
        if name not in self._skill_highlights:
            box = self.get_box_by_name(f'box_{name}')
            self._skill_highlights[name] = int(self.calculate_color_percentage(text_white_color, box) > 0)
        return self._skill_highlights[name]

    def _oldest_switch_target(self, chars):
        chars = [char for char in chars if char is not None]
        if not chars:
            return None
        return min(chars, key=lambda char: (char.last_switch_in_time, char.index))

    def _unbuffed_support_target(self, candidates, allow_healer=True):
        role_order = ('is_healer', 'is_sub_dps') if allow_healer else ('is_sub_dps',)
        for role in role_order:
            target = self._oldest_switch_target([
                char for char in candidates
                if getattr(char, role) and char.buff_time > 0 and not char.has_buff()
            ])
            if target:
                return target
        return None

    def _switch_rule_3_target(self, candidates, allow_healer=True):
        unbuffed_support = self._unbuffed_support_target(candidates, allow_healer)
        if unbuffed_support:
            return unbuffed_support

        main_dps = [char for char in candidates if char.is_main_dps]
        if main_dps:
            return self._oldest_switch_target(main_dps)

        return self._oldest_switch_target(candidates)

    def _target_has_switch_cd(self, char):
        return char.time_elapsed_accounting_for_freeze(char.last_switch_time) <= 1

    def _log_switch_candidate(self, char, priority):
        buff_active = char.has_buff()
        buff_remaining = self._buff_remaining(char) if buff_active else 0
        switch_cd = char.last_switch_time >= 0 and self._target_has_switch_cd(char)
        logger.debug(
            f'switch selection candidate={char} index={char.index} role={char.char_type} '
            f'priority={priority} buff_active={buff_active} buff_remaining={buff_remaining:.2f} '
            f'buff_time={char.buff_time} last_buff_time={char.last_buff_time:.3f} '
            f'switch_cd={switch_cd} last_switch_time={char.last_switch_time:.3f}')

    def _log_switch_choice(self, current_char, target, has_intro, reason):
        logger.info(
            f'switch selection result current={current_char}({current_char.char_type}) '
            f'target={target}({target.char_type}) has_intro={has_intro} reason={reason}')
        return target

    def _buff_remaining(self, char):
        if char.buff_time <= 0 or not char.has_buff():
            return 0
        return max(0, char.buff_time - char.time_elapsed_accounting_for_freeze(char.last_buff_time))

    def _lowest_buff_remaining_target(self, candidates):
        buffers = [char for char in candidates if not char.is_main_dps and char.buff_time > 0]
        if not buffers:
            return None
        return min(buffers, key=lambda char: (self._buff_remaining(char), char.last_switch_in_time, char.index))

    def _unbuffed_non_main_target(self, current_char, candidates):
        if current_char.is_main_dps or current_char.buff_time <= 0:
            return None
        unbuffed_non_main = [
            char for char in candidates
            if not char.is_main_dps and char.buff_time > 0
               and not char.has_buff()
        ]
        return self._oldest_switch_target(unbuffed_non_main)

    def _choose_intro_switch_target(self, candidates):
        unbuffed_support = self._unbuffed_support_target(candidates)
        if unbuffed_support:
            return unbuffed_support

        role_order = ('is_main_dps', 'is_sub_dps', 'is_healer')
        for char_type in role_order:
            target = self._oldest_switch_target([char for char in candidates if getattr(char, char_type)])
            if target:
                return target
        return None

    def _choose_switch_target_by_buff_time(self, current_char, candidates):
        if not candidates:
            return current_char

        if current_char.is_main_dps:
            lowest_buff_remaining = self._lowest_buff_remaining_target(candidates)
            if lowest_buff_remaining:
                return lowest_buff_remaining

        if self._support_chain_limit_reached(current_char):
            main_dps = [char for char in candidates if char.is_main_dps]
            if main_dps:
                return self._oldest_switch_target(main_dps)

        unbuffed_non_main = self._unbuffed_non_main_target(current_char, candidates)
        if unbuffed_non_main:
            return unbuffed_non_main

        if current_char.is_sub_dps or current_char.is_healer:
            main_dps = [char for char in candidates if char.is_main_dps]
            if main_dps:
                return self._oldest_switch_target(main_dps)

        return self._switch_rule_3_target(candidates)

    def _support_chain_limit_reached(self, current_char):
        """True when a support was itself reached by a support-to-support switch without intro.

        Supports only count as buffed after leaving with full concerto. When they keep
        leaving early, unbuffed supports would hand the field to each other and the
        main DPS never gets a turn, so allow one such hand-off and then return.
        """
        return (not current_char.is_main_dps
                and getattr(self, 'support_chain_without_intro', 0) >= MAX_SUPPORT_CHAIN_WITHOUT_INTRO)

    def _record_switch_chain(self, current_char, switch_to, has_intro):
        if has_intro or current_char.is_main_dps or switch_to.is_main_dps:
            self.support_chain_without_intro = 0
        else:
            self.support_chain_without_intro = getattr(self, 'support_chain_without_intro', 0) + 1

    def _choose_switch_target(self, current_char, has_intro, target_low_con=False):
        candidates = [
            char for char in self.chars
            if char is not None and char != current_char and self.is_slot_alive(char.index)
        ]
        if not candidates:
            return current_char

        prioritized_candidates = []
        locked_healers = []
        for char in candidates:
            switch_priority = char.get_switch_priority(current_char=current_char, has_intro=has_intro,
                                                       target_low_con=target_low_con)
            if char.healer_full_con_switch_locked():
                if switch_priority > SwitchPriority.NO:
                    locked_healers.append(char)
                switch_priority = SwitchPriority.NO
            self._log_switch_candidate(char, switch_priority)
            if switch_priority > SwitchPriority.NO:
                prioritized_candidates.append((switch_priority, char))

        if not prioritized_candidates:
            # When the DPS forbids re-entry, two healers can otherwise keep
            # selecting themselves until the entire concerto lockout expires.
            if locked_healers and current_char.is_healer and not has_intro:
                if time.time() - current_char.last_switch_in_time < 2.5:
                    locked_healers = []
                else:
                    locked_healers = [char for char in locked_healers if not self._target_has_switch_cd(char)]
            if locked_healers:
                target = min(locked_healers, key=lambda char: (
                    char.HEALER_FULL_CON_SWITCH_LOCKOUT
                    - char.time_elapsed_accounting_for_freeze(char.last_full_con_switch_time),
                    char.last_switch_in_time, char.index))
                return self._log_switch_choice(current_char, target, has_intro, 'healer_lockout_fallback')
            return self._log_switch_choice(
                current_char, current_char, has_intro, 'no_candidate_above_no_priority')

        highest_priority = max(priority for priority, _ in prioritized_candidates)
        candidates = [char for priority, char in prioritized_candidates if priority == highest_priority]

        if self.warming_up and current_char.is_main_dps and highest_priority < SwitchPriority.MUST:
            for _, char in prioritized_candidates:
                if (char.is_healer and char.index not in self.warmup.visited
                        and not self._target_has_switch_cd(char)):
                    return self._log_switch_choice(current_char, char, has_intro, "warmup_healer")

        if has_intro:
            if highest_priority >= SwitchPriority.MUST:
                target = self._oldest_switch_target(candidates) or current_char
                return self._log_switch_choice(
                    current_char, target, has_intro, f'priority_{highest_priority}')
            target = self._choose_intro_switch_target(candidates) or current_char
            if target != current_char and not target.is_main_dps and not target.has_buff():
                reason = f'intro_unbuffed_{target.char_type.value.lower()}'
            else:
                reason = 'intro_role_order_main_sub_healer'
            return self._log_switch_choice(current_char, target, has_intro, reason)

        candidates_without_switch_cd = [char for char in candidates if not self._target_has_switch_cd(char)]
        if candidates_without_switch_cd:
            candidates = candidates_without_switch_cd

        target = self._choose_switch_target_by_buff_time(current_char, candidates)
        if self._support_chain_limit_reached(current_char) and target.is_main_dps:
            reason = 'support_chain_limit_return_to_main_dps'
        elif target != current_char and not target.is_main_dps and not target.has_buff():
            reason = f'unbuffed_{target.char_type.value.lower()}'
        elif current_char.is_main_dps and not target.is_main_dps:
            reason = 'lowest_support_buff_remaining'
        elif not current_char.is_main_dps and target.is_main_dps:
            reason = 'support_buffs_active_return_to_main_dps'
        else:
            reason = 'fallback_role_order'
        return self._log_switch_choice(current_char, target, has_intro, reason)

    def _apply_intro_flags(self, current_char, switch_to, has_intro):
        switch_to.has_intro = has_intro
        switch_to.has_sub_dps_intro = has_intro and current_char.is_sub_dps

    def switch_next_char(self, current_char, post_action=None, free_intro=False, target_low_con=False):
        """切换到下一个最优角色。

        Args:
            current_char (BaseChar): 当前角色对象。
            post_action (callable, optional): 切换后执行的动作 (回调函数)。默认为 None。
            free_intro (bool, optional): 是否强制认为拥有入场技 (通常在协奏值满时)。默认为 False。
            target_low_con (bool, optional): 是否优先切换到协奏值较低的角色。默认为 False。
        """
        has_intro = free_intro
        current_con = 0
        self.update_lib_portrait_icon()
        if not has_intro:
            current_con = current_char.get_current_con()
            if current_con > 0.8 and current_con != 1:
                logger.info(f'switch_next_char current_con {current_con:.2f} almost full, sleep and check again')
                self.sleep(0.05)
                self.next_frame()
                current_con = current_char.get_current_con()
            if current_con == 1:
                has_intro = True

        switch_to = self._choose_switch_target(current_char, has_intro, target_low_con=target_low_con)
        if not switch_to or switch_to == current_char:
            logger.warning(f"{current_char} can't find next char to switch to, performing too fast add a normal attack")
            current_char.continues_normal_attack(0.2)
            return
        self._apply_intro_flags(current_char, switch_to, has_intro)
        logger.info(
            f'switch_next_char {current_char}({current_char.char_type}) -> {switch_to}({switch_to.char_type}) '
            f'has_intro {switch_to.has_intro} has_sub_dps_intro {switch_to.has_sub_dps_intro} '
            f'current_con {current_con}')
        # if self.debug:
        #     self.screenshot(f'switch_next_char_{current_con}')
        from .characters.ShoreKeeper import ShoreKeeper
        last_click = 0
        start = time.time()
        while True:
            in_team, current_index, _ = self.in_team()
            already_switched = in_team and current_index == switch_to.index
            if not already_switched and not (isinstance(switch_to, ShoreKeeper) and has_intro):
                self.check_combat()
                in_team, current_index, _ = self.in_team()
                already_switched = in_team and current_index == switch_to.index
            now = time.time()
            if now - start > 10:
                self.raise_not_in_combat('failed switch chars')
            if in_team and current_index == current_char.index:
                self.update_lib_portrait_icon()
                if not has_intro and current_char.is_con_full():
                    self.next_frame()
                    if self.in_team()[1] != current_char.index:
                        continue
                    if current_char.is_con_full():
                        has_intro = True
                        switch_to = self._choose_switch_target(current_char, has_intro,
                                                               target_low_con=target_low_con)
                        if not switch_to or switch_to == current_char:
                            logger.warning(
                                f"{current_char} can't find next char to switch to after intro "
                                f"refresh, performing too fast add a normal attack")
                            current_char.continues_normal_attack(0.2)
                            return
                        logger.info(
                            f'switch_next_char refreshed target after intro became available: '
                            f'{switch_to}')
                self._apply_intro_flags(current_char, switch_to, has_intro)
                if has_intro:
                    current_char.f_break(check_f_on_switch=True)
            if not already_switched:
                if switch_to.wait_switch():
                    self.click()
                    self.sleep(0.1)
                    continue
                if now - last_click > 0.1:
                    self.send_key(switch_to.index + 1)
                    self.sleep(0.001)
                    last_click = now
                    self.log_debug('switch not detected, send click')
                    self.click()
                    self.sleep(0.001)
                in_team, current_index, _ = self.in_team()
            if not in_team:
                logger.info(f'not in team while switching chars_{current_char}_to_{switch_to} {now - start}')
                # if self.debug:
                #     self.screenshot(f'not in team while switching chars_{current_char}_to_{switch_to} {now - start}')
                # Intro animations can briefly hide the whole party HUD.
                # Wait for it to return before deciding that combat ended.
                if now - start > 5:
                    self.raise_not_in_combat(
                        f'switch too long failed chars_{current_char}_to_{switch_to}, {now - start}')
                self.next_frame()
                continue
            if current_index == switch_to.index:
                self.in_liberation = False
                if not has_intro:
                    current_char.f_break(check_f_on_switch=True)
                if self.warmup is not None:
                    self.warmup.stats.event("switch")
                    self.warmup.switched(current_char, switch_to, has_intro and not free_intro, self.chars)
                self._record_switch_chain(current_char, switch_to, has_intro)
                current_char.switch_out(con_full=has_intro)
                switch_to.is_current_char = True
                switch_to.last_switch_in_time = time.time()
                if has_intro:
                    current_time = time.time()
                    self.add_freeze_duration(current_time, switch_to.intro_motion_freeze_duration, -100)
                    current_char.last_outro_time = current_time
                break
            self.next_frame()

        if post_action:
            logger.debug(f'post_action {post_action}')
            post_action(switch_to, has_intro)
        logger.info(f'switch_next_char end {(current_char.last_switch_time - start):.3f}s')

    def find_mouse_forte(self):
        return self.find_one('mouse_forte', horizontal_variance=0.025, vertical_variance=0.015, threshold=0.6,
                             frame_processor=binarize_for_matching)

    def find_e_forte(self):
        return self.find_one('e_forte', horizontal_variance=0.025, threshold=0.6,
                             frame_processor=lambda img: binarize_for_matching(img, 220))

    def get_liberation_key(self):
        """获取共鸣解放技能的按键。

        Returns:
            str: 共鸣解放技能的按键字符串。
        """
        return self.key_config['Liberation Key']

    def get_echo_key(self):
        """获取声骸技能的按键。

        Returns:
            str: 声骸技能的按键字符串。
        """
        return self.key_config['Echo Key']

    def get_resonance_key(self):
        """获取共鸣技能的按键。

        Returns:
            str: 共鸣技能的按键字符串。
        """
        return self.key_config['Resonance Key']

    def has_cd(self, box_name, char_index=None):
        """检查指定UI区域是否处于冷却状态 (通过检测特定颜色的点和数字)。

        Args:
            box_name (str): UI区域的名称 (例如 'resonance', 'echo', 'liberation')。

        Returns:
            bool: 如果在冷却中则返回 True, 否则 False。
        """
        return self.get_cd(box_name, char_index) > 0.2

    def get_current_char(self, raise_exception=False) -> BaseChar:
        """获取当前操作的角色对象。

        Args:
            raise_exception (bool, optional): 如果找不到当前角色是否抛出异常。默认为 True。

        Returns:
            BaseChar: 当前角色对象 (`BaseChar`) 或 None。
        """
        for char in self.chars:
            if char and char.is_current_char:
                return char
        if raise_exception and not self.in_team()[0]:
            self.raise_not_in_combat('can find current char!!')
        # self.load_chars()
        return None

    def has_short_action(self):
        """是否有短动作条"""
        return self.find_one(self.get_target_names()[0], box='target_box_short', threshold=0.6)

    def has_char(self, char_cls):
        for char in self.chars:
            if isinstance(char, char_cls):
                return char

    def is_con_full(self):
        """检查当前角色的协奏值是否已满。

        Returns:
            bool: 如果协奏值已满则返回 True, 否则 False。
        """
        return self.get_current_con() == 1

    def _ensure_ring_index(self):
        """确保当前角色协奏值环的颜色索引已识别。

        Returns:
            int: 协奏值环的颜色索引。
        """
        current = self.get_current_char()
        if current is None:
            return -1
        if current.ring_index < 0:
            box = self.get_con_box()

            best_index = -1
            best_percentage = 0
            for i in range(len(con_colors)):
                percent = self.calculate_color_percentage(con_colors[i], box)
                if percent > best_percentage:
                    best_percentage = percent
                    best_index = i
            current.ring_index = best_index
            self.log_debug(
                f'_ensure_ring_index {current} to {current.ring_index}')
        return current.ring_index

    def get_con_box(self):
        """获取协奏值能量环的UI区域盒子对象。

        Returns:
            Box: 盒子对象。
        """
        return self.box_of_screen_scaled(3840, 2160, 1431, 1942, 1557, 2068, name='con_full',
                                         hcenter=True)

    def get_current_con(self):
        """获取当前角色的协奏值百分比。

        The concerto bar is a coloured arc on a grey track. It does not fill as a
        single clockwise sweep, so the value is the share of the ring's angle
        covered by element-coloured pixels. This needs no per-resolution
        calibration and counts short arcs that a minimum-area filter would drop.

        Returns:
            float: 协奏值百分比 (0.0 到 1.0)。只有整圈都被覆盖时才返回 1。
        """
        box = self.get_con_box()
        target_index = self._ensure_ring_index()
        percent = self.measure_con_arc(box.crop_frame(self.frame), target_index)
        box.confidence = percent
        self.draw_boxes(f'is_con_full_{self}', box)
        return percent

    def measure_con_arc(self, image, ring_index):
        """Return the fraction (0..1) of the concerto ring covered by its element colour.

        Args:
            image (numpy.ndarray): BGR crop of the con box (``get_con_box``).
            ring_index (int): Index into ``con_colors`` / ``Elements``.
        """
        if image is None or image.size == 0 or ring_index < 0:
            return 0
        h, w = image.shape[:2]
        band, bins = _con_ring_geometry(h, w)
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        hue_diff = np.abs(hsv[..., 0].astype(np.int16) - con_hues[ring_index])
        hue_diff = np.minimum(hue_diff, 180 - hue_diff)
        mask = (band & (hue_diff <= CON_HUE_TOLERANCE) & (hsv[..., 1] >= CON_MIN_SATURATION)
                & (hsv[..., 2] >= CON_MIN_VALUE))
        counts = np.bincount(bins[mask], minlength=CON_ANGLE_BINS)
        covered = counts >= CON_MIN_PIXELS_PER_BIN
        if covered.all():
            return 1
        if not covered.any():
            return 0
        # Bridge single-bin gaps left by the white tick marks crossing the ring.
        bridged = covered.copy()
        for i in range(CON_ANGLE_BINS):
            if not covered[i] and covered[i - 1] and covered[(i + 1) % CON_ANGLE_BINS]:
                bridged[i] = True
        if bridged.all():
            return 1
        return min(float(bridged.sum()) / CON_ANGLE_BINS, 0.99)

    def update_lib_portrait_icon(self):
        # self.ensure_con_lib_boxes()
        for i in range(len(self.chars)):
            char_index = i + 1
            char = self.chars[i]
            if char and not char.is_current_char and char.ring_index >= 0 and not char._liberation_available:
                box = self.get_box_by_name("lib_mark_char_{}".format(char_index))
                match = self.find_one(lib_ready_templates[char.ring_index], box=box, threshold=0.8)
                if match:
                    char._liberation_available = True
                    self.log_debug('checking liberation_available by template {} {}'.format(char, match))


con_colors = [
    {
        'r': (205, 235),
        'g': (190, 222),  # for yellow spectro
        'b': (90, 130)
    },
    {
        'r': (150, 190),  # Red range
        'g': (95, 140),  # Green range for purple electric
        'b': (210, 249)  # Blue range
    },
    {
        'r': (200, 230),  # Red range
        'g': (100, 130),  # Green range    for red fire
        'b': (75, 105)  # Blue range
    },
    {
        'r': (60, 95),  # Red range
        'g': (150, 180),  # Green range    for blue ice
        'b': (210, 245)  # Blue range
    },
    {
        'r': (70, 110),  # Red range
        'g': (215, 250),  # Green range    for green wind
        'b': (155, 190)  # Blue range
    },
    {
        'r': (190, 220),  # Red range
        'g': (65, 105),  # Green range    for havoc
        'b': (145, 175)  # Blue range
    }
]

def _con_color_hue(color_range):
    center = np.uint8([[[sum(color_range['b']) // 2, sum(color_range['g']) // 2, sum(color_range['r']) // 2]]])
    return int(cv2.cvtColor(center, cv2.COLOR_BGR2HSV)[0, 0, 0])


con_hues = [_con_color_hue(color_range) for color_range in con_colors]  # OpenCV hue (0-179) per element
MAX_SUPPORT_CHAIN_WITHOUT_INTRO = 1  # support-to-support switches without intro before returning to main DPS
CON_RING_INNER_RATIO = 0.35119  # ring band radius as a fraction of the con box height
CON_RING_OUTER_RATIO = 0.42261
CON_ANGLE_BINS = 72  # 5 degrees per bin
CON_HUE_TOLERANCE = 8
CON_MIN_SATURATION = 100  # filled arc ~130-160; the empty grey track is ~40-65
CON_MIN_VALUE = 170  # filled arc ~215-235; the empty track is ~120-170
CON_MIN_PIXELS_PER_BIN = 3

lib_ready_templates = [
    'lib_ready_spectro',  # 3
    'lib_ready_electric',  # 3
    'lib_ready_fire',  # 2
    'lib_ready_ice',  # 2
    'lib_ready_wind',  # 1
    'lib_ready_havoc',  # 3
]


def convert_cd(text):
    """
    Strips a string to only keep the first part that matches the regex pattern.
    Args:
      text: The input string.
      pattern: The regex pattern to match.
    Returns:
      The first matching substring, or None if no match is found.
    """
    try:
        return float(text.name)
    except ValueError:
        match = re.search(cd_regex, text.name)
        if match:
            return float(match.group(0))
        else:
            return 1
