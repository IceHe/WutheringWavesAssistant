import ctypes
import logging
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
import win32con
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from src.config.config import CombatBackend
from src.core.color import ColorRule, Color, RuleMode
from src.core.combat.backend import combat_backend, create_combat_system
from src.core.combat.okww.post_message import PostMessageCombatInput
from src.core.combat.okww.rotation import CombatWarmup
from src.core.exceptions import OcrInferenceError, StopError
from src.core.geometry import BBox, AnchorBBox, Align, AnchorPoint, Scaler
from src.core.i18n import I18nText
from src.core.pages import UIOp
from src.core.resonator import TeamMember
from src.core.resource import Icon
from src.core.workflow import NodeContext, AbstractWorkflow
from src.service.common_workflow import RateLimiter
from src.service.explore_combat import Encounter, ExploreCombatDetector, ExploreCombatFrames, OKWWTargetRecovery
from src.util import img_util, img_template_util
from src.util.img_sift_util import SIFTFeatureMatcher

logger = logging.getLogger(__name__)

OKWW_RECHECK_SECONDS = 3.0


# ---------- 修饰键掩码 ----------
MOD_CTRL  = 1 << 0
MOD_SHIFT = 1 << 1
MOD_ALT   = 1 << 2
MOD_WIN   = 1 << 3

MOD_DEFS = {
    "ctrl":  (MOD_CTRL,  [win32con.VK_LCONTROL, win32con.VK_RCONTROL]),
    "shift": (MOD_SHIFT, [win32con.VK_LSHIFT,   win32con.VK_RSHIFT]),
    "alt":   (MOD_ALT,   [win32con.VK_LMENU,    win32con.VK_RMENU]),
    "win":   (MOD_WIN,   [win32con.VK_LWIN,     win32con.VK_RWIN]),
}


class KeyListener:
    def __init__(self, *, event, interval=0.001, reserved_keys=(), reserved_sequences=()):
        self.interval = interval
        self.event = event
        self._running = False
        self._thread = None

        # 单键回调（用户通过 register 注册）
        self._user_callbacks = {}      # vk -> callback(vk, is_down)
        # 组合键主键回调（内部用，与用户回调分离，互不覆盖）
        self._combo_keys = set()       # 已被组合键占用的主键 vk 集合

        self._last_state = {}          # vk -> bool

        self._combos = {}              # (mod_mask, main_vk) -> callback
        self._combo_fired_vks = set()  # 当前已触发的主键 vk，防重复
        self._mod_mask = 0
        self._mod_keys = {}            # vk -> mod 位

        self._lock = threading.Lock()

        # 保留键：register_sequence 不允许绑定到这些 VK（内部 register/register_combo 不受限）
        self._reserved_vks = set()
        self.reserve_keys(*reserved_keys)
        self.reserve_sequences(*reserved_sequences)

    # ---------------- 保留键 ----------------
    def reserve_keys(self, *vks):
        """保留这些 VK，之后 register_sequence 绑定到它们会被跳过并返回 False。

        按 VK 保留，因此会同时拦住该键的所有修饰键组合（如保留 Esc 后 "Ctrl+Esc" 也会被跳过）。
        只影响配置驱动的 register_sequence；内部的 register/register_combo 不受限制。
        """
        self._reserved_vks.update(int(vk) for vk in vks)

    def reserve_sequences(self, *sequences):
        """按 PortableText 字符串保留按键（如 "Esc"、"Ctrl+S"），解析失败的会被忽略。"""
        for sequence in sequences:
            binding = KeyMapper.to_binding(sequence)
            if binding is None:
                logger.warning(f"Reserved shortcut not supported, skipped: {sequence!r}")
                continue
            self._reserved_vks.add(binding.vk)

    def is_reserved(self, vk_or_sequence):
        """判断 VK 或 PortableText 字符串是否已被保留。"""
        if isinstance(vk_or_sequence, str):
            binding = KeyMapper.to_binding(vk_or_sequence)
            return binding is not None and binding.vk in self._reserved_vks
        return int(vk_or_sequence) in self._reserved_vks

    def reserved_vks(self):
        return frozenset(self._reserved_vks)

    # ---------------- 单键注册 ----------------
    def register(self, vk, callback):
        with self._lock:
            self._user_callbacks[vk] = callback
            self._last_state.setdefault(vk, False)

    # ---------------- 修饰键 ----------------
    def _register_modifier(self, vk, mod_bit):
        with self._lock:
            self._mod_keys[vk] = mod_bit
            self._last_state.setdefault(vk, False)

    def _on_modifier(self, vk, down):
        bit = self._mod_keys[vk]
        if down:
            self._mod_mask |= bit
        else:
            self._mod_mask &= ~bit

    def _register_mods_by_name(self, mods):
        mask = 0
        for m in mods:
            m = m.lower()
            if m not in MOD_DEFS:
                raise ValueError(f"不支持的修饰键: {m}")
            bit, vk_list = MOD_DEFS[m]
            mask |= bit
            for vk in vk_list:
                self._register_modifier(vk, bit)
        return mask

    # ---------------- 组合键注册 ----------------
    def register_combo(self, mods, main_vk, callback):
        mod_mask = self._register_mods_by_name(mods)
        with self._lock:
            self._combos[(mod_mask, main_vk)] = callback
            self._combo_keys.add(main_vk)
            self._last_state.setdefault(main_vk, False)

    # ---------------- 热键字符串注册 ----------------
    def register_sequence(self, sequence, callback):
        """注册一个 PortableText 热键（如 "5"、"Ctrl+A"、"F3"）。

        解析失败（不支持的键）只记日志并返回 False，不影响其他绑定。
        callback(vk, True) 只在按下时调用一次；空修饰键的绑定要求真的没有按修饰键。
        """
        binding = KeyMapper.to_binding(sequence)
        if binding is None:
            logger.warning(f"Unsupported shortcut: {sequence!r}")
            return False
        if binding.vk in self._reserved_vks:
            logger.info(f"Shortcut reserved, skipped: {sequence!r}")
            return False

        # 所有修饰键都纳入轮询：否则只绑定 "5" 时，按着 Ctrl 再按 5 也会被当成 "5"
        self._register_mods_by_name(list(MOD_DEFS))
        vk = binding.vk
        self.register_combo(list(binding.mods), vk, lambda: callback(vk, True))
        logger.debug(f"Shortcut bound: {sequence!r} -> vk={vk:#x}, mods={binding.mods}")
        return True

    # ---------------- 统一分发（主循环调用） ----------------
    def _dispatch(self, vk, down):
        # 1) 修饰键
        if vk in self._mod_keys:
            self._on_modifier(vk, down)
            return

        # 2) 组合键主键
        if vk in self._combo_keys:
            if down:
                with self._lock:
                    cb = self._combos.get((self._mod_mask, vk))
                    if cb is not None and vk not in self._combo_fired_vks:
                        self._combo_fired_vks.add(vk)
                    else:
                        cb = None
                if cb is not None:
                    try:
                        cb()
                    except Exception as e:
                        logger.exception(f"[combo callback error] {e}")
            else:
                with self._lock:
                    self._combo_fired_vks.discard(vk)

        # 3) 用户单键回调
        with self._lock:
            user_cb = self._user_callbacks.get(vk)
        if user_cb is not None:
            try:
                user_cb(vk, down)
            except Exception as e:
                logger.exception(f"[user callback error] vk={vk:#x}: {e}")

    # ---------------- 生命周期 ----------------
    def start(self):
        if self._running:
            return
        self._running = True
        with self._lock:
            self._last_state = {vk: False for vk in self._last_state}
            self._mod_mask = 0
            self._combo_fired_vks.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)

    def join(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)

    # ---------------- 主循环 ----------------
    def _loop(self):
        while self._running and self.event.is_set():
            # 收集所有需要轮询的 vk（用户单键 + 修饰键 + 组合键主键）
            with self._lock:
                vks = set(self._user_callbacks) | set(self._mod_keys) | self._combo_keys
                states = dict(self._last_state)

            for vk in vks:
                down = bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
                last = states.get(vk, False)
                if down != last:
                    with self._lock:
                        self._last_state[vk] = down
                    self._dispatch(vk, down)

            time.sleep(self.interval)


