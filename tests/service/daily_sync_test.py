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
