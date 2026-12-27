"""Shared queue controls for the sender and the statistics page."""
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

from src.service.daily_stats import DB

ISSUES = "CREATE TABLE IF NOT EXISTS sync_issues(run TEXT PRIMARY KEY, reason TEXT)"
GLOBAL = "*"


@dataclass(frozen=True)
class State:
    label: str = "无记录"
    tone: str = "idle"
    reason: str = ""
    action: str = ""
    runs: tuple = ()


def paused(db):
    return db.execute("SELECT reason FROM sync_issues WHERE run=?", (GLOBAL,)).fetchone()


def resume(runs, path=DB):
    with closing(sqlite3.connect(path, timeout=.5)) as db, db:
        if runs == (GLOBAL,):
            db.execute("DELETE FROM sync_issues WHERE run=?", (GLOBAL,))
            return
        db.executemany("""UPDATE daily_outbox SET problem='',retry=0,attempts=0
                          WHERE run=? AND pending=1""", [(run,) for run in runs])
        db.executemany("DELETE FROM sync_issues WHERE run=?", [(run,) for run in runs])


def remove_day(day, runs, path=DB):
    """Delete only the selected day's events. Keep runs still referenced by other days."""
    with closing(sqlite3.connect(path, timeout=.5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for run in runs:
            db.execute("DELETE FROM events WHERE run=? AND day=?", (run, day.isoformat()))
            if db.execute("SELECT 1 FROM events WHERE run=?", (run,)).fetchone():
                continue
            if "daily_outbox" in tables:
                db.execute("DELETE FROM daily_outbox WHERE run=?", (run,))
            if "sync_issues" in tables:
                db.execute("DELETE FROM sync_issues WHERE run=?", (run,))


def states(rows, path=DB):
    if not path.exists():
        return {}, ""
    with closing(sqlite3.connect(path, timeout=.3)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "daily_outbox" not in tables:
            return {}, ""
        errors = dict(db.execute("SELECT run,reason FROM sync_issues")) if "sync_issues" in tables else {}
        pending = {}
        blockers = {}
        for run, problem, retry, attempts, raw in db.execute(
                "SELECT run,problem,retry,attempts,body FROM daily_outbox WHERE pending=1"):
            item = json.loads(raw)
            ids = {(k, item[k]) for k in ("UID", "Tail") if item.get(k)}
            pending[run] = (ids, retry, attempts)
            if problem:
                blockers[run] = (ids, problem)
        synced = {r[0] for r in db.execute("SELECT run FROM daily_outbox WHERE pending=0")}
    result = {}
    for row in rows:
        runs = tuple(sorted(row.runs & pending.keys()))
        if not runs:
            if row.runs & synced:
                result[id(row)] = State("已同步", "done", "网站已确认接收本次记录。")
            continue
        ids = set().union(*(pending[r][0] for r in runs))
        blocked = tuple(k for k, (keys, _) in blockers.items() if k in runs or keys & ids)
        if blocked:
            reason = "、".join(dict.fromkeys(blockers[k][1] for k in blocked))
            result[id(row)] = State("已暂停", "error", reason, "解除暂停并重试", blocked)
        elif GLOBAL in errors:
            result[id(row)] = State("全局暂停", "error", errors[GLOBAL], "恢复全部同步", (GLOBAL,))
        elif any(pending[r][2] for r in runs):
            failed = next(r for r in runs if pending[r][2])
            _, retry, attempts = pending[failed]
            when = datetime.fromtimestamp(retry).strftime("%H:%M:%S")
            reason = errors.get(failed, "请求失败")
            schedule = f"{when} 自动重试" if retry > time.time() else "正在等待重试"
            result[id(row)] = State("重试中", "warning", f"{reason}，连续失败 {attempts} 次，{schedule}",
                                    "立即重试", runs)
        elif not ids:
            result[id(row)] = State("待识别", "warning", "等待识别玩家 ID 或登录尾号。")
        else:
            result[id(row)] = State("待同步", "active", f"有 {len(runs)} 次运行等待网站确认。", "立即重试", runs)
    return result, errors.get(GLOBAL, "")
