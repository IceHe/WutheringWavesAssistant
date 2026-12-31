"""Durable cumulative WWA snapshots. Only the controller performs network I/O."""
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import requests
import win32cred

from src.service.daily_notifications import publish
from src.service.daily_stats import DB, game_day
from src.service.sync_status import GLOBAL, ISSUES, paused

BASE = "https://mgt.icehe.life/api"
logger = logging.getLogger(__name__)
CLAIMS = {"周本": "boss", "无音区": "tacet", "凝素领域": "forgery", "模拟训练": "training", "强敌讨伐": "enemy"}
STATES = {"登录超时": "login_timeout", "流程结束": "completed", "流程失败": "failed", "流程异常": "failed", "已停止": "stopped",
          "异地登录": "kicked", "已开始": "started"}
KINDS = {"游园通关": "tour_win", "游园失败": "tour_fail", "游园上限": "tour",
         "周本上限": "boss_left", "周本剩余": "boss_left",
         "定向合成完成": "weekly_synthesis", "小团快跑完成": "daily_small_run"}
TERMINAL = {"banned", "completed", "failed", "stopped", "kicked", "login_timeout", "crashed", "window_lost", "process_exit"}
SCHEMA = """CREATE TABLE IF NOT EXISTS daily_outbox(
 run TEXT PRIMARY KEY, owner INTEGER, body TEXT, pending INTEGER DEFAULT 1,
 problem TEXT DEFAULT '', binding TEXT, retry REAL DEFAULT 0, attempts INTEGER DEFAULT 0)"""


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def advance(body, status):
    body["Revision"] += 1
    body["At"] = max(body["At"], stamp())
    body["Status"] = status
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def event_day(event):
    at = datetime.fromisoformat(event["At"])
    return game_day(at.astimezone(timezone(timedelta(hours=8))))


def compact_settlements(events):
    """Keep the final cumulative settlement snapshot of each Shanghai game day."""
    seen = set()
    kept = []
    for event in reversed(events):
        if event["Kind"] == "settlement":
            day = event_day(event)
            if day in seen:
                continue
            seen.add(day)
            if not any(event.get(field) for field in ("Targets", "Cleared", "Pending", "Locked")):
                continue
        kept.append(event)
    return kept[::-1]


def append_claim(events, claim):
    events.append(claim)
    if claim["Kind"] == "boss":
        previous = next((e for e in reversed(events) if e["Kind"] == "boss_left"), None)
        if (previous and previous["Left"] > 0
                and event_day(previous).isocalendar()[:2] == event_day(claim).isocalendar()[:2]):
            events.append(dict(At=claim["At"], Kind="boss_left", Left=previous["Left"] - 1))


def enqueue(db, recorder, kind, target, cost, balance, crystal=None, now=None):
    db.execute(SCHEMA)
    existing = db.execute("SELECT body FROM daily_outbox WHERE run=?", (recorder.run,)).fetchone()
    body = json.loads(existing[0]) if existing else {"Events": [], "Revision": 0, "At": stamp()}
    if body.get("Status") in TERMINAL:
        return
    if recorder.suffix:
        body["Tail"] = recorder.suffix
    if recorder.uid:
        body["UID"] = recorder.uid
    at = max(now.astimezone(timezone.utc).isoformat() if now else stamp(), body["At"])
    body["At"] = at
    events = body["Events"]
    if balance is not None and 0 <= balance <= 240:
        if cost:
            crystal = body.get("Energy", {}).get("Crystal")
        body["Energy"] = dict(At=at, Remaining=balance, Source="estimated" if cost else "measured")
        if crystal is not None:
            body["Energy"]["Crystal"] = crystal
    if kind in CLAIMS:
        append_claim(events, dict(At=at, Kind=CLAIMS[kind], Name=target, Cost=cost))
    elif kind in ("计划", "聚落", "未解锁"):
        previous = next((e for e in reversed(events) if e["Kind"] == "settlement"), {})
        targets = json.loads(target) if kind == "计划" else previous.get("Targets", [target])
        cleared = set(previous.get("Cleared", []))
        locked = set(previous.get("Locked", []))
        if kind == "聚落":
            cleared.add(target)
        elif kind == "未解锁":
            locked.add(target)
        locked -= cleared
        events.append(dict(At=at, Kind="settlement", Targets=targets, Cleared=sorted(cleared),
                           Pending=sorted(set(targets) - cleared - locked), Locked=sorted(locked)))
        body["Events"] = compact_settlements(events)
    elif kind in KINDS:
        event = dict(At=at, Kind=KINDS[kind])
        if event["Kind"] == "boss_left":
            event["Left"] = int(target or 0)
        if kind == "游园上限":
            event["Full"] = True
        events.append(event)
    if kind in CLAIMS and cost > 0:
        # The caller inserts this claim into events immediately after enqueue, in the same transaction.
        day = game_day(now).isoformat()
        if recorder.uid:
            prior = db.execute("SELECT SUM(cost) FROM events WHERE day=? AND (uid=? OR run=?)",
                               (day, recorder.uid, recorder.run)).fetchone()[0]
        else:
            prior = db.execute("SELECT SUM(cost) FROM events WHERE day=? AND run=?",
                               (day, recorder.run)).fetchone()[0]
        if (prior or 0) < 240 <= (prior or 0) + cost:
            events.append(dict(At=at, Kind="daily_task"))
    status = STATES.get(target, "running") if kind == "流程" else "running"
    if not existing and status not in TERMINAL:
        status = "started"
    db.execute("""INSERT INTO daily_outbox(run,owner,body) VALUES(?,?,?)
                  ON CONFLICT(run) DO UPDATE SET body=excluded.body,pending=1""",
               (recorder.run, os.getpid(), advance(body, status)))


