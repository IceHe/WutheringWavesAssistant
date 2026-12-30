"""Daily notifications are sent by the GUI process, in task order."""
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import requests
import win32cred

from src.service.daily_stats import DB, Summary
from src.util import hwnd_util

logger = logging.getLogger(__name__)
CREDENTIAL = "WWA/ntfy.icehe.life/wuwa"
URL = "https://ntfy.icehe.life/wuwa"
_sender = ThreadPoolExecutor(max_workers=1, thread_name_prefix="daily-ntfy")


def publish(text, *, urgent=False):
    try:
        secret = win32cred.CredRead(CREDENTIAL, win32cred.CRED_TYPE_GENERIC)["CredentialBlob"]
        headers = {"Authorization": "Bearer " + secret.decode("utf-16le"),
                   "Content-Type": "text/plain; charset=utf-8"}
        if urgent:
            headers.update({"Priority": "5", "Tags": "rotating_light"})
        with requests.post(URL, headers=headers, data=text.encode("utf-8"), timeout=(3, 4) if urgent else (4, 6),
                           allow_redirects=False) as response:
            if 200 <= response.status_code < 300:
                return True
            logger.warning("Daily notification returned HTTP %s", response.status_code)
    except Exception as error:
        logger.warning("Daily notification unavailable (%s)", type(error).__name__)
    return False


def notify(ipc, action, value=""):
    try:
        ipc.event_queue.put_nowait({"daily_notice": (action, value)})
    except Exception:
        logger.warning("Could not queue daily notification")


def run_summary(run, path=DB):
    if not run or not path.exists():
        return None
    with closing(sqlite3.connect(path, timeout=.5)) as db:
        db.row_factory = sqlite3.Row
        result = None
        for event in db.execute("SELECT * FROM events WHERE run=? ORDER BY rowid", (run,)):
            if result is None:
                result = Summary(event["suffix"], event["uid"])
            result.add(event, today=True)
        return result


def result_text(account, status, row):
    if row is None:
        return f"鸣潮 · {account} · {status}\n暂无体力记录"
    if row.uid:
        account = f"{account} / {row.uid}"
    pending = set(row.plan) - row.cleared
    if status == "日常完成" and pending:
        status = "日常结束，聚落待确认"
    balance = row.balance if row.balance is not None else "未知"
    lines = [f"鸣潮 · {account} · {status}", f"本次消耗 {row.spent} 体力，剩余 {balance}"]
    if row.crystal is not None:
        lines.append(f"结晶波片 {row.crystal}")
    for (kind, name), cost in row.costs.items():
        lines.append(f"{kind} · {name} {cost} 体力")
    if row.remaining == 0:
        lines.append("周本次数已用完")
    if row.games:
        lines.append(f"幻梦游园通关 {row.games} 次" + ("，游历值已满" if row.game_limit else ""))
    elif row.game_limit:
        lines.append("幻梦游园游历值已满")
    if row.plan:
        done = [name.removesuffix("残象聚落") for name in row.plan if name in row.cleared]
        lines.append(f"聚落 {len(done)}/{len(row.plan)} " + "、".join(done))
        if pending:
            lines.append("待确认或未解锁：" + "、".join(sorted(pending)))
    if row.extras:
        lines.append("、".join(sorted(s.removeprefix("日常 · ") for s in row.extras)))
    return "\n".join(lines)


def send_result(account, status, run):
    try:
        row = run_summary(run)
    except Exception:
        logger.warning("Daily summary unavailable", exc_info=True)
        row = None
    publish(result_text(account, status, row))


class DailyReporter:
    def __init__(self, game_path):
        self.game_path = game_path
        self.account = "日常任务"
        self.overseas = False
        self.started = False
        self.run = None
        self.active = True
        self.missing = 0

    def handle(self, action, value):
        if action == "overseas":
            self.overseas = True
            self.game_path = value
            self.started = False
            self.active = True
            self.missing = 0
            self.run = None
            self.account = "国际服当前账号"
        elif action == "start":
            self.started = True
            self.account = f"尾号 {value}" if value else "当前账号"
            if self.overseas:
                self.account = "国际服当前账号"
            self.active = True
            self.run = None
            self.missing = 0
            _sender.submit(publish, f"鸣潮 · {self.account} · 准备开始清体力")
        elif action == "run":
            self.run = value
        elif action == "finish":
            self.finish(value)

    def game_error(self):
        try:
            if hwnd_util.get_ue4_client_crash_hwnd():
                return "游戏崩溃"
            if self.started and not hwnd_util.get_hwnd(self.game_path, force=bool(self.game_path)):
                return "游戏窗口丢失，可能已退出"
        except Exception:
            logger.debug("Game status unavailable", exc_info=True)
        return None

    def check_game(self):
        if not self.active:
            return
        error = self.game_error()
        self.missing = self.missing + 1 if error else 0
        if error == "游戏崩溃" or self.missing >= 5:
            self.finish(error)

    def finish(self, status):
        if not self.active:
            return
        self.active = False
        if status in ("日常失败", "日常进程意外退出", "日常异常", "游戏启动失败"):
            status = self.game_error() or status
        if self.run:
            from src.service.daily_sync import recover
            result = {"游戏崩溃": "crashed", "日常进程意外退出": "process_exit", "日常已停止": "stopped",
                      "登录超时": "login_timeout", "被顶号，日常中断": "kicked"}
            try:
                recover(run=self.run, status=result.get(status, "window_lost" if "窗口丢失" in status else "failed"))
            except Exception:
                logger.warning("Could not finalize daily snapshot", exc_info=True)
        _sender.submit(send_result, self.account, status, self.run)
