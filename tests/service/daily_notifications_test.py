import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.service import daily_notifications as notices
from src.service.daily_stats import Recorder


class DailyNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.submit = self.enterContext(patch.object(notices._sender, "submit"))
        self.report = notices.DailyReporter(None)
        self.error = self.enterContext(patch.object(self.report, "game_error", return_value=None))

    def test_kick_then_next_account_and_final_batch_failure(self):
        self.report.handle("start", "0123")
        self.report.handle("run", "first")
        self.report.handle("finish", "被顶号，日常中断")
        self.report.handle("start", "4567")
        self.report.handle("finish", "登录超时")
        self.report.finish("日常失败")
        calls = self.submit.call_args_list
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[1].args[1:], ("尾号 0123", "被顶号，日常中断", "first"))
        self.assertEqual(calls[3].args[1:], ("尾号 4567", "登录超时", None))

    def test_missing_window_debounce_and_crash(self):
        self.report.handle("start", "")
        self.error.return_value = "游戏窗口丢失，可能已退出"
        for _ in range(4):
            self.report.check_game()
        self.assertEqual(self.submit.call_count, 1)
        self.error.return_value = "游戏崩溃"
        self.report.check_game()
        self.report.finish("日常进程意外退出")
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.submit.call_args.args[2], "游戏崩溃")

    def test_summary_is_for_one_run_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.db"
            Recorder("1234", path).record("周本", "昨天", 60, 180)
            rec = Recorder("1234", path)
            rec.uid = "900000001"
            rec.record("计划", '["甲","乙"]')
            rec.record("聚落", "甲")
            rec.record("凝素领域", "陨翼云渊", 80, 60)
            rec.record("凝素领域", "陨翼云渊", 40, 20)
            row = notices.run_summary(rec.run, path)
            text = notices.result_text("尾号 1234", "日常完成", row)
            self.assertIn("本次消耗 120 体力，剩余 20", text)
            self.assertIn("聚落 1/2 甲", text)
            self.assertIn("900000001", text)
            self.assertNotIn("昨天", text)

    def test_transport_uses_utf8(self):
        with patch.object(notices.win32cred, "CredRead", return_value={"CredentialBlob": "mock".encode("utf-16le")}), \
                patch.object(notices.requests, "post") as post:
            post.return_value.__enter__.return_value.status_code = 200
            self.assertTrue(notices.publish("准备开始"))
            self.assertEqual(post.call_args.kwargs["data"].decode(), "准备开始")
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer mock")
