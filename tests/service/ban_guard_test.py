import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.core.exceptions import StopError
from src.service.ban_guard import check_result, is_ban_dialog


class BanGuardTest(unittest.TestCase):
    def test_dialog_with_split_ocr(self):
        lines = ["封禁", "该账号由于使用第三方软件，已经被", "封禁，剩余时间0天23小时58分钟", "退出游戏"]
        self.assertTrue(is_ban_dialog(lines))
        self.assertTrue(is_ban_dialog(["該帳號已被封禁", "退出遊戲"]))
        for other in ([], ["账号在其他设备登录", "退出游戏"], ["登录超时", "退出游戏"],
                      ["封禁", "退出游戏"], ["使用第三方软件可能会被封禁", "退出游戏"]):
            self.assertFalse(is_ban_dialog(other))

    def test_ban_prevents_next_account(self):
        from src.core import tasks
        from src.core.workflow import NodeContext
        ctx = NodeContext(ipc=Mock(daily_run=None))
        ctx.ipc.ban_alarm = threading.Event()
        ctx.runtime.stop_event = threading.Event()
        ctx.runtime.stop_event.set()
        result = SimpleNamespace(results=[SimpleNamespace(text="该账号已经被封禁，剩余时间1天")])
        with (patch("src.service.saved_accounts.SavedAccountSwitcher") as switch,
              patch.object(tasks, "_begin_daily_run"),
              patch("src.service.daily_workflow.DailyWorkflow") as workflow):
            switch.return_value.enter.side_effect = lambda suffix: check_result(ctx, result)
            with self.assertRaises(StopError):
                tasks._run_daily_accounts(ctx, ("1001", "1002"))
            switch.return_value.enter.assert_called_once_with("1001")
            switch.return_value.return_after_disconnect.assert_not_called()
            workflow.assert_not_called()
            self.assertFalse(ctx.runtime.stop_event.is_set())
            self.assertTrue(ctx.ipc.ban_alarm.is_set())

    def test_emergency_stops_all_and_exits_even_if_offline(self):
        from src.controller.main_controller import MainController
        server = MainController.__new__(MainController)
        server.ban_alarm = threading.Event()
        server.ban_alarm.set()
        server.task_monitor = Mock()
        server.daily_sender = Mock()
        server.daily_run = Mock(value="test-run")
        server.gui_win_id = 1
        server.running_tasks = {"DailyTask": (Mock(), Mock(), None, None), "ExploreTask": (Mock(), Mock(), None, None)}
        with (patch("src.service.daily_notifications.publish", return_value=False) as publish,
              patch("src.gui.common.globals.globalSignal") as signal,
              patch("sys.argv", ["wwa"]),
              self.assertLogs("src.controller.main_controller", "ERROR")):
            order = []
            server.daily_sender.wait_for_sync.side_effect = lambda run, deadline: order.append(("sync", run))
            server.task_monitor._close_game.side_effect = lambda wait: order.append(("game", wait))
            signal.sysExitSignal.emit.side_effect = lambda code: order.append("exit")
            server._wait_for_ban()
            self.assertEqual(order, [("sync", "test-run"), ("game", False), "exit"])
            for task, event, _, _ in server.running_tasks.values():
                event.clear.assert_called_once()
                task.stop.assert_called_once()
            publish.assert_called_once()
            self.assertTrue(publish.call_args.kwargs["urgent"])
            signal.sysExitSignal.emit.assert_called_once_with(1)

    def test_urgent_alert_has_priority_and_short_timeout(self):
        from src.service import daily_notifications as notices
        with (patch.object(notices.win32cred, "CredRead", return_value={"CredentialBlob": "mock".encode("utf-16le")}),
              patch.object(notices.requests, "post") as post):
            post.return_value.__enter__.return_value.status_code = 200
            self.assertTrue(notices.publish("封禁警报", urgent=True))
            self.assertEqual(post.call_args.kwargs["headers"]["Priority"], "5")
            self.assertEqual(post.call_args.kwargs["timeout"], (3, 4))

    def test_exit_only_for_successful_final_daily(self):
        from src.controller.main_controller import TaskMonitor
        for status, enabled, close_game, busy, closed in (
            ("finished", True, True, False, True),
            ("finished", True, False, False, True),
            ("finished", False, True, False, True),
            ("failed", True, True, False, True),
            ("finished", False, False, False, True),
            ("finished", True, True, True, True),
            ("finished", True, True, False, False),
        ):
            monitor = TaskMonitor.__new__(TaskMonitor)
            monitor.parent = Mock()
            monitor.parent.ban_alarm = threading.Event()
            monitor.parent.active_task_names.return_value = {"ExploreTask"} if busy else set()
            monitor.rt_cfg = Mock()
            monitor.rt_cfg.daily.exitAfterDaily = enabled
            monitor.rt_cfg.daily.closeGameAfterDaily = close_game
            monitor._monitor_event = threading.Event()
            monitor._monitor_event.set()
            monitor.game_path = None
            monitor.cloud = False
            monitor._close_game = Mock(return_value=closed)
            ipc = Mock()
            ipc.event_queue.get.return_value = {"task": {"DailyTask": status}}
            process = Mock()
            process.is_alive.return_value = False
            monitor.running_tasks = {"DailyTask": (process, Mock(), None, ipc)}
            with (patch("src.controller.main_controller.DailyReporter"),
                  patch("src.gui.common.globals.globalSignal") as signal):
                with patch("src.util.hwnd_util.close_game_launcher") as launcher:
                    monitor._monitor_daily()
                success = not busy and status == "finished"
                if success and (enabled or close_game):
                    monitor.parent.daily_sender.wait_for_sync.assert_called_once()
                if success and close_game:
                    monitor._close_game.assert_called_once_with(wait=False)
                else:
                    monitor._close_game.assert_not_called()
                if success and close_game and closed:
                    launcher.assert_called_once_with(monitor.game_path)
                else:
                    launcher.assert_not_called()
                if success and enabled and closed:
                    signal.sysExitSignal.emit.assert_called_once_with(0)
                else:
                    signal.sysExitSignal.emit.assert_not_called()

    def test_launcher_matches_install_directory(self):
        from src.util import hwnd_util
        own, other = Mock(), Mock()
        for proc in (own, other):
            proc.info = {"name": "launcher.exe"}
        own.exe.return_value = "C:/WW/launcher.exe"
        other.exe.return_value = "D:/Other/launcher.exe"
        with patch.object(hwnd_util.psutil, "process_iter", return_value=[own, other]):
            hwnd_util.close_game_launcher("C:/WW/Wuthering Waves Game/Wuthering Waves.exe")
        own.terminate.assert_called_once()
        other.terminate.assert_not_called()