@dataclass(frozen=True)
class Binding:
    """一个热键：主键 VK + 修饰键名称（"ctrl"/"shift"/"alt"/"win"）。"""
    vk: int
    mods: tuple[str, ...] = ()


class KeyMapper:
    """QKeySequence PortableText 与 Windows VK 转换"""

    _MOD_NAMES = (
        (Qt.KeyboardModifier.ControlModifier, "ctrl"),
        (Qt.KeyboardModifier.ShiftModifier, "shift"),
        (Qt.KeyboardModifier.AltModifier, "alt"),
        (Qt.KeyboardModifier.MetaModifier, "win"),  # Qt 的 Meta 即 Win 键
    )

    # 非 ASCII 键（Qt key 值与 VK 不一致的）需要显式映射
    _SPECIAL = {
        Qt.Key_Space: 0x20,
        Qt.Key_Tab: 0x09,
        Qt.Key_Return: 0x0D,
        Qt.Key_Enter: 0x0D,
        Qt.Key_Escape: 0x1B,
        Qt.Key_Backspace: 0x08,
        Qt.Key_Left: 0x25,
        Qt.Key_Up: 0x26,
        Qt.Key_Right: 0x27,
        Qt.Key_Down: 0x28,
        Qt.Key_Home: 0x24,
        Qt.Key_End: 0x23,
        Qt.Key_Insert: 0x2D,
        Qt.Key_Delete: 0x2E,
        Qt.Key_PageUp: 0x21,
        Qt.Key_PageDown: 0x22,
        Qt.Key_Print: 0x2C,
        Qt.Key_QuoteLeft: 0xC0,
        Qt.Key_Minus: 0xBD,
        Qt.Key_Equal: 0xBB,
        Qt.Key_BracketLeft: 0xDB,
        Qt.Key_BracketRight: 0xDD,
        Qt.Key_Backslash: 0xDC,
        Qt.Key_Semicolon: 0xBA,
        Qt.Key_Apostrophe: 0xDE,
        Qt.Key_Comma: 0xBC,
        Qt.Key_Period: 0xBE,
        Qt.Key_Slash: 0xBF,
    }

    @classmethod
    def to_binding(cls, value: str) -> Binding | None:
        """把 PortableText 字符串解析成 (主键 VK, 修饰键名)。解析不了返回 None。"""
        if not value:
            return None

        sequence = QKeySequence.fromString(
            value,
            QKeySequence.SequenceFormat.PortableText
        )

        if sequence.isEmpty() or sequence.count() != 1:
            return None

        combination = sequence[0]
        key = combination.key()
        modifiers = combination.keyboardModifiers()

        if modifiers & Qt.KeyboardModifier.KeypadModifier:
            # 小键盘 0-9 -> VK_NUMPAD0..9；其余小键盘键不支持
            if Qt.Key_0 <= key <= Qt.Key_9:
                vk = 0x60 + (int(key) - int(Qt.Key_0))
            else:
                return None
        elif Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
            vk = int(key)  # 字母 / 主键盘数字：Qt key 值即 VK
        elif Qt.Key_F1 <= key <= Qt.Key_F24:
            vk = 0x70 + (int(key) - int(Qt.Key_F1))  # F1..F24 -> 0x70..0x87
        else:
            vk = cls._SPECIAL.get(key)

        if vk is None:
            return None

        mods = tuple(name for flag, name in cls._MOD_NAMES if modifiers & flag)
        return Binding(vk, mods)

    @classmethod
    def to_vk(cls, value: str) -> list[int] | None:
        """兼容旧接口：返回 [主键 VK]；不支持时返回 None。"""
        binding = cls.to_binding(value)
        return None if binding is None else [binding.vk]

    @classmethod
    def to_qt(cls, value: str) -> str:
        """规范化为 QKeySequence PortableText 字符串。"""
        sequence = QKeySequence.fromString(
            value,
            QKeySequence.SequenceFormat.PortableText
        )
        return sequence.toString(
            QKeySequence.SequenceFormat.PortableText
        )

    @staticmethod
    def demo():
        for key in ("A", "5", "`", "F3", "Ctrl+A", "Ctrl+Shift+F2", "Num+5", "PgUp"):
            print(key, "->", KeyMapper.to_binding(key))


