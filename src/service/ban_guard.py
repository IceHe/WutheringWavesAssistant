"""Stop WWA on a confirmed in-game ban dialog. Never dismiss the dialog."""
import logging
import re
import threading
import time
import unicodedata

from src.core.exceptions import StopError

logger = logging.getLogger(__name__)


def is_ban_dialog(lines):
    text = re.sub(r"[\s，。,:：]+", "", unicodedata.normalize("NFKC", "".join(lines)))
    text = text.replace("帳", "账").replace("號", "号").replace("軟體", "软件").replace("遊戲", "游戏")
    return (("已被封禁" in text or "已经被封禁" in text or "已經被封禁" in text)
            and ("账号" in text or "第三方软件" in text)
            and ("退出游戏" in text or "剩余时间" in text or "剩餘時間" in text))


def check_result(ctx, result):
    alarm = getattr(getattr(ctx, "ipc", None), "ban_alarm", None)
    if alarm is None:
        return
    if alarm.is_set() is True:
        raise StopError()
    lines = [box.text for box in (getattr(result, "results", None) or [])]
    if not is_ban_dialog(lines):
        return
    # Signal the controller before this worker unwinds or gets terminated.
    try:
        from src.service.daily_stats import DB, game_day
        import sqlite3
        from datetime import datetime
        from contextlib import closing

        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", "".join(lines)))
        match = re.search(r"剩[余餘][时時][间間][:：]?((?:\d+天)?(?:\d+小[时時])?\d+分[钟鐘])", text)
        detail = "剩余" + match.group(1) if match else ""
        logger.critical("已封禁 %s", detail)
        run = getattr(ctx.ipc, "daily_run", None)
        if not run or not run.value:
            raise StopError()
        with closing(sqlite3.connect(DB, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT run,suffix,uid FROM events WHERE run=? LIMIT 1",
                             (run.value,)).fetchone()
            if row:
                import json
                from src.service.daily_sync import advance
                snapshot = db.execute("SELECT body FROM daily_outbox WHERE run=?", (run.value,)).fetchone()
                if snapshot:
                    body = json.loads(snapshot[0])
                    body["BanRemaining"] = detail.removeprefix("剩余")
                    db.execute("UPDATE daily_outbox SET body=?,pending=1,retry=0 WHERE run=?",
                               (advance(body, "banned"), run.value))
                db.execute("INSERT INTO events(day,stamp,run,suffix,uid,kind,target,cost) VALUES(?,?,?,?,?,?,?,0)",
                           (game_day().isoformat(), datetime.now().strftime("%H:%M"), *row, "已封禁", detail))
    except StopError:
        raise
    except Exception:
        logger.exception("封禁记录保存失败")
    finally:
        alarm.set()
        ctx.runtime.stop_event.clear()
    raise StopError("检测到游戏账号封禁，停止全部任务")


def inspect_frame(ctx, frame):
    """Only OCR light-colored dialog candidates during combat."""
    if frame is None or frame.ndim != 3:
        return
    h, w = frame.shape[:2]
    if w < 320 or h < 180:
        return
    roi = frame[int(h * .26):int(h * .73), int(w * .19):int(w * .81)]
    samples = roi[::8, ::8, :3]
    if (samples.min(axis=2) > 190).mean() < .45:
        return
    result = ctx.ocr_service.query(roi)
    check_result(ctx, result)


def watch(ctx):
    """Poll the bound game window even when the current action does not use OCR."""
    from src.util import screenshot_util

    window = ctx.window_service

    def poll():
        last_warning = 0
        while ctx.runtime.stop_event.is_set():
            try:
                hwnd = window.window
                if not hwnd:
                    time.sleep(.75)
                    continue
                frame = screenshot_util.screenshot(hwnd)
                if ctx.runtime.stop_event.is_set() and hwnd == window.window:
                    inspect_frame(ctx, frame)
            except StopError:
                return
            except Exception as error:
                if time.monotonic() - last_warning > 60:
                    logger.warning("Ban guard could not inspect game window (%s)", type(error).__name__)
                    last_warning = time.monotonic()
            time.sleep(.75)

    threading.Thread(target=poll, daemon=True, name="ban-guard").start()
