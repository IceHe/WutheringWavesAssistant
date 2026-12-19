import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import numpy as np
import win32gui

from src.config.config import Config, SpecialRoute
from src.core import tasks
from src.core.geometry import BBox, Scaler, TextBox
from src.core.i18n import I18nText, I18nTr, Language
from src.core.pages import OcrResult
from src.core.runtime import RuntimeConfig
from src.core.workflow import NodeContext, TaskSpec
from src.service import daily_workflow, special_routes
from src.service.special_routes import (
    BEACON_MARKER, FLIGHT, MAP_AREAS, MAP_REGIONS, MAP_SELECTOR_TITLE, MAP_SWITCH_BUTTON, MAP_SWITCH_LABEL, NEXUS_MARKER,
    RIFT_MARKER, ROCK_WALKS, ROCKS_NORTH,
    TRUCKS, UTILITY_NAME, UTILITY_WHEEL, UTILITY_WHEEL_LABEL, VAULT, SpecialRoutes, asset, locate_map_marker,
    trace_tiles,
)


class SpecialRoutesTest(unittest.TestCase):
    def setUp(self):
        self.tr = I18nTr(Language.ZH)
        self.routes = SpecialRoutes(SimpleNamespace(tr=self.tr, control_service=Mock()))
        self.ui = self.routes.ui = Mock()
        self.ui.sleep.return_value = self.ui.snapshot.return_value = self.ui
        self.ui.wait.return_value.until.side_effect = self.poll

    @staticmethod
    def poll(check):
        for _ in range(4):
            if result := check():
                return result

    def test_retries_switch_button_until_the_region_selector_is_visible(self):
        button = BBox(1250, 825, 1345, 852)
        selector_open = False

        def search(label, roi):
            visible_roi = MAP_SELECTOR_TITLE if selector_open else MAP_SWITCH_BUTTON
            if label == MAP_SWITCH_LABEL and roi == visible_roi:
                return [button]

        def click(x, y):
            nonlocal selector_open
            self.assertEqual((x, y), button.center)
            selector_open = self.routes.click_map.call_count == 2

        self.ui.search.side_effect = search
        self.routes.click_map = Mock(side_effect=click)

        self.assertTrue(self.routes.open_map_selector())
        self.assertEqual(self.routes.click_map.call_count, 2)

    def test_recognizes_open_selector_when_title_contains_the_icon_or_is_missing(self):
        scaler = Scaler(cur_wh=(1600, 900))
        icon_and_title = TextBox(876, 43, 1012, 71, "台切换地图", 0.865)
        roya = TextBox(900, 127, 1001, 157, "罗伊冰原", 0.999)
        rinascita = TextBox(897, 212, 1003, 246, "黎那汐塔", 0.997)
        for boxes in ([icon_and_title], [roya, rinascita]):
            with self.subTest(boxes=boxes):
                result = OcrResult(boxes)
                self.ui.search.side_effect = lambda label, roi: result.search(label, scaler.as_bbox(roi))
                self.routes.click_map = Mock()

                self.assertTrue(self.routes.open_map_selector())
                self.routes.click_map.assert_not_called()

    def test_click_map_uses_the_foreground_client_origin(self):
        window = self.routes.ctx.window_service = Mock()
        window.get_client_rect_on_screen.return_value = (22, 31, 1622, 931)
        window.is_foreground_window.return_value = True

        with (
            patch.object(special_routes.pydirectinput, "mouseDown") as mouse_down,
            patch.object(special_routes.pydirectinput, "mouseUp") as mouse_up,
        ):
            self.routes.click_map(1304, 839)

        self.routes.control.set_mouse_position.assert_called_once_with(1326, 870)
        mouse_down.assert_called_once_with(_pause=False)
        mouse_up.assert_called_once_with(_pause=False)
        self.ui.click.assert_not_called()

    def check_map_selection(self, destination, states, transitions):
        clicks = []
        visible = set(states)

        def click_text(label, roi):
            entry = label, roi
            if entry not in visible:
                return False
            clicks.append(entry)
            visible.update(transitions.get(entry, ()))
            return True

        self.ui.search.side_effect = lambda label, roi: (label, roi) in visible
        self.routes.click_map_text = Mock(side_effect=click_text)
        self.assertTrue(self.routes.select_map_area(destination))
        return clicks

    def test_expands_rinascita_then_selects_ragunna_and_route_area(self):
        region = self.tr(I18nText.Rinascita), MAP_REGIONS
        ragunna = self.tr(I18nText.Ragunna), MAP_REGIONS
        for destination in (ROCKS_NORTH, VAULT):
            with self.subTest(area=destination.area):
                area = destination.area, MAP_AREAS
                clicks = self.check_map_selection(destination, (region,), {region: (ragunna,), ragunna: (area,)})
                self.assertEqual(clicks, [region, ragunna, area])

    def test_leaves_already_expanded_rinascita_open(self):
        region = self.tr(I18nText.Rinascita), MAP_REGIONS
        ragunna = self.tr(I18nText.Ragunna), MAP_REGIONS
        area = ROCKS_NORTH.area, MAP_AREAS
        clicks = self.check_map_selection(ROCKS_NORTH, (region, ragunna), {ragunna: (area,)})
        self.assertEqual(clicks, [ragunna, area])

    def test_selects_directly_listed_area_without_requiring_a_subregion(self):
        region = self.tr(I18nText.RoyaFrostlands), MAP_REGIONS
        area = TRUCKS.area, MAP_AREAS
        clicks = self.check_map_selection(TRUCKS, (region,), {region: (area,)})
        self.assertEqual(clicks, [region, area])

    def test_finds_marker_center_despite_offset_in_terrain_projection(self):
        for marker in (BEACON_MARKER, RIFT_MARKER, NEXUS_MARKER):
            with self.subTest(marker=marker):
                reference = asset(marker.image)
                frame = np.zeros((360, 640, 3), dtype=np.uint8)
                height, width = reference.shape[:2]
                frame[60:60 + height, 80:80 + width] = reference
                frame = cv2.resize(frame, (1600, 900))
                x, y = ((marker.center[0] + 80) * 2.5, (marker.center[1] + 60) * 2.5)
                point = locate_map_marker(frame, (x + 15, y + 20), marker)
                self.assertIsNotNone(point)
                np.testing.assert_allclose(point, (x, y), atol=3)

    def test_travel_does_not_click_terrain_when_the_beacon_is_missing(self):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        reference = asset(ROCKS_NORTH.map_image)
        height, width = reference.shape[:2]
        frame[:height, :width] = reference
        self.ui.grap.return_value = frame
        self.ui.search.side_effect = lambda text, roi=None: (text, roi) == (MAP_SWITCH_LABEL, MAP_SWITCH_BUTTON)
        self.routes.open_map_selector = Mock(return_value=True)
        self.routes.select_map_area = Mock(return_value=True)
        self.routes.click_map = Mock()
        self.routes.matcher = Mock()
        self.routes.matcher.match.return_value = SimpleNamespace(inliers=30, inlier_ratio=0.9)
        self.routes.matcher.feature_to_scene.return_value = (382, 47)  # The old point below the beacon.

        with self.assertLogs("src.service.special_routes", level="WARNING"):
            self.assertFalse(self.routes.travel(ROCKS_NORTH, start_trace="rocks_north"))
        self.routes.click_map.assert_not_called()

    def test_starts_at_current_beacon_without_opening_the_map(self):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        frame[8:72, 8:72] = next(trace_tiles("rocks_north", 1))
        self.ui.grap.return_value = cv2.resize(frame, (1600, 900))

        with self.assertLogs("src.service.special_routes", level="INFO") as logs:
            self.assertTrue(self.routes.travel(ROCKS_NORTH, start_trace="rocks_north"))

        self.routes.control.map.assert_not_called()
        self.assertFalse(self.routes.at_route_start("rocks_rift"))
        self.assertIn("already at the route start (rocks_north)", logs.output[0])

    def test_returns_to_overworld_when_player_marker_covers_the_destination(self):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        reference = asset(ROCKS_NORTH.map_image)
        height, width = reference.shape[:2]
        frame[70:70 + height, 60:60 + width] = reference
        self.ui.grap.return_value = frame
        self.ui.search.side_effect = lambda text, roi=None: (text, roi) == (MAP_SWITCH_LABEL, MAP_SWITCH_BUTTON)
        self.ui.esc.return_value = self.ui
        self.ui.wait_back_home.return_value = True
        self.routes.open_map_selector = Mock(return_value=True)
        self.routes.select_map_area = Mock(return_value=True)
        self.routes.click_map = Mock()
        self.routes.matcher = Mock()
        self.routes.matcher.match.return_value = SimpleNamespace(inliers=30, inlier_ratio=0.9)
        self.routes.matcher.feature_to_scene.return_value = (429, 114)  # Player arrow in the test crop.

        with self.assertLogs("src.service.special_routes", level="INFO") as logs:
            self.assertTrue(self.routes.travel(ROCKS_NORTH, start_trace="rocks_north"))

        self.ui.esc.assert_called_once()
        self.routes.click_map.assert_not_called()
        self.assertIn("player marker is at the route start (rocks_north)", logs.output[0])

    def test_opens_keyboard_wheel_with_tab_and_selects_the_recognized_slot(self):
        self.routes.ctx.window_service = Mock()
        self.routes.ctx.window_service.is_foreground_window.return_value = True
        self.routes.ctx.window_service.get_client_rect_on_screen.return_value = (10, 20, 1610, 920)
        self.ui.search.side_effect = lambda text, roi: (text, roi) in {
            (UTILITY_WHEEL_LABEL, UTILITY_WHEEL), (FLIGHT, UTILITY_NAME),
        }

        self.assertTrue(self.routes.select_utility(FLIGHT))
        self.assertEqual(self.routes.control.mock_calls, [
            call.key_down("TAB"), call.set_mouse_position(968, 434), call.key_up("TAB"),
        ])
        self.ui.click.assert_called_once_with(958, 414)
        self.routes.control.use_utility.assert_not_called()

    def test_turn_retries_a_denied_focus_request_before_moving_the_camera(self):
        window = self.routes.ctx.window_service = Mock(window=42)
        window.is_foreground_window.side_effect = [False, False, False, True]
        self.ui.wait.return_value.until.side_effect = lambda check: check() or check()

        with (
            patch.object(special_routes.hwnd_util, "set_foreground_window",
                         side_effect=[win32gui.error("Foreground request denied"), None]) as focus,
            patch.object(special_routes.pydirectinput, "moveRel") as mouse_move,
        ):
            self.routes.rotate(45)

        self.assertEqual(focus.call_args_list, [call(42), call(42)])
        mouse_move.assert_called_once_with(108, 0, relative=True, _pause=False)

    def test_starts_rock_route_and_breaks_rocks_before_requiring_flight(self):
        self.routes.travel = Mock(return_value=True)
        self.routes.approach = Mock(return_value=True)
        self.routes.aim = Mock()
        self.routes.move = Mock()
        self.routes.break_rocks = Mock(return_value=True)
        self.routes.select_utility = Mock(return_value=False)
        actions = Mock()
        actions.attach_mock(self.routes.control.jump, "jump")
        actions.attach_mock(self.routes.break_rocks, "break_rocks")
        actions.attach_mock(self.routes.select_utility, "select_utility")

        with self.assertLogs("src.service.special_routes", level="WARNING") as logs:
            self.assertFalse(self.routes.brittle_rocks())

        self.routes.travel.assert_called_once_with(ROCKS_NORTH, start_trace="rocks_north")
        self.assertEqual(self.routes.approach.call_count, ROCK_WALKS[0][1].launches[0] + 1)
        self.assertEqual(actions.mock_calls, [call.jump(), call.break_rocks(), call.break_rocks(), call.select_utility(FLIGHT)])
        self.assertIn("Flight utility not found at takeoff (rocks_north #10)", logs.output[0])
        self.routes.control.use_utility.assert_not_called()