def recover(path=DB, run=None, status="process_exit"):
    import psutil
    if not path.exists():
        return
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(SCHEMA)
        for key, owner, raw in db.execute("SELECT run,owner,body FROM daily_outbox").fetchall():
            if (run and key != run) or (not run and psutil.pid_exists(owner)):
                continue
            body = json.loads(raw)
            if body["Status"] not in TERMINAL or (status in ("crashed", "window_lost") and body["Status"] == "failed"):
                db.execute("UPDATE daily_outbox SET body=?,pending=1 WHERE run=? AND body=?",
                           (advance(body, status), key, raw))


def match(body, accounts):
    uid, tail = body.get("UID"), body.get("Tail")
    found = []
    for account in accounts:
        login = str(account.get("phone_number") or "").strip()
        if uid and str(account["id"]) != uid:
            continue
        if not uid and tail and login[-4:] != tail:
            continue
        found.append(account)
    if len(found) != 1 or not found[0]["is_active"]:
        return None
    account = found[0]
    login = str(account.get("phone_number") or "").strip()
    if "@" in login or (tail and login[-4:] != tail):
        if not uid:
            return None
        body.pop("Tail", None)
    return [account["account_id"], account["abbr"]]


class Sender:
    def __init__(self, path=DB):
        self.path = path
        self.wake = threading.Event()
        self.paused = False

    def send(self, db, run, raw, binding, headers):
        body = json.loads(raw)
        if not body.get("Tail") and not body.get("UID"):
            if body["Status"] in TERMINAL:
                self.block(db, run, "缺少账号标识")
            return
        if body.get("Tail") and not body.get("UID") and body["Status"] == "started":
            return
        options = dict(headers=headers, timeout=(4, 8), allow_redirects=False)
        response = requests.get(BASE + "/accounts", **options)
        if response.status_code == 200:
            expected = match(body, response.json())
            if not expected and not body.get("UID") and body["Status"] not in TERMINAL:
                return
            if not expected or (binding and json.loads(binding) != expected):
                self.block(db, run, "账号匹配冲突、停用或绑定变更")
                return
            with db:
                db.execute("UPDATE daily_outbox SET binding=? WHERE run=?", (json.dumps(expected), run))
            data = json.dumps(body, ensure_ascii=False).encode("utf8")
            if len(data) > 1048576:
                self.block(db, run, "快照过大")
                return
            if db.execute("SELECT body FROM daily_outbox WHERE run=?", (run,)).fetchone() != (raw,):
                return
            response = requests.put(BASE + "/v1/wwa/daily-runs/" + run, data=data, **options)
            if response.status_code == 200:
                reply = response.json()
                if ([reply["account_id"], reply["abbr"]] != expected or reply["run_id"] != run
                        or reply["revision"] < body["Revision"]):
                    self.block(db, run, "服务器回执不匹配")
                    return
                with db:
                    db.execute("DELETE FROM sync_issues WHERE run=?", (run,))
                    db.execute("UPDATE daily_outbox SET pending=0,attempts=0,retry=0 WHERE run=? AND body=?",
                               (run, raw))
                return
        code = response.status_code
        if code in (401, 403):
            self.pause(db, "HTTP 401 登录凭据无效或已过期" if code == 401 else "HTTP 403 当前凭据缺少写入权限")
        elif code in (400, 404, 405, 409, 413, 422):
            try:
                detail = str(response.json().get("detail", ""))
            except (ValueError, AttributeError):
                detail = ""
            reasons = {"account_not_found": "网站找不到该账号", "identity_conflict": "玩家 ID 和尾号不匹配",
                       "ambiguous_tail": "尾号重复，请核对玩家 ID", "inactive": "网站账号已停用",
                       "run_conflict": "运行记录已绑定其他账号", "invalid_snapshot": "快照字段或时间无效"}
            self.block(db, run, f"HTTP {code} " + reasons.get(detail, "请检查账号和请求字段"))
        else:
            raise requests.HTTPError(response=response)

    def pause(self, db, reason):
        with db:
            db.execute("INSERT OR REPLACE INTO sync_issues VALUES(?,?)", (GLOBAL, reason))
        self.paused = True
        publish(f"鸣潮 · 网站同步暂停，{reason}。待发数据已保留。")

    def block(self, db, run, reason):
        with db:
            db.execute("UPDATE daily_outbox SET problem=? WHERE run=?", (reason, run))
        logger.warning("WWA sync paused for run %s: %s", run, reason)
        publish(f"鸣潮 · 网站同步暂停，{reason}，请核对账号。")

    def flush(self):
        if not self.path.exists():
            return
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(SCHEMA)
            db.execute(ISSUES)
            self.paused = bool(paused(db))
            if self.paused:
                return
            rows = db.execute("""SELECT run,body,binding,attempts FROM daily_outbox
                                 WHERE pending=1 AND problem='' AND retry<=? ORDER BY CASE WHEN json_extract(body,'$.Status')='banned' THEN 0 ELSE 1 END, rowid""",
                              (time.time(),)).fetchall()
            if not rows:
                return
            blocked = set()
            for raw, in db.execute("SELECT body FROM daily_outbox WHERE problem!=''"):
                item = json.loads(raw)
                blocked.update((k, item[k]) for k in ("UID", "Tail") if k in item)
            token = os.getenv("WUWA_AUTH_TOKEN")
            if not token:
                try:
                    token = win32cred.CredRead("WWA/mgt.icehe.life", 1)["CredentialBlob"].decode("utf-16le")
                except Exception:
                    self.pause(db, "无法读取 Windows 网站凭据，请检查当前用户")
                    return
            headers = {"X-Token": token, "Content-Type": "application/json; charset=utf-8"}
            for run, raw, binding, attempts in rows:
                item = json.loads(raw)
                if any((key, item.get(key)) in blocked for key in ("UID", "Tail")):
                    continue
                try:
                    self.send(db, run, raw, binding, headers)
                except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                    if isinstance(exc, requests.Timeout):
                        reason = "连接网站超时"
                    elif isinstance(exc, requests.ConnectionError):
                        reason = "无法连接网站"
                    elif isinstance(exc, requests.HTTPError):
                        reason = f"网站返回 HTTP {exc.response.status_code}"
                    else:
                        reason = "网站回执格式异常"
                    with db:
                        db.execute("INSERT OR REPLACE INTO sync_issues VALUES(?,?)", (run, reason))
                        db.execute("UPDATE daily_outbox SET retry=?,attempts=attempts+1 WHERE run=?",
                                   (time.time() + min(300, 2 ** min(9, attempts + 1)), run))
                    logger.warning("WWA sync will retry run %s", run)
                if self.paused or db.execute("SELECT problem FROM daily_outbox WHERE run=?", (run,)).fetchone() != ("",):
                    return

    def work(self):
        while True:
            try:
                recover(self.path)
                self.flush()
            except Exception as exc:
                logger.warning("WWA queue unavailable (%s)", type(exc).__name__)
            self.wake.wait(2)
            self.wake.clear()

    def wait_for_sync(self, run, deadline):
        if not self.path.exists():
            return
        self.wake.set()
        with closing(sqlite3.connect(self.path, timeout=.2)) as db:
            while time.monotonic() < deadline:
                row = db.execute("SELECT pending,problem,attempts FROM daily_outbox WHERE run=?", (run,)).fetchone()
                if not row or not row[0]:
                    return
                if row[1] or self.paused:
                    logger.warning("网站同步暂停，保留待发送记录")
                    return
                time.sleep(min(.1, max(0, deadline - time.monotonic())))
            logger.warning("退出前网站同步超时，保留待发送记录")


def start():
    sender = Sender()
    threading.Thread(target=sender.work, daemon=True, name="wwa-sync").start()
    return sender
