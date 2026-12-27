import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.config.config import Config, ExploreConfig
from src.core.combat.combat_system import CombatSystem
from src.core.geometry import TextBox
from src.core.i18n import I18nText, I18nTr, Language
from src.core.pages import OcrResult
from src.core.runtime import ExploreRuntimeConfig
from src.core.workflow import TaskSpec
from src.service.explore_combat import (
    CombatCues, Encounter, ExploreCombatDetector, ExploreCombatFrames, OKWWTargetRecovery,
)
from src.service.explore_workflow import ExploreWorkflow
from tests.core.okww_combat_test import locked_replay, replay


class ExploreCombatDetectionTest(unittest.TestCase):
    def test_locked_enemy_and_party_hud_in_replay(self):
        frame = replay()
        detector = ExploreCombatDetector()
        detector.frame = frame
        # The trimmed replay excludes the lock-on icon. Restore its HUD region.
        feature = detector.get_feature_by_name("has_target_169")
        feature.box.crop_frame(frame)[:] = feature.mat
        self.assertTrue(detector.detects_combat(frame, world_hud=False))

    def test_okww_keeps_locked_combat_with_only_skill_hud_visible(self):
        detector = ExploreCombatDetector()
        frame = locked_replay(party_visible=False)
        self.assertEqual(detector.okww_cues(frame, world_hud=False, fighting=True), CombatCues(True, locked=True))
        self.assertEqual(detector.okww_cues(None, world_hud=False, fighting=True), CombatCues(False))

    def test_unlocked_enemy_bar_requires_gameplay_hud(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # A red enemy bar in the world, with no lock-on graphic.
        frame[300:304, 600:650] = (65, 73, 210)
        detector = ExploreCombatDetector()
        self.assertTrue(detector.detects_combat(frame, world_hud=True))
        self.assertFalse(detector.detects_combat(frame, world_hud=False))
        frame[300:340, 600:650] = (65, 73, 210)
        self.assertFalse(detector.detects_combat(frame, world_hud=True))

    def test_option_defaults_to_hotkey_only_and_requires_parent(self):
        self.assertFalse(ExploreRuntimeConfig(ExploreConfig(autoCombat=True)).autoCombatOnEngage)
        self.assertFalse(ExploreRuntimeConfig(ExploreConfig(autoCombatOnEngage=True)).autoCombatOnEngage)
        enabled = ExploreConfig(autoCombat=True, autoCombatOnEngage=True)
        self.assertTrue(ExploreRuntimeConfig(enabled).autoCombatOnEngage)

    def test_okww_accepts_a_short_hp_bar_only_during_combat(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[300:304, 600:612] = (65, 73, 210)
        detector = ExploreCombatDetector()
        self.assertEqual(detector.okww_cues(frame, world_hud=True, fighting=False), CombatCues(True))
        self.assertEqual(detector.okww_cues(frame, world_hud=True, fighting=True),
                         CombatCues(True, enemy_bar=True))

    def test_retarget_timeout_is_bounded_even_when_the_bar_stays_visible(self):
        recovery = OKWWTargetRecovery()
        self.assertFalse(recovery.expired(10, enemy_bar=True, fighting=True))
        self.assertFalse(recovery.expired(39.9, enemy_bar=True, fighting=True))
        self.assertTrue(recovery.expired(40, enemy_bar=True, fighting=True))

    def test_detector_reuses_fresh_worker_frame_once_and_falls_back_if_stale(self):
        first, second = object(), object()
        images = Mock(screenshot=Mock(side_effect=[first, second]))
        frames = ExploreCombatFrames(images)
        with patch("src.service.explore_combat.time.monotonic", side_effect=[10, 10.2, 10.3, 10.6]):
            self.assertIs(frames.screenshot(), first)
            self.assertIs(frames.frame_for_detection(), first)
            self.assertIsNone(frames.frame_for_detection())
            self.assertIs(frames.frame_for_detection(), second)
        self.assertEqual(images.screenshot.call_count, 2)

    def test_state_requires_two_hits_and_rearms_after_clear(self):
        encounter = Encounter()
        encounter.observe(True, 1.0)
        self.assertFalse(encounter.active)
        encounter.observe(True, 1.3)
        self.assertTrue(encounter.active)
        encounter.suppress(1.4)
        encounter.observe(True, 2.0)
        encounter.observe(False, 4.9)
        self.assertTrue(encounter.active)
        self.assertTrue(encounter.handled)
        encounter.observe(False, 5.0)
        self.assertFalse(encounter.active)
        self.assertFalse(encounter.handled)


class ExploreCombatWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((900, 1600, 3), dtype=np.uint8)
        self.cfg = ExploreRuntimeConfig(ExploreConfig(autoCombat=True, autoCombatOnEngage=True))
        ctx = SimpleNamespace(
            spec=TaskSpec(),
            tr=I18nTr(Language.ZH), control_service=Mock(), img_service=Mock(),
            window_service=Mock(is_foreground_window=Mock(return_value=True)),
            runtime=SimpleNamespace(stop_event=Mock(), cfg=SimpleNamespace(explore=self.cfg)),
        )
        with (patch("src.service.explore_workflow.UIOp"),
              patch.object(ExploreWorkflow, "_ExploreWorkflow__async_init")):
            self.workflow = ExploreWorkflow(ctx)
        self.addCleanup(self.workflow.executor.shutdown)
        self.workflow.ctx.ocr_service = Mock()
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([])
        self.detector = Mock()
        self.workflow._combat_detector = self.detector
        self.backend = Mock()
        self.target_input = Mock()
        for name, kwargs in (
            ("create_combat_system", {"return_value": self.backend}),
            ("PostMessageCombatInput", {"return_value": self.target_input}),
            ("TeamMember.get_size", {"return_value": 2}),
            ("TeamMember.get_members_by_icon", {"return_value": [None, None, None]}),
        ):
            patcher = patch(f"src.service.explore_workflow.{name}", **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def poll(self, signal, at):
        self.detector.detects_combat.return_value = signal
        with patch("src.service.explore_workflow.time.monotonic", return_value=at):
            self.workflow._poll_combat(self.frame)

    def poll_okww(self, cues, at):
        self.detector.okww_cues.return_value = cues
        with patch("src.service.explore_workflow.time.monotonic", return_value=at):
            self.workflow._poll_okww_combat(self.frame)

    def show_field_objective(self):
        text = self.workflow.ctx.tr(I18nText.DefeatTheTdsInTheTacetField).raw
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([TextBox(50, 200, 400, 230, text, 1)])

    def test_okww_field_starts_without_enemy_hud_and_respects_escape(self):
        self.show_field_objective()
        idle = CombatCues(True)
        self.poll_okww(idle, 10)
        self.backend.start.assert_not_called()
        self.poll_okww(idle, 10.3)
        self.backend.start.assert_called_once_with(600, reset_camera=False)
        self.target_input.click.assert_called_once()
        self.poll_okww(idle, 11.5)
        self.target_input.click.assert_called_once()
        self.poll_okww(idle, 14)
        self.backend.stop.assert_not_called()
        with patch("src.service.explore_workflow.time.monotonic", return_value=14.1):
            self.workflow._on_press(None, True)
        self.poll_okww(idle, 14.5)
        self.poll_okww(idle, 15.5)
        self.backend.start.assert_called_once()
        self.backend.stop.assert_called_once_with(join=True)

    def test_field_requires_visible_hud_and_two_positive_frames(self):
        self.show_field_objective()
        self.poll_okww(CombatCues(False), 10)
        self.workflow.ctx.ocr_service.query.assert_not_called()
        self.poll_okww(CombatCues(True), 11)
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([])
        self.poll_okww(CombatCues(True), 11.3)
        self.backend.start.assert_not_called()
        self.target_input.click.assert_not_called()

    def test_native_field_starts_without_bar_and_stops_when_objective_clears(self):
        self.show_field_objective()
        self.poll(False, 10)
        self.poll(False, 10.3)
        self.backend.start.assert_called_once()
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([])
        self.poll(False, 11.5)
        self.poll(False, 14)
        self.backend.stop.assert_called_once_with(join=True)

    def test_okww_combat_waits_for_lock_and_does_not_reset_the_camera_again(self):
        bar = CombatCues(True, enemy_bar=True)
        self.poll_okww(bar, 10.0)
        self.target_input.click.assert_not_called()
        self.poll_okww(bar, 10.25)
        self.poll_okww(bar, 10.5)
        self.target_input.click.assert_called_once_with("middle", 0.05, self.workflow.ui.sleep)
        self.workflow.ctx.control_service.camera_reset.assert_not_called()
        self.backend.start.assert_not_called()
        self.poll_okww(CombatCues(True, locked=True), 10.75)
        self.backend.start.assert_called_once_with(600, reset_camera=False)
        self.assertIsInstance(self.workflow._combat_frames, ExploreCombatFrames)

    def test_okww_exits_after_losing_bars_and_ignores_hidden_hud_during_animation(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10.0)
        self.poll_okww(locked, 10.25)
        self.backend.combat_check_suspended = True
        self.poll_okww(CombatCues(False), 16.0)
        self.backend.stop.assert_not_called()
        self.target_input.click.assert_not_called()

        self.backend.combat_check_suspended = False
        self.poll_okww(CombatCues(True, enemy_bar=True), 16.25)
        self.target_input.click.assert_called_once()
        self.poll_okww(CombatCues(True), 17.0)
        self.backend.stop.assert_not_called()
        self.poll_okww(CombatCues(True), 17.5)
        self.backend.stop.assert_not_called()
        self.poll_okww(CombatCues(True), 19.25)
        self.backend.stop.assert_called_once_with(join=True)
        self.assertIsNone(self.workflow._combat_frames)

        # A new wave can reappear before the old encounter would have cleared.
        self.poll_okww(locked, 19.6)
        self.backend.start.assert_called_once()
        self.assertTrue(self.detector.okww_cues.call_args.kwargs["fighting"])
        self.poll_okww(locked, 19.7)
        self.assertEqual(self.backend.start.call_count, 2)
        self.assertEqual(self.workflow._okww_recheck_until, 0.0)

    def test_transient_lock_loss_does_not_toggle_lock(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10)
        self.poll_okww(locked, 10.25)
        self.poll_okww(CombatCues(True), 10.5)
        self.poll_okww(locked, 10.75)
        self.target_input.click.assert_not_called()
        self.poll_okww(CombatCues(True), 11)
        self.poll_okww(CombatCues(True), 11.5)
        self.target_input.click.assert_called_once()
        self.backend.stop.assert_not_called()

    def test_finisher_between_waves_keeps_worker_and_relocks_immediately(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 0.0)
        self.poll_okww(locked, 0.25)
        self.poll_okww(CombatCues(True, enemy_bar=True), 5.0)
        self.target_input.reset_mock()
        self.poll_okww(CombatCues(False), 5.5)
        self.poll_okww(CombatCues(False), 9.5)
        self.target_input.click.assert_not_called()
        self.poll_okww(CombatCues(True, enemy_bar=True), 10.0)
        self.target_input.click.assert_called_once()
        self.poll_okww(locked, 10.25)
        self.backend.stop.assert_not_called()
        self.backend.start.assert_called_once()

    def test_offscreen_wave_relocks_after_finisher_without_restarting(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 0.0)
        self.poll_okww(locked, 0.25)
        self.poll_okww(CombatCues(False), 1.0)
        self.poll_okww(CombatCues(False), 5.5)
        self.target_input.click.assert_not_called()
        for tick in range(16):
            self.poll_okww(CombatCues(True), 6 + tick * 0.25)
        self.assertEqual(self.target_input.click.call_count, 7)
        self.poll_okww(locked, 10.0)
        self.poll_okww(locked, 12.5)
        self.assertEqual(self.target_input.click.call_count, 7)
        self.backend.stop.assert_not_called()
        self.backend.start.assert_called_once()

    def test_wave_gap_keeps_worker_and_warmup_through_restart(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10)
        self.poll_okww(locked, 10.25)
        opening = self.backend.set_warmup.call_args.args[0]
        opening.finish("healer outro")
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([
            TextBox(10, 100, 200, 130, "完成上半挑战", 1)])
        for tick in range(11, 24):
            self.poll_okww(CombatCues(True), tick)
        self.backend.stop.assert_not_called()
        self.assertGreater(self.target_input.click.call_count, 3)
        self.backend.is_paused = True
        self.poll_okww(CombatCues(False), 24)
        self.backend.is_paused = False
        self.poll_okww(CombatCues(True), 25)
        self.poll_okww(CombatCues(True), 25.25)
        self.assertEqual(self.backend.start.call_count, 2)
        self.assertIs(self.backend.set_warmup.call_args.args[0], opening)
        self.assertTrue(opening.completed)

    def test_hidden_challenge_result_stops_and_reports_once(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10)
        self.poll_okww(locked, 10.25)
        self.workflow._challenge_until = 20
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([
            TextBox(10, 100, 200, 130, "\u6311\u6218\u7ed3\u675f", 1)])
        with self.assertLogs("src.core.combat.okww.progress", level="INFO") as logs:
            self.poll_okww(CombatCues(False), 11)
            self.workflow._stop_combat()
        self.backend.stop.assert_called_once_with(join=True)
        self.assertEqual(len(logs.output), 1)
        self.assertIsNone(self.workflow._warmup)

    def test_challenge_result_clears_wave_and_opening(self):
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([
            TextBox(10, 100, 200, 130, "完成上半挑战", 1)])
        self.poll_okww(CombatCues(True), 10)
        self.poll_okww(CombatCues(True), 11)
        self.backend.start.assert_not_called()
        self.poll_okww(CombatCues(True, locked=True), 11.5)
        self.poll_okww(CombatCues(True, locked=True), 11.75)
        self.backend.start.assert_called_once()
        self.backend.is_paused = True
        self.poll_okww(CombatCues(False), 12)
        self.workflow.ctx.ocr_service.query.return_value = OcrResult([
            TextBox(10, 100, 200, 130, "上半得分：1304", 1)])
        self.poll_okww(CombatCues(True), 13)
        self.poll_okww(CombatCues(True), 13.5)
        self.assertIsNone(self.workflow._warmup)
        self.backend.start.assert_called_once()

    def test_new_fight_after_long_idle_gets_new_warmup(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10)
        self.poll_okww(locked, 10.25)
        opening = self.backend.set_warmup.call_args.args[0]
        self.backend.is_paused = True
        self.poll_okww(CombatCues(False), 11)
        self.backend.is_paused = False
        self.poll_okww(locked, 25)
        self.poll_okww(locked, 25.25)
        self.assertIsNot(self.backend.set_warmup.call_args.args[0], opening)

    def test_hidden_hud_eventually_stops_worker(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10.0)
        self.poll_okww(locked, 10.25)
        self.poll_okww(CombatCues(False), 11.0)
        self.poll_okww(CombatCues(False), 17.0)
        self.poll_okww(CombatCues(False), 23.0)
        self.backend.stop.assert_called_once_with(join=True)

    def test_okww_worker_exit_rearms_after_two_fresh_frames(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10.0)
        self.poll_okww(locked, 10.25)
        self.backend.start.assert_called_once()

        self.backend.is_paused = True
        self.poll_okww(locked, 12.0)
        self.assertIsNone(self.workflow.combat_system)
        self.assertEqual(self.workflow._okww_recheck_until, 15.0)
        self.backend.stop.assert_called_once_with(join=True)
        self.backend.is_paused = False
        self.poll_okww(locked, 12.1)
        self.backend.start.assert_called_once()
        self.poll_okww(locked, 12.2)
        self.assertEqual(self.backend.start.call_count, 2)

    def test_escape_cancels_okww_recheck_while_worker_is_idle(self):
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10.0)
        self.poll_okww(locked, 10.25)
        self.backend.is_paused = True
        self.poll_okww(CombatCues(False), 12.0)

        with patch("src.service.explore_workflow.time.monotonic", return_value=12.1):
            self.workflow._on_press(None, True)
        self.assertEqual(self.workflow._okww_recheck_until, 0.0)
        self.poll_okww(locked, 12.2)
        self.poll_okww(locked, 12.3)
        self.backend.start.assert_called_once()
        self.target_input.click.assert_not_called()

    def test_okww_starts_when_lock_appears_after_initial_timeout(self):
        bar = CombatCues(True, enemy_bar=True)
        self.poll_okww(bar, 10.0)
        self.poll_okww(bar, 10.25)
        self.poll_okww(bar, 13.5)
        self.poll_okww(CombatCues(True, locked=True), 13.75)
        self.backend.start.assert_called_once_with(600, reset_camera=False)

    def test_okww_retries_missed_lock_after_cooldown_and_escape_cancels_retry(self):
        bar = CombatCues(True, enemy_bar=True)
        self.poll_okww(bar, 10.0)
        self.poll_okww(bar, 10.25)
        self.poll_okww(bar, 13.5)
        self.poll_okww(bar, 14.0)
        self.target_input.click.assert_called_once()
        self.poll_okww(bar, 15.5)
        self.assertEqual(self.target_input.click.call_count, 2)

        with patch("src.service.explore_workflow.time.monotonic", return_value=15.6):
            self.workflow._on_press(None, True)
        self.poll_okww(bar, 16.0)
        self.poll_okww(CombatCues(True, locked=True), 16.25)
        self.backend.start.assert_not_called()
        self.assertEqual(self.target_input.click.call_count, 2)

    def test_detection_follows_task_backend_and_keeps_wwa_poll_limiter(self):
        cases = (
            ({}, True, "wwa"),
            ({"CombatBackend": "WWA"}, True, "wwa"),
            ({"CombatBackend": "OKWW"}, False, "okww"),
        )
        for game, legacy_flag, expected in cases:
            with self.subTest(game=game):
                config = Config.from_dict({"Game": game, "Explore": {
                    "AutoCombat": True, "AutoCombatOnEngage": True, "AutoCombatOkwwDetection": legacy_flag,
                }})
                self.workflow.ctx.spec = TaskSpec(user_config=config.to_dict())
                cfg = ExploreRuntimeConfig(config.explore)
                self.workflow.ui.is_set.side_effect = [True, True, True, True, False]
                self.workflow.ui.grap.reset_mock()
                self.workflow._combat_limiter = Mock(side_effect=[0.0, 0.15, 0.05, 0.0])
                with (patch.object(self.workflow, "_poll_okww_combat") as okww,
                      patch.object(self.workflow, "_poll_combat") as wwa):
                    self.workflow._run_explore(cfg)
                self.assertEqual(self.workflow.ui.grap.call_count, 2)
                self.assertEqual(wwa.call_count, 2 if expected == "wwa" else 0)
                self.assertEqual(okww.call_count, 2 if expected == "okww" else 0)

    def test_only_okww_polls_each_idle_pass_until_the_window_expires(self):
        for name, expected in (("OKWW", [10.0, 10.1, 10.2, 13.0, 13.25]),
                               ("WWA", [10.0, 13.0, 13.25])):
            with self.subTest(backend=name):
                self.workflow.ctx.spec = TaskSpec(user_config={"Game": {"CombatBackend": name}})
                self.workflow._okww_recheck_until = 13.0
                self.workflow._combat_limiter.next_time = None
                passes = iter([10.0, 10.1, 10.2, 13.0, 13.1, 13.25])
                reads = []
                now = None

                def running():
                    nonlocal now
                    now = next(passes, None)
                    return now is not None

                self.workflow.ui.is_set.side_effect = running
                self.workflow.ui.grap.side_effect = lambda: reads.append(now) or Mock()
                with (patch("src.service.explore_workflow.time.monotonic", side_effect=lambda: now),
                      patch.object(self.workflow, "_poll_okww_combat"),
                      patch.object(self.workflow, "_poll_combat")):
                    self.workflow._run_explore(self.cfg)
                self.assertEqual(reads, expected)

    def test_automatic_only_enters_polling_loop(self):
        self.assertFalse(self.cfg.autoPickup)
        with (patch("src.service.explore_workflow.KeyListener"),
              patch.object(self.workflow, "_run_explore") as loop):
            self.workflow.execute()
        loop.assert_called_once_with(self.cfg)

    def test_okww_selection_keeps_hotkey_only_mode_when_auto_start_is_off(self):
        config = Config.from_dict({"Game": {"CombatBackend": "OKWW"}, "Explore": {"AutoCombat": True}})
        self.workflow.ctx.spec = TaskSpec(user_config=config.to_dict())
        self.workflow.ctx.runtime.cfg.explore = ExploreRuntimeConfig(config.explore)
        with (patch("src.service.explore_workflow.KeyListener") as listener,
              patch.object(self.workflow, "_run_explore") as loop):
            self.workflow.execute()
        listener.return_value.join.assert_called_once_with()
        loop.assert_not_called()

    def test_okww_hotkey_during_automatic_start_uses_existing_debounce(self):
        self.workflow.ctx.spec = TaskSpec(user_config={"Game": {"CombatBackend": "OKWW"}})
        locked = CombatCues(True, locked=True)
        self.poll_okww(locked, 10.0)
        self.poll_okww(locked, 10.25)
        with patch("src.service.explore_workflow.time.monotonic", return_value=10.4):
            self.workflow._on_click(None, True, "5")
        self.backend.stop.assert_not_called()
        self.backend.start.assert_called_once()
        with patch("src.service.explore_workflow.time.monotonic", return_value=10.8):
            self.workflow._on_click(None, True, "5")
        self.backend.stop.assert_called_once_with(join=True)

    def test_okww_first_hotkey_replaces_idle_worker(self):
        self.workflow.ctx.spec = TaskSpec(user_config={"Game": {"CombatBackend": "OKWW"}})
        previous = Mock(is_paused=True)
        self.workflow.combat_system = previous
        self.workflow._on_click(None, True, "5")
        previous.stop.assert_called_once_with(join=True)
        self.backend.start.assert_called_once_with(600, reset_camera=True)
        self.assertIs(self.workflow.combat_system, self.backend)
        self.assertFalse(self.workflow._automatic_combat)

    def test_okww_background_poll_locks_and_starts_without_activating_window(self):
        self.workflow.ctx.spec = TaskSpec(user_config={"Game": {"CombatBackend": "OKWW"}})
        self.workflow.ctx.window_service.is_foreground_window.return_value = False
        self.workflow.ui.is_set.side_effect = [True, False]
        self.workflow._combat_limiter = Mock(return_value=0)
        with patch.object(self.workflow, "_poll_okww_combat") as poll:
            self.workflow._run_explore(self.cfg)
        poll.assert_called_once()
        self.workflow.ui.activate.assert_not_called()
        self.workflow.ui.is_set.side_effect = None
        self.workflow.ui.is_set.return_value = True
        bar = CombatCues(True, enemy_bar=True)
        self.poll_okww(bar, 10.0)
        self.poll_okww(bar, 10.25)
        self.target_input.click.assert_called_once()
        self.poll_okww(CombatCues(True, locked=True), 10.5)
        self.assertIs(self.backend.allow_background, True)
        self.backend.start.assert_called_once_with(600, reset_camera=False)

    def test_hotkey_suppresses_current_engagement(self):
        self.poll(True, 10.0)
        self.poll(True, 10.3)
        self.backend.start.assert_called_once_with(600, reset_camera=True)
        self.assertFalse(self.backend.auto_pickup)
        with patch("src.service.explore_workflow.time.monotonic", return_value=10.4):
            self.workflow._on_click(None, True, "5")
        self.backend.stop.assert_called_once_with(join=True)
        self.poll(True, 11.0)
        self.poll(True, 11.3)
        self.backend.start.assert_called_once()
        self.poll(False, 14.4)
        self.poll(True, 16.0)
        self.poll(True, 16.3)
        self.assertEqual(self.backend.start.call_count, 2)

    def test_auto_stops_when_cues_clear_and_manual_start_still_works(self):
        self.poll(True, 10.0)
        self.poll(True, 10.3)
        self.poll(False, 12.0)
        self.backend.stop.assert_not_called()
        self.poll(False, 13.4)
        self.backend.stop.assert_called_once()
        self.workflow._on_click(None, True, "5")
        self.backend.start.assert_called_with(600, reset_camera=True)
        self.assertTrue(self.backend.auto_pickup)
        self.poll(False, 20.0)
        self.assertIs(self.workflow.combat_system, self.backend)
        self.workflow._on_press(None, True)
        self.assertIsNone(self.workflow.combat_system)

    def test_wwa_stop_retires_paused_worker(self):
        backend = CombatSystem(Mock(), Mock())
        backend.is_async = True
        backend.set_resonators(["None"], is_print=False)
        backend.start(10, reset_camera=False)
        worker = backend._thread
        try:
            backend.pause()
        finally:
            backend.stop(join=True)
        self.assertFalse(worker.is_alive())
        backend.control_service.camera_reset.assert_not_called()