class DailySpecialRoutesTest(unittest.TestCase):
    def setUp(self):
        self.event = Event()
        self.event.set()
        self.spec = TaskSpec(gui_win_id=10, game_path=r"C:\Games\Wuthering Waves.exe", user_config=Config.from_dict({
            "Daily": {"SpecialRoutes": [SpecialRoute.BRITTLE_ROCKS], "StartGame": False},
        }).to_dict())

    def test_foreground_launcher_hands_focus_to_the_game_and_daily_worker(self):
        task = tasks.DailyTask.build(args=(self.event, self.spec, Mock()))
        with (
            patch.object(tasks, "Process") as process,
            patch.object(tasks.hwnd_util, "is_foreground_window", return_value=True) as is_foreground,
            patch.object(tasks.hwnd_util, "get_hwnd", return_value=42) as get_hwnd,
            patch.object(tasks.hwnd_util, "allow_set_foreground_window") as allow_focus,
            patch.object(tasks.hwnd_util, "set_foreground_window") as focus,
        ):
            process.return_value.pid = 123
            self.assertIs(task.start(), task)

        process.return_value.start.assert_called_once_with()
        is_foreground.assert_called_once_with(10)
        get_hwnd.assert_called_once_with(self.spec.game_path, force=True)
        allow_focus.assert_called_once_with(123)
        focus.assert_called_once_with(42)

    def test_route_worker_does_not_lower_the_game_or_reset_the_camera_cursor(self):
        ctx = Mock()
        ctx.runtime.cfg = RuntimeConfig(self.spec.user_config)
        with (
            patch.object(tasks, "task_init", return_value=(ctx, None)),
            patch.object(tasks, "create_parent_monitor"),
            patch.object(tasks, "create_mouse_reset_monitor") as reset_mouse,
            patch.object(tasks.hwnd_util, "set_window_below_another") as lower_game,
            patch.object(tasks, "release_press_key"),
            patch.object(tasks.time, "sleep"),
            patch.object(daily_workflow, "DailyWorkflow") as workflow,
        ):
            tasks.daily_task(self.event, self.spec, Mock())

        workflow.return_value.execute.assert_called_once_with()
        lower_game.assert_not_called()
        reset_mouse.assert_not_called()

    def test_last_route_reports_its_result_without_returning_to_the_terminal(self):
        for succeeded in (True, False):
            with self.subTest(succeeded=succeeded):
                ctx = NodeContext(spec=self.spec)
                ctx.runtime.cfg = RuntimeConfig(self.spec.user_config)
                ctx.runtime.stop_event = self.event
                workflow = daily_workflow.DailyWorkflow(ctx)
                workflow.local.teamFSM.set_enabled(False)
                workflow.local.guidebookFSM.set_enabled(False)
                ctx.runtime.taskFSM = workflow.fsm
                workflow.fsm.start()
                names = daily_workflow.NodeName
                with patch.object(daily_workflow, "SpecialRoutes") as route:
                    route.return_value.execute.return_value = succeeded
                    workflow.engine.run(ctx, daily_workflow.__name__, start_node=names.doSpecialRoute,
                                        local=workflow.local, embedded=True)

                route.return_value.execute.assert_called_once_with(SpecialRoute.BRITTLE_ROCKS)
                self.assertEqual([node for _, node in workflow.engine.history], [names.doSpecialRoute, names.endNode])
                self.assertEqual(workflow.fsm.is_finished, succeeded)
