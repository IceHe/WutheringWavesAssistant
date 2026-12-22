import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import win32api
import win32con

from src.config.config import CombatBackend, Config
from src.core.combat.backend import combat_backend, create_combat_system
from src.core.combat.combat_system import CombatSystem
from src.core.combat.okww.backend import OKWWCombatSystem
from src.core.pages import UIOp
from src.core.runtime import RuntimeConfig
from src.core.workflow import TaskSpec
from src.service.control_service import Win32ControlServiceImpl


def task_spec(backend=None):
    game = {} if backend is None else {"CombatBackend": backend}
    return TaskSpec(user_config=Config.from_dict({"Game": game}).to_dict())


class CombatSelectionTest(unittest.TestCase):
    def test_old_config_uses_wwa(self):
        context = SimpleNamespace(spec=task_spec())
        self.assertEqual(combat_backend(context.spec), CombatBackend.WWA)
        self.assertIsInstance(create_combat_system(context, Mock(), Mock()), CombatSystem)

    def test_okww_selection_keeps_original_wwa_guidebook_input(self):
        spec = task_spec("OKWW")
        event = threading.Event()
        event.set()
        window = SimpleNamespace(window=42)
        context = SimpleNamespace(spec=spec, _container=Mock(window_service=lambda: window),
                                  runtime=SimpleNamespace(stop_event=event, cfg=RuntimeConfig(spec.user_config)))
        control = Win32ControlServiceImpl(context, window)
        context.control_service = control
        combat = create_combat_system(context, control, Mock())

        with patch("win32gui.PostMessage") as post:
            context.control_service.guidebook()
            UIOp(context).click(450, 300)
            pos = win32api.MAKELONG(450, 300)
            self.assertEqual(post.call_args_list, [
                call(42, win32con.WM_KEYDOWN, win32con.VK_F2, 0),
                call(42, win32con.WM_KEYUP, win32con.VK_F2, 0),
                call(42, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, pos),
                call(42, win32con.WM_LBUTTONUP, 0, pos),
            ])
            post.reset_mock()
            combat._runtime._input.key_down("E")
            combat._runtime._input.key_up("E")
            scan = (win32api.MapVirtualKey(ord("E"), 0) << 16) | 1
            self.assertEqual(post.call_args_list, [
                call(42, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0),
                call(42, win32con.WM_KEYDOWN, ord("E"), scan),
                call(42, win32con.WM_KEYUP, ord("E"), scan | (3 << 30)),
            ])

    def test_node_context_uses_snapshot_and_controls(self):
        from src.config.config import ConfigSnapshot
        event = threading.Event()
        event.set()
        config = Config.from_dict({"Game": {"CombatBackend": "OKWW"}, "Controls": {"ResonanceSkill": "K"}})
        spec = TaskSpec(user_config=ConfigSnapshot("param-config.json", config.to_json()))
        context = SimpleNamespace(spec=spec, _container=Mock(),
                                  runtime=SimpleNamespace(stop_event=event, cfg=RuntimeConfig(spec.user_config)))
        combat = create_combat_system(context, Mock(), Mock())
        self.assertIsInstance(combat, OKWWCombatSystem)
        self.assertIs(combat._task_event, event)
        self.assertEqual(combat._runtime._input._controls.resonanceSkill, "K")

    def test_cli_and_gui_submission_share_the_task_snapshot(self):
        from src import application
        from src.controller.main_controller import MainController
        from src.util import file_util

        selected = []

        def start_task(*, args, **options):
            event, spec, _ = args
            def start():
                selected.append(combat_backend(spec))
                event.clear()

            return Mock(start=start)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "param-config.json"
            path.write_text('{"Game": {"CombatBackend": "OKWW"}}', encoding="utf-8")
            monitor = Mock(game_path="game.exe", game_launch=None)

            with (patch.object(file_util, "get_temp_config", return_value=path),
                  patch("src.controller.main_controller.ProcessBridge"),
                  patch("src.controller.main_controller.TaskMonitor", return_value=monitor),
                  patch("src.core.tasks.ExploreTask.build", side_effect=start_task)):
                main = MainController()
                self.assertTrue(main.execute("ExploreTask", "START")[0])
                with (patch.object(application, "before"),
                      patch("sys.argv", ["main.py", "--task", "ExploreTask"])):
                    application.run()

        self.assertEqual(selected, [CombatBackend.OKWW, CombatBackend.OKWW])

    def test_boss_task_dispatch_preserves_the_selected_backend(self):
        from src.core.tasks import boss_task
        for bosses in (["Dreamless"], ["Dreamless", "Jue"]):
            spec = task_spec("OKWW")
            spec.user_config["BossRush"]["BossName"] = bosses
            context = Mock()
            context.spec = spec
            with patch("src.core.tasks.task_init", return_value=(context, None)), \
                    patch("src.core.tasks.create_parent_monitor"), \
                    patch("src.core.tasks.create_mouse_reset_monitor"), \
                    patch("src.core.tasks.time.sleep"), \
                    patch("src.core.tasks.release_press_key"), \
                    patch("src.service.boss_workflow.BossWorkflow") as workflow:
                boss_task(None, spec, None)
            workflow.assert_called_once_with(context)
            workflow.return_value.execute.assert_called_once_with()
            self.assertEqual(combat_backend(spec), CombatBackend.OKWW)

    def test_initialization_error_is_reported(self):
        context = SimpleNamespace(spec=task_spec("OKWW"), _container=Mock())
        context._container.window_service.side_effect = RuntimeError("no window")
        with self.assertLogs("src.core.combat.backend", level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "no window"):
                create_combat_system(context, Mock(), Mock())


class CombatSettingsTest(unittest.TestCase):
    def test_qt_selector_restores_option_saved_for_next_task(self):
        from PySide6.QtCore import QTranslator
        from PySide6.QtWidgets import QApplication

        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            app = QApplication.instance() or QApplication([])
        from src.gui.common.config import paramConfig
        from src.gui.view.home_interface import BasicSettingWidget

        translations = Path(__file__).resolve().parents[2] / "src/gui/resource/i18n/gallery.zh_CN.qm"
        translator = QTranslator()
        self.assertTrue(translator.load(str(translations)))
        app.installTranslator(translator)
        self.addCleanup(app.removeTranslator, translator)

        original = paramConfig.get(paramConfig.combatBackend)
        self.addCleanup(paramConfig.set, paramConfig.combatBackend, original, False)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "param-config.json"
            with patch.object(paramConfig._cfg, "file", path):
                paramConfig.set(paramConfig.combatBackend, "WWA", save=False)
                widget = BasicSettingWidget()
                box = widget.combatBackendComboBox
                self.assertEqual(box.currentData(), "WWA")
                self.assertEqual(widget.formLayout.labelForField(box).text(), "\u89d2\u8272\u6218\u6597\u903b\u8f91:")
                box.setCurrentIndex(box.findData("OKWW"))
                spec = TaskSpec(user_config=Config.load(path).to_dict())
                self.assertEqual(combat_backend(spec), CombatBackend.OKWW)

                paramConfig.set(paramConfig.combatBackend, "WWA", save=False)
                paramConfig.load(path)
                reopened = BasicSettingWidget()
                self.assertEqual(reopened.combatBackendComboBox.currentData(), "OKWW")
                reopened.close()
                widget.close()
