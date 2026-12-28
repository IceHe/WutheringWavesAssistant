import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from src.service import daily_sync as sync
from src.service.daily_stats import Recorder


class SyncTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "queue.db"
        self.rec = Recorder("00Aa", self.path)
        self.rec.sync = True
        self.rec.record("流程", "已开始")
        self.sender = sync.Sender(self.path)
        self.enterContext(patch.dict("os.environ", WUWA_AUTH_TOKEN="fixture"))
        self.alert = self.enterContext(patch.object(sync, "publish"))
        self.get = self.enterContext(patch.object(sync.requests, "get"))
        self.put = self.enterContext(patch.object(sync.requests, "put"))
        self.get.return_value = Mock(status_code=200)
        self.get.return_value.json.return_value = [
            dict(account_id=12, abbr="A", id="123456789", phone_number=" 12300Aa ", is_active=True)]
        self.rec.uid = "123456789"
        self.rec.record("身份")

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            raw, pending = db.execute("SELECT body,pending FROM daily_outbox").fetchone()
        return json.loads(raw), pending

    def test_progress_retry_and_recovery(self):
        self.rec.record("计划", '["甲","乙"]')
        self.rec.record("聚落", "甲")
        self.rec.record("无音区", "测试", 60, 0)
        first, _ = self.snapshot()
        self.assertEqual(first["Energy"]["Remaining"], 0)
        self.assertEqual(first["Events"][-2]["Pending"], ["乙"])
        self.put.side_effect = sync.requests.Timeout()
        self.sender.flush()
        self.assertEqual(self.snapshot(), (first, 1))
        sync.recover(self.path, self.rec.run)
        last, _ = self.snapshot()
        self.assertEqual(last["Status"], "process_exit")
        self.assertEqual(last["Revision"], first["Revision"] + 1)
        self.assertEqual(last["Energy"], first["Energy"])
        self.assertEqual(last["Events"], first["Events"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE daily_outbox SET retry=0")
        self.put.side_effect = None
        self.put.return_value = Mock(status_code=200)
        self.put.return_value.json.return_value = dict(account_id=12, abbr="A", run_id=self.rec.run,
                                                        revision=last["Revision"], reason="duplicate")
        self.sender.flush()
        self.assertEqual(json.loads(self.put.call_args.kwargs["data"]), last)
        self.assertEqual(self.snapshot()[1], 0)

    def test_auth_pauses_once(self):
        self.put.return_value.status_code = 401
        self.sender.flush()
        self.sender.flush()
        self.alert.assert_called_once()
        self.assertEqual(self.snapshot()[1], 1)

    def test_conflict_blocks_write(self):
        self.get.return_value.json.return_value[0]["id"] = "999999999"
        self.sender.flush()
        self.put.assert_not_called()
        self.alert.assert_called_once()

    def test_measured_zero_and_terminal_state(self):
        self.rec.record("体力", balance=0)
        self.rec.record("流程", "异地登录")
        sync.recover(self.path, self.rec.run)
        body, _ = self.snapshot()
        self.assertEqual(body["Status"], "kicked")
        self.assertEqual(body["Energy"]["Source"], "measured")
        self.assertNotIn("Crystal", body["Energy"])

    def test_qr_login_matches_unique_uid_only(self):
        self.get.return_value.json.return_value[0]["phone_number"] = "1235611"
        self.sender.flush()
        body = json.loads(self.put.call_args.kwargs["data"])
        self.assertNotIn("Tail", body)
        self.assertEqual(body["UID"], self.rec.uid)

    def test_crystal_and_accumulated_claims(self):
        self.rec.record("体力", balance=240, crystal=0)
        self.rec.record("活跃已满")
        self.rec.record("无音区", "甲", 120, 120)
        first, _ = self.snapshot()
        self.assertEqual(first["Energy"]["Crystal"], 0)
        self.assertNotIn("daily_task", [e["Kind"] for e in first["Events"]])
        other = Recorder("917A", self.path)
        other.sync = True
        other.uid = self.rec.uid
        other.record("流程", "已开始")
        other.record("体力", balance=120, crystal=37)
        other.record("无音区", "乙", 120, 0)
        other.record("流程", "流程结束")
        with closing(sqlite3.connect(self.path)) as db:
            body = json.loads(db.execute("SELECT body FROM daily_outbox WHERE run=?", (other.run,)).fetchone()[0])
        self.assertEqual(body["Energy"]["Crystal"], 37)
        self.assertEqual([e["Kind"] for e in body["Events"]].count("daily_task"), 1)

    def test_settlement_keeps_final_progress_and_claims(self):
        self.rec.record("计划", "[]")
        self.assertFalse(self.snapshot()[0]["Events"])
        self.rec.record("计划", '["甲","乙","丙"]')
        self.rec.record("聚落", "甲")
        self.rec.record("无音区", "测试", 60, 0)
        self.rec.record("未解锁", "乙")
        body, _ = self.snapshot()
        claim, summary = body["Events"]
        self.assertEqual(claim["Cost"], 60)
        self.assertEqual(summary["Cleared"], ["甲"])
        self.assertEqual(summary["Locked"], ["乙"])
        self.assertEqual(summary["Pending"], ["丙"])

    def test_settlement_reset(self):
        events = [dict(Kind="settlement", At="2026-12-27T19:59:59+00:00", Targets=["甲"]),
                  dict(Kind="settlement", At="2026-12-27T20:00:00+00:00", Targets=["乙"])]
        self.assertEqual(sync.compact_settlements(events), events)

    def test_weekly_claims_update_remaining_after_each_reward(self):
        self.rec.record("周本剩余", "2")
        for left in (1, 0):
            self.rec.record("周本", "甲", 60, left * 60)
            body, _ = self.snapshot()
            self.assertEqual(body["Events"][-1]["Left"], left)
        self.assertEqual(sum(e.get("Cost", 0) for e in body["Events"]), 120)

    def test_three_weekly_claims_survive_failure_and_repeated_reads(self):
        for _ in range(2):
            self.rec.record("周本剩余", "3")
        for left in (2, 1, 0):
            self.rec.record("周本", "甲", 60, left * 60)
        self.rec.record("流程", "流程失败")
        body, _ = self.snapshot()
        self.assertEqual(body["Status"], "failed")
        self.assertEqual([e["Left"] for e in body["Events"] if e["Kind"] == "boss_left"], [3, 3, 2, 1, 0])

    def test_weekly_claim_cannot_use_last_weeks_remaining(self):
        events = [dict(Kind="boss_left", Left=1, At="2026-12-27T19:59:59+00:00")]
        sync.append_claim(events, dict(Kind="boss", Cost=60, At="2026-12-27T20:00:00+00:00"))
        self.assertEqual(len(events), 2)
