import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.service.daily_stats import Recorder, game_day, parse_uid, summaries


class DailyStatsTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(root) / "stats.db"
        self.rec = Recorder("0123", self.path)

    def test_late_uid_and_repeated_runs(self):
        self.rec.record("计划", '["南原", "北原"]')
        self.rec.record("聚落", "南原")
        self.rec.record("无音区", "甲", 120, 120)
        self.rec.identify(SimpleNamespace(bbox_result=[SimpleNamespace(text="UID： 123 456 789")]))
        other = Recorder("0123", self.path)
        other.uid = "123456789"
        other.record("聚落", "南原")
        other.record("凝素领域", "乙", 80, 40)
        other.record("凝素领域", "乙", 40, 0)
        other.uid = "123456780"
        other.record("周本", "丙", 60, 30)
        a, b, c = summaries(game_day(), self.path, ["0123", "4567"])
        self.assertEqual((a.uid, a.spent, a.balance), ("123456789", 240, 0))
        self.assertEqual(a.claims["凝素领域", "乙"], 2)
        self.assertEqual(a.cleared, {"南原"})
        self.assertEqual(a.plan, ["南原", "北原"])
        self.assertEqual((b.uid, b.spent), ("123456780", 60))
        self.assertEqual((c.suffix, c.time), ("4567", ""))

    def test_day_and_week_boundaries(self):
        self.assertEqual(game_day(datetime(2026, 1, 5, 3, 59)), date(2026, 1, 4))
        self.assertEqual(game_day(datetime(2026, 1, 5, 4)), date(2026, 1, 5))
        with patch("src.service.daily_stats.game_day", return_value=date(2026, 1, 3)):
            self.rec.record("周本", "甲", 60, 100)
            self.rec.record("游园通关")
            self.rec.record("游园上限")
        sunday, = summaries(date(2026, 1, 4), self.path, ["0123"])
        self.assertEqual((sunday.weekly, sunday.week_games, sunday.games, sunday.spent), (1, 1, 0, 0))
        self.assertTrue(sunday.game_limit)
        monday, = summaries(date(2026, 1, 5), self.path, ["0123"])
        self.assertEqual((monday.weekly, monday.week_games), (0, 0))
        self.assertFalse(monday.game_limit)

    def test_unidentified_sessions_are_separate(self):
        self.assertEqual(parse_uid("123456789"), "")
        self.assertEqual(parse_uid("UID:123456789012"), "")
        for _ in range(2):
            Recorder(path=self.path).record("体力", balance=100)
        self.assertEqual(len(summaries(game_day(), self.path)), 2)

    def test_unique_uid_links_standalone_games_and_weekly_quota(self):
        self.rec.uid = "123456789"
        self.rec.record("周本剩余", "2")
        self.rec.record("周本", "甲", 60, 60)
        standalone = Recorder(path=self.path)
        standalone.uid = self.rec.uid
        standalone.record("游园通关")
        row, = summaries(game_day(), self.path)
        self.assertEqual((row.games, row.weekly, row.remaining), (1, 1, 1))
        second = Recorder("4567", self.path)
        second.uid = self.rec.uid
        second.record("体力", balance=100)
        self.assertEqual(len(summaries(game_day(), self.path)), 3)

    def test_storage_failure_does_not_interrupt_task(self):
        with self.assertLogs("src.service.daily_stats", "WARNING"):
            Recorder(path=self.path.parent).record("体力", balance=1)