class ExploreWorkflow(AbstractWorkflow):

    def __init__(self, ctx: NodeContext):
        super().__init__(ctx)

        self.combat_system = None
        self._automatic_combat = False
        self._encounter = Encounter()
        self._combat_detector = ExploreCombatDetector()
        self._combat_limiter = RateLimiter(4)
        self._combat_stats = None
        self._warmup = None
        self._resume_until = 0.0
        self._challenge_until = 0.0
        self._next_field_check = 0.0
        self._field_active = False
        self._okww_recheck_until = 0.0
        self._target_recovery = OKWWTargetRecovery()
        self._target_input = None
        self._combat_frames = None
        self.click_cooldown = 0.5  # 防止重复点击间隔时间，秒
        self.last_time = time.monotonic() - self.click_cooldown
        self.ui = UIOp(ctx)
        self.ctx = ctx
        self.matcher = SIFTFeatureMatcher()
        self.pickup_texts = [
            I18nText.PickAbsorb,
            I18nText.PickPickUp,
            I18nText.PickLotusSeeds,
            I18nText.PickClimbingFig,
            I18nText.PickIris,
            I18nText.PickTerraspawnFungus,
            I18nText.PickLanternberry,
            I18nText.PickPecokFlower,
            I18nText.PickCoriolus,
            I18nText.PickWintryBell,
            I18nText.PickVioletCoral,
            I18nText.PickBittberry,
            I18nText.PickPearlLeaf,
            I18nText.PickDewvetch,
            I18nText.PickNoctemint,
            I18nText.PickHoneysuckle,
            I18nText.PickPerilla,
            I18nText.PickAngelica,
            I18nText.PickLemongrass,
            I18nText.PickErodorchid,
            I18nText.PickWaterlamp,
            I18nText.PickBunnywort,
            I18nText.PickChromeshell,
            I18nText.PickDripsnail,
            I18nText.PickCliffrecluse,
            I18nText.PickUmbragricus,
            I18nText.PickGemberry,
            I18nText.PickGloomSlough,
            I18nText.PickPavoPlum,
            I18nText.PickLoongsPearl,
            I18nText.PickSilverLotus,
            I18nText.PickNova,
            I18nText.PickAirsailer,
            I18nText.PickSeaFlytrap,
            I18nText.PickLaurusSprouts,
            I18nText.PickGoldcrestScarab,
            I18nText.PickSeaBunny,
            I18nText.PickHeliobaneFungia,
            I18nText.PickBellCrab,
            I18nText.PickMasticNuvola,
            I18nText.PickSunflareEverlasting,
            I18nText.PickViscumBerry,
            I18nText.PickFelicitousOlives,
            I18nText.PickGoldenFleece,
            I18nText.PickSwordAcorus,
            I18nText.PickEdodes,
            I18nText.PickBellePoppy,
            I18nText.PickCaltrop,
            I18nText.PickViola,
            I18nText.PickFirecrackerJewelweed,
            I18nText.PickSeasideCendrelis,
            I18nText.PickOaknut,
            I18nText.PickBambooIris,
            I18nText.PickBloodleafViburnum,
            I18nText.PickAbyssLuminary,
            I18nText.PickAfterlife,
            I18nText.PickPaintedMantisShrimp,
            I18nText.PickSliverglowBloom,
            I18nText.PickLuminousCalendula,
            I18nText.PickStoneRose,
            I18nText.PickSummerFlower,
            I18nText.PickCreepingTorchpineNeedle,
            I18nText.PickDuskHoneypot,
            I18nText.PickFernSpore,
            I18nText.PickCradleLichen,
            I18nText.PickGeminiSpore,
            I18nText.PickRimewisp,
            I18nText.PickArithmeticShell,
            I18nText.PickWaxweaverWeb,
            I18nText.PickEdelschnee,
            I18nText.PickMossAmber,
            I18nText.PickFoxtailKelp,
            I18nText.PickFrostwort,
            I18nText.PickDreamOfStars,
            I18nText.PickRedbell,
            I18nText.PickForgetMeNot,
            I18nText.PickPrismFruit,
            I18nText.PickPastReveries,
            I18nText.PickCloudperchSeed,
            I18nText.PickFlowborneDream,
            I18nText.PickBladeBlossom,
            I18nText.PickUncrackedJade,
            I18nText.PickClimberShoots,
            I18nText.PickWhiteJadeBeauty,
            I18nText.PickOpusStone,
            I18nText.PickLeafweaver,
            I18nText.PickFloralCrestJade,
            I18nText.PickBloomOfHearkening,
            I18nText.PickMiasmicBranch,
            I18nText.PickReverieLily,
            # 4.0
            I18nText.PickCaltropUrchin,
            I18nText.PickTumbleglobe,
            I18nText.PickTongueBloomstalk,
            I18nText.PickCoralSalt,
            I18nText.PickButterfruit,
            I18nText.PickNightwatchGinseng,
            I18nText.PickAbyssalHorror,
            I18nText.PickAngelMirage,
            I18nText.PickBloodAndMarrow,
            I18nText.PickLuckyGold,
            I18nText.PickInverseCrystal,
            I18nText.PickShellCreditX20,
            # 通用
            I18nText.PickSilverBandedLizard,
            I18nText.PickAzureLizard,
            I18nText.PickGreenPitLizard,
            I18nText.PickBlackStripedFrog,
            I18nText.PickGoldenbackFrog,
            I18nText.PickGoldenringedDragonfly,
            I18nText.PickBlueFeatherButterfly,
            I18nText.PickRedFeatherButterfly,
            I18nText.PickFeather,
            I18nText.PickChrysopa,
            I18nText.PickPhoenixButterfly,
            I18nText.PickFowl,
            I18nText.PickBirdEgg,
            I18nText.PickRawMeat,
            I18nText.PickFish,
            I18nText.PickTetra,
            I18nText.PickSuspiciousChest,
            I18nText.PickBasicSupplyChest,
            I18nText.PickStandardSupplyChest,
            I18nText.PickAdvancedSupplyChest,
            I18nText.PickPremiumSupplyChest,
            I18nText.PickTidalSupplyChest,
            I18nText.PickTidalHeritage,
            I18nText.PickAdvancedSupplyPack,
        ]
        self.pickup_mappings = {i: self.ctx.tr(i) for i in self.pickup_texts}

        self.count = 1

        self.task_limiter = RateLimiter(1)
        self.pickup_task_limiter = RateLimiter(5)
        self.foreground_window_limiter = RateLimiter(2)
        self.active_limiter = RateLimiter(0.5)

        self.combat_lock = threading.Lock()
        self.async_skip_lock = threading.Lock()
        self.async_init_lock = threading.Lock()
        self.async_init_ocr_lock = threading.Lock()

        self.executor = ThreadPoolExecutor(max_workers=3)
        self.__async_init()

    def execute(self, **kwargs):
        logger.debug(f"task: {self.__class__.__name__}")

        cfg = self.ctx.runtime.cfg.explore
        logger.debug(f"{cfg}")
        logger.info(
            f"AutoCombat: {cfg.autoCombat}, AutoCombatOnEngage: {cfg.autoCombatOnEngage}, AutoPickup: {cfg.autoPickup}, SkipStory: {cfg.skipStory}, AutoDialogue: {cfg.autoDialogue}")
        if not cfg.autoCombat and not cfg.autoPickup and not cfg.skipStory and not cfg.autoDialogue:
            return

        # 自动战斗任务
        listener = None
        shortcut_opens = [
            cfg.autoCombatShortcut1Open,
            cfg.autoCombatShortcut2Open,
            cfg.autoCombatShortcut3Open,
            cfg.autoCombatShortcut4Open,
        ]
        if cfg.autoCombat and any(i is True for i in shortcut_opens):
            listener = KeyListener(event=self.ctx.runtime.stop_event, interval=0.005, reserved_sequences=("Esc",))
            if cfg.autoCombatShortcut1Open:
                listener.register(win32con.VK_XBUTTON1, lambda vk, pressed: self._on_click(vk, pressed, "XButton1"))
            if cfg.autoCombatShortcut2Open:
                listener.register(win32con.VK_XBUTTON2, lambda vk, pressed: self._on_click(vk, pressed, "XButton2"))
            if cfg.autoCombatShortcut3Open:
                listener.register_sequence(
                    cfg.autoCombatShortcut3,
                    lambda vk, pressed: self._on_click(vk, pressed, cfg.autoCombatShortcut3))
            if cfg.autoCombatShortcut4Open:
                listener.register_sequence(
                    cfg.autoCombatShortcut4,
                    lambda vk, pressed: self._on_click(vk, pressed, cfg.autoCombatShortcut4))
            listener.register(win32con.VK_ESCAPE, self._on_press)

            # listener.register_combo(["ctrl"], ord("C"), self._on_click_ctrl_c)
            # listener.register_combo(["ctrl"], ord("V"), self._on_click_ctrl_v)

            listener.start()

        try:
            if cfg.autoCombatOnEngage or cfg.autoPickup or cfg.skipStory or cfg.autoDialogue:
                self._run_explore(cfg)
            elif listener is not None:
                listener.join()
        finally:
            if listener is not None:
                listener.stop()
            with self.combat_lock:
                self._stop_combat()

    def _is_foreground_window(self, *, refresh=False):
        window = self.ctx.window_service
        return window.is_foreground_window() or (refresh and window.refresh() and window.is_foreground_window())

    def _run_explore(self, cfg):
        ui = self.ui
        other_actions = cfg.autoPickup or cfg.skipStory or cfg.autoDialogue
        use_okww = combat_backend(self.ctx.spec) == CombatBackend.OKWW
        poll_combat = self._poll_okww_combat if use_okww else self._poll_combat
        idx = 0
        last_pickup_task_limit = 0
        background_combat = use_okww and cfg.autoCombatOnEngage

        while ui.is_set():
            try:
                foreground = self._is_foreground_window(refresh=self.foreground_window_limiter() == 0)
                if not foreground and not background_combat:
                    with self.combat_lock:
                        if self._automatic_combat and not use_okww:
                            self._stop_combat()
                            self._encounter.handled = False
                    ui.sleep(0.3)
                    continue

                img = None
                # The idle loop already sleeps for 0.1s. Poll once per pass just after OKWW stops.
                rechecking = use_okww and time.monotonic() < self._okww_recheck_until
                if cfg.autoCombatOnEngage and (rechecking or self._combat_limiter() == 0):
                    frames = self._combat_frames
                    # Never toggle lock again using a worker frame captured before the click.
                    if frames is None or self._target_recovery.in_progress:
                        img = ui.grap()
                    else:
                        img = frames.frame_for_detection()
                    if img is not None:
                        poll_combat(img)

                if self.combat_system is not None:
                    ui.sleep(0.2)
                    continue

                ui.sleep(0.1)
                idx += 1
                if not foreground or not other_actions:
                    continue

                # 定时
                if self.active_limiter() == 0:
                    ui.activate()

                # 限速
                if self.task_limiter() == 0:
                    # logger.info(f"idx task: {idx}")
                    img = ui.grap() if img is None else img

                    # 剧情：跳过剧情
                    if cfg.skipStory and self._skip(img):
                        continue

                    # 剧情：自动对话
                    if not cfg.skipStory and cfg.autoDialogue and self._dialogue(img):
                        continue

                    # 剧情：自动播放
                    if (cfg.skipStory or cfg.autoDialogue) and self._play(img):
                        continue

                    # 大世界：自动拾取
                    if cfg.autoPickup and self._pickup(img):
                        continue
                elif cfg.autoPickup:
                    limit = self.pickup_task_limiter()
                    if limit > 0:
                        last_pickup_task_limit = limit
                        # logger.info(f"pickup_task_limit: {limit}")
                        continue
                    # 最小等待时间
                    if last_pickup_task_limit == 0 and limit == 0:
                        # logger.info(f"Min pickup sleep: {idx}")
                        ui.sleep(0.1)
                    last_pickup_task_limit = limit

                    # logger.info(f"idx pickup: {idx}")

                    # start_time = time.monotonic()
                    img = ui.grap() if img is None else img
                    if cfg.autoPickup and self._pickup(img):
                        # logger.info(f"pickup耗时：{time.monotonic() - start_time}")
                        continue
                    # logger.info(f"pickup耗时：{time.monotonic() - start_time}")

            except (KeyboardInterrupt, StopError) as e:
                raise e
            except Exception as e:
                logger.exception(e)
                ui.sleep(0.3)


    def __async_init(self):

        def _foo():
            with self.async_init_lock:
                TeamMember.load_role_features()

        def _bar():
            with self.async_init_ocr_lock:
                # 预热
                UIOp(self.ctx).snapshot(img=img_util.create_dummy())

        self.executor.submit(_foo)
        self.executor.submit(_bar)

    def _skip(self, img):
        ui = UIOp(self.ctx)
        if ui.is_on_homepage(img):
            return False

        roi = AnchorBBox(
            AnchorPoint(0, 0, Align.Left | Align.Top),
            AnchorPoint(100, 150, Align.Left | Align.Top),
        )
        search_btn = lambda _img: self.__search_btn(
            _img, Icon.plotBtnSkip(), roi,
            scale_min=0.246,  # 全屏：score=0.9217, scale=0.314；score=0.9398, scale=0.327；黑边；score=0.9555, scale=0.246
            scale_max=0.314,
            scale_step=0.034,
            early_score=0.85,
            score_max=0.72,
        )
        if not (icon_point := search_btn(img)):
            return False

        logger.info(f"Skip")
        ui.click_point(icon_point, times=3, interval=0.2)

        # # 等待初始化完成
        # with self.async_init_ocr_lock:
        #     pass

        last_time = time.monotonic()
        scaler = Scaler(cur_wh=(img.shape[1], img.shape[0]))
        build = lambda x, y: scaler.as_point(AnchorPoint(x, y, Align.Center | Align.Middle))

        # summary
        # 剧情梗概
        # 继续观看 跳过剧情
        summary_points = [
            build(335, 518),
            build(346, 513),
            build(458, 499),
            build(466, 496),
            build(335 + 790 - 335, 518),
            build(346 + 790 - 335, 513),
            build(458 + 790 - 335, 499),
            build(466 + 790 - 335, 496),
        ]
        summary_cutscene_points = [
            build(415, 476),
            build(524, 478),
            build(503, 465),
            build(510, 461),
            build(415 + 754 - 415, 476),
            build(524 + 754 - 415, 478),
            build(503 + 754 - 415, 465),
            build(510 + 754 - 415, 461),
        ]
        summary_cr = ColorRule().points(summary_points).colors(Color.bgr(255, 255, 255), mode=RuleMode.ALL)
        summary_cutscene_cr = ColorRule().points(summary_cutscene_points).colors(
            Color.bgr(255, 255, 255), mode=RuleMode.ALL)

        # 全屏模式
        # 提示 完整观看剧情有助于了解故事发展，是否确认跳过？
        # 取消 确认
        btn_black_points = [
            build(355, 460),
            build(372, 458),
            build(477, 445),
            build(489, 443),
            build(355 + 764 - 355, 460),
            build(372 + 764 - 355, 458),
            build(477 + 764 - 355, 445),
            build(489 + 764 - 355, 443),
        ]
        # 本次登录不再提示
        bg_white_points = [
            build(578, 236),
            build(677, 236),
            build(793, 236),
            build(627, 455),
        ]
        btn_black_cr = ColorRule().points(btn_black_points).colors(Color.bgr(21, 21, 21), mode=RuleMode.ALL)
        bg_white_cr = ColorRule().points(bg_white_points).colors(Color.bgr(244, 244, 244), mode=RuleMode.ALL)

        # 黑边模式
        # 提示 完整观看剧情有助于了解故事发展，是否确认跳过？
        # 取消 确认
        cutscene_btn_black_points = [
            build(419, 435),
            build(431, 435),
            build(424, 423),
            build(431, 429),
            build(419 + 521 - 419, 435),
            build(431 + 521 - 419, 435),
            build(424 + 521 - 419, 423),
            build(431 + 521 - 419, 429),
        ]
        # 本次登录不再提示
        cutscene_bg_white_points = [
            build(578, 267),
            build(677, 267),
            build(793, 267),
            build(627, 429),
        ]
        cutscene_btn_black_cr = ColorRule().points(cutscene_btn_black_points).colors(Color.bgr(21, 21, 21), mode=RuleMode.ALL)
        cutscene_bg_white_cr = ColorRule().points(cutscene_bg_white_points).colors(Color.bgr(244, 244, 244), mode=RuleMode.ALL)

        def _():
            if not self.async_skip_lock.acquire(blocking=False):
                return True

            try:
                deadline = time.monotonic() + 4
                idx = 0
                while ui.is_set() and time.monotonic() < deadline:
                    nonlocal last_time

                    # _start_time = time.monotonic()
                    # ui.snapshot()
                    # logger.info(f"async skip耗时: {time.monotonic() - _start_time:2f}")
                    # if (ui.search(self.ctx.tr(I18nText.Summary))
                    #         and ui.search(self.ctx.tr(I18nText.SummaryResume))
                    #         and ui.click_text(self.ctx.tr(I18nText.SummarySkip), times=3, interval=0.2)):
                    #
                    #     img_util.save_img_in_temp(ui.img)
                    #
                    #     return True
                    # elif (ui.search(self.ctx.tr(I18nText.AreYouSureYouWantToProceed))
                    #       and ui.click_text(self.ctx.tr(I18nText.DoNotShowAgain), delay=0.2)
                    #       and ui.click_text(self.ctx.tr(I18nText.Confirm), delay=0.1, times=2, interval=0.3)):
                    #     return True

                    _img = ui.grap()

                    if summary_cr.match(_img):  # 全屏
                        logger.debug(f"summary_cr")
                        ui.click_point(build(865, 509), delay=0.1, times=3, interval=0.3)
                        return True
                    elif summary_cutscene_cr.match(_img):  # 黑边
                        logger.debug(f"summary_cutscene_cr")
                        ui.click_point(build(809, 471), delay=0.1, times=3, interval=0.3)
                        return True
                    elif btn_black_cr.match(_img) and bg_white_cr.match(_img):
                        logger.debug(f"confirm_cr")
                        ui.click_point(build(642, 397), delay=0.3)
                        ui.click_point(build(841, 453), delay=0.1, times=3, interval=0.3)
                        return True
                    elif cutscene_btn_black_cr.match(_img) and cutscene_bg_white_cr.match(_img):
                        logger.debug(f"confirm_cutscene__cr")
                        ui.click_point(build(643, 389), delay=0.3)
                        ui.click_point(build(790, 428), delay=0.1, times=3, interval=0.3)
                        return True
                    else:
                        logger.debug(f"cr none")

                    if idx > 0 and time.monotonic() - last_time > 0.5 and ui.is_on_homepage(_img):
                        return True

                    if _icon_point := search_btn(_img):
                        logger.debug(f"skip: {_icon_point}")
                        ui.click_point(_icon_point, times=2, interval=0.2)

                    idx += 1
                    ui.sleep(0.3)
            finally:
                self.async_skip_lock.release()

            return False

        # 控制并发
        if not self.async_skip_lock.locked():
            # 锁未被占用，异步检查跳过剧情弹窗
            self.executor.submit(_)
        return True

    def _play(self, img):
        ui = UIOp(self.ctx)
        if ui.is_on_homepage(img):
            return False

        roi = AnchorBBox(
            AnchorPoint(1088, 0, Align.Right | Align.Top),
            AnchorPoint(1183, 150, Align.Right | Align.Top),
        )
        if icon_point := self.__search_btn(
                img, Icon.plotBtnPlay(), roi,
                scale_min=0.229,  # 全屏：score=0.9082, scale=0.308，黑边：score=0.8751, scale=0.229
                scale_max=0.308,
                scale_step=0.308 - 0.229,
                early_score=0.83,
                score_max=0.75,
        ):
            logger.info(f"Autoplay")
            ui.click_point(icon_point)
            ui.sleep(0.5)
            return True
        return False

    def _dialogue(self, img):
        roi = AnchorBBox(
            AnchorPoint(768, 275, Align.Right | Align.Top),
            AnchorPoint(1060, 600, Align.Right | Align.Top),
        )
        if self.__search_btn(
                img, Icon.interactionIcon04(), roi,
                scale_min=0.318,  # 全屏：score=0.9291, scale=0.438，黑边：score=0.9102, scale=0.318
                scale_max=0.438,
                scale_step=0.06,
                early_score=0.85,
                score_max=0.75,
        ):
            ui = UIOp(self.ctx)
            logger.info(f"Dialogue")
            ui.sleep(1.5)
            ui.pick_up()
            ui.sleep(1.0)
            return True
        return False

    def _pickup(self, img):
        ui = UIOp(self.ctx)
        if not ui.is_on_homepage(img):
            return False

        # 检查F
        scaler = Scaler(cur_wh=(img.shape[1], img.shape[0]))
        pick_points = [
            scaler.as_point(AnchorPoint(815, 366, Align.Center | Align.Middle)),
            scaler.as_point(AnchorPoint(826, 366, Align.Center | Align.Middle)),
            scaler.as_point(AnchorPoint(815, 377, Align.Center | Align.Middle)),
            scaler.as_point(AnchorPoint(826, 377, Align.Center | Align.Middle)),
        ]
        pick_cr = ColorRule().points(pick_points).colors(Color.bgr(240, 240, 240), mode=RuleMode.ALL)
        if not pick_cr.match(img, scaler):
            return False

        with self.async_init_ocr_lock:
            pass

        roi = AnchorBBox(
            AnchorPoint(788, 300, Align.Center | Align.Middle),
            AnchorPoint(1100, 560, Align.Center | Align.Middle),
        )
        ui.snapshot(img=img, roi=roi)

        for key, text in self.pickup_mappings.items():
            res = ui.search(text)
            if not res:
                continue
            logger.info(text.raw)
            if key == I18nText.PickPremiumSupplyChest:
                # 宝箱怪
                ui.pick_up().sleep(0.1)
                self.ctx.control_service.dash_dodge()
            elif key == I18nText.PickSeaBunny:
                ui.pick_up().sleep(0.1)
                self.ctx.control_service.attack()
            else:
                ui.pick_up(times=max(3, min(5, len(res) + 1)), interval=round(random.uniform(0.06, 0.10), 3))
            return True
        return False

    @staticmethod
    def __search_btn(
            img: np.ndarray, icon: np.ndarray, roi: AnchorBBox,
            scale_min,
            scale_max,
            scale_step,
            early_score=0.90,
            score_max=0.85,
    ) -> tuple[int, int] | None:
        scaler = Scaler(cur_wh=(img.shape[1], img.shape[0]))
        roi = scaler.as_bbox(roi).as_tuple()
        bbox = img_template_util.find_icon_in_roi_accelerated(
            img,
            icon,
            roi=roi,
            scale_min=scale_min,
            scale_max=scale_max,
            scale_step=scale_step,
            early_score=early_score,
        )
        logger.debug(f"bbox: {bbox}")
        if bbox is None or bbox.score < score_max:
            return None
        return bbox.random

    # def _on_click_ctrl_c(self):
    #     return self._on_click_hotkey("Ctrl+C")

    def _tacet_field_active(self, img, now):
        # The challenge objective appears before passive enemies expose a health bar.
        if now < self._next_field_check:
            return self._field_active
        self._next_field_check = now + 1
        height, width = img.shape[:2]
        roi = BBox(0, 0, width // 2, round(height * 0.75))
        try:
            text = self.ctx.ocr_service.query(img, roi=roi)
        except OcrInferenceError:
            self._field_active = False
            return False
        # Reuse the objective OCR. Require a second clue for partially read challenge text.
        if text.search(r"前往下半海墟|上半得分|下半得分|挑战结束"):
            self._challenge_until = 0.0
            self._warmup = None
            self._resume_until = 0.0
        elif (text.search(r"完成[上下]半挑战") or
              (text.search(r"[上下]半.战|轮次.*[/／]6") and text.search(r"倒计时|积分|计分"))):
            if now >= self._challenge_until:
                logger.info("Explore combat: wave challenge detected")
            self._challenge_until = now + 5
            if self._warmup is not None and now < self._resume_until:
                self._resume_until = now + 10
        active = bool(text.search(self.ctx.tr(I18nText.DefeatTheTdsInTheTacetField)))
        if active and not self._field_active:
            self._next_field_check = now  # Confirm on the next frame before starting.
            logger.info("Explore combat: Tacet Field objective detected")
        self._field_active = active
        return active

    def _poll_combat(self, img):
        world_hud = self.ui.is_on_homepage(img)
        signal = self._combat_detector.detects_combat(img, world_hud=world_hud)
        if not signal and self._combat_detector.has_combat_hud(img, world_hud):
            signal = self._tacet_field_active(img, time.monotonic())
        with self.combat_lock:
            self._encounter.observe(signal, time.monotonic())
            if self.combat_system is not None:
                if self._automatic_combat and not self._encounter.active:
                    logger.info("Explore combat: enemy HUD cleared")
                    self._stop_combat()
            elif self._encounter.active and not self._encounter.handled:
                self._encounter.handled = True
                self._start_combat(img, automatic=True)

    def _poll_okww_combat(self, img):
        with self.combat_lock:
            combat = self.combat_system
            now = time.monotonic()
            if combat is not None and combat.is_paused is True:
                logger.info("Explore combat: OKWW worker stopped, checking for targets again")
                self._recheck_after_okww_combat()
                return

            fighting = combat is not None and self._automatic_combat
            recovery = self._target_recovery
            if fighting and getattr(combat, "combat_check_suspended", False) is True:
                recovery.reset()
                self._encounter.observe(True, now)
                return

            rechecking = now < self._okww_recheck_until
            cues = self._combat_detector.okww_cues(img, world_hud=self.ui.is_on_homepage(img),
                                                  fighting=fighting or rechecking)
            if fighting and not cues.hud_visible and self._challenge_until:
                self._tacet_field_active(img, now)
                if self._warmup is None:
                    self._stop_combat()
                    return
            if fighting and recovery.waiting_for_hud(now, cues.hud_visible):
                self._encounter.observe(True, now)
                return
            field = cues.hud_visible and not cues.locked and self._tacet_field_active(img, now)
            if fighting and self._combat_stats is not None and self._warmup is None:
                self._stop_combat()
                return
            # Only resume a previously engaged challenge. The objective alone must
            # not initiate combat while the player is entering or leaving the arena.
            wave = cues.hud_visible and now < self._challenge_until
            resume_wave = wave and self._warmup is not None and (fighting or now < self._resume_until)
            self._encounter.observe(cues.locked or cues.enemy_bar or field or resume_wave, now)
            can_start = combat is None and self._encounter.active and not self._encounter.handled
            if can_start and (cues.locked or field or resume_wave):
                self._start_combat(img, automatic=True, preserve_target_lock=True)
                fighting = self.combat_system is not None
                self._encounter.handled = fighting
            if cues.locked:
                if fighting and self._combat_stats is not None:
                    self._combat_stats.lock(now, True)
                recovery.reset()
                return

            if not fighting and not can_start:
                recovery.reset()
                return
            if field and not fighting:
                return
            expired = recovery.expired(now, enemy_bar=cues.enemy_bar, fighting=fighting)
            if fighting and cues.hud_visible:
                if not field and not recovery.confirmed_loss(now, cues.enemy_bar):
                    return
                if self._combat_stats is not None and combat is not None:
                    self._combat_stats.lock(now, False)
            if expired and not field and not resume_wave:
                logger.info("Explore combat: target lock not recovered (%s, enemy_bar=%s)",
                            "retarget" if fighting else "before start", cues.enemy_bar)
                if fighting:
                    self._recheck_after_okww_combat()
                else:
                    # A lock can appear later while the same health bar stays visible.
                    recovery.delay_retry(now)
                return
            if (cues.hud_visible and (fighting or cues.enemy_bar) and self.ui.is_set()
                    and recovery.can_click(now, interval=3 if field else recovery.retry_interval(now))):
                if self._target_input is None:
                    self._target_input = PostMessageCombatInput(self.ctx.window_service)
                if fighting and self.combat_system.combat_check_suspended is True:
                    return
                self._target_input.click("middle", 0.05, self.ui.sleep)
                if fighting and self._combat_stats is not None:
                    self._combat_stats.team["relock_attempts"] += 1

    def _recheck_after_okww_combat(self):
        self._stop_combat("recheck")
        self._resume_until = time.monotonic() + 10
        self._encounter = Encounter()
        self._okww_recheck_until = time.monotonic() + OKWW_RECHECK_SECONDS

    def _start_combat(self, img, *, automatic=False, preserve_target_lock=False):
        background_combat = automatic and preserve_target_lock
        if not self.ui.is_set() or (not background_combat and not self._is_foreground_window()):
            return
        if not automatic and not self.ui.is_on_homepage(img):
            logger.warning("[%03d] Not in the overworld", self.count)

        member_size = TeamMember.get_size(img)
        member_keys = TeamMember.get_members_by_icon(img)
        members = []
        for i, key in enumerate(member_keys):
            if i >= member_size:
                members.append(None)
            elif key and (translation := self.ctx.tr(key)):
                members.append(re.sub(r"[·_-]", "", translation.raw))
            else:
                members.append("unknown")
        logger.info("Explore combat: %s start, team: %s", "automatic" if automatic else "hotkey", members)

        images = self.ctx.img_service
        frames = ExploreCombatFrames(images) if preserve_target_lock else None
        combat_system = create_combat_system(
            self.ctx, self.ctx.control_service, frames if frames is not None else images, open_world=True)
        if background_combat:
            combat_system.allow_background = True
            if self._warmup is None or time.monotonic() >= self._resume_until:
                self._warmup = CombatWarmup()
                logger.info("Explore combat: new opening rotation")
            combat_system.set_warmup(self._warmup)
            self._combat_stats = self._warmup.stats
            self._combat_stats.team["workers"] += 1
        combat_system.set_resonators(members, is_print=False)
        combat_system.is_async = True
        combat_system.check_boss_hp = False
        combat_system.auto_pickup = self.ctx.runtime.cfg.explore.autoPickup if automatic else True
        if not self.ui.is_set() or (not background_combat and not self._is_foreground_window()):
            return
        combat_system.start(10 * 60, reset_camera=not preserve_target_lock)
        self.combat_system = combat_system
        self._combat_frames = frames
        self._automatic_combat = automatic
        self._okww_recheck_until = 0.0
        self.last_time = time.monotonic()

    def _stop_combat(self, reason="stop"):
        self._okww_recheck_until = 0.0
        if self.combat_system is not None:
            self.combat_system.stop(join=True)
            if self._combat_stats is not None:
                self._combat_stats.report(reason)
                self._combat_stats = None
            self.combat_system = None
            self._combat_frames = None
            self._automatic_combat = False
        if self._target_input is not None:
            self._target_input.release_inputs()
        self._target_recovery.reset()

    def _stop_combat_from_hotkey(self, key_name):
        logger.info("[%03d] '%s' stop", self.count, key_name)
        self.count += 1
        self._warmup = None
        self._resume_until = 0.0
        self._encounter.suppress(time.monotonic())
        self._stop_combat()

    def _on_click(self, button, pressed, key_name):
        if not pressed:
            return True
        try:
            with self.combat_lock:
                cfg = self.ctx.runtime.cfg.explore
                use_okww = combat_backend(self.ctx.spec) == CombatBackend.OKWW
                polling = cfg.autoCombatOnEngage or cfg.autoPickup or cfg.skipStory or cfg.autoDialogue
                if not self._is_foreground_window(refresh=not polling):
                    return True
                if use_okww and self.combat_system is not None and self.combat_system.is_paused is True:
                    self._stop_combat()
                if self.combat_system is None:
                    with self.async_init_lock:
                        pass
                    self._start_combat(self.ui.grap())
                elif ((self._automatic_combat and not use_okww)
                      or time.monotonic() - self.last_time >= self.click_cooldown):
                    self._stop_combat_from_hotkey(key_name)
        except KeyboardInterrupt:
            return False
        except StopError:
            pass
        except Exception:
            logger.exception("Explore combat hotkey failed")
        return True

    def _on_press(self, key, pressed):
        if not pressed:
            return True
        try:
            with self.combat_lock:
                if ((self.combat_system is not None or time.monotonic() < self._okww_recheck_until
                     or self._target_recovery.in_progress)
                        and self._is_foreground_window()):
                    self._stop_combat_from_hotkey("ESC")
        except KeyboardInterrupt:
            return False
        except StopError:
            pass
        except Exception:
            logger.exception("Could not stop explore combat")
        return True
