"""Local event history shared by the task process and the statistics view."""
import json
import logging
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

DB = Path(__file__).resolve().parents[2] / "temp" / "statistics.sqlite3"
logger = logging.getLogger(__name__)


def game_day(now=None):
    return ((now or datetime.now(timezone(timedelta(hours=8)))) - timedelta(hours=4)).date()


def parse_uid(text):
    match = re.search(r"(?:UID|特征码|特徵碼|玩家ID|用户ID|用戶ID|ID)[:：]?([0-9]{9,10})(?!\d)",
                      re.sub(r"\s+", "", text), re.I)
    return match[1] if match else ""


class Recorder:
    def __init__(self, suffix=None, path=DB):
        self.path = path
        self.run = uuid4().hex
        self.suffix = suffix or ""
        self.uid = ""
        self.scans = 0
        self.sync = False

    def identify(self, ui):
        if self.uid or self.scans >= 4:
            return
        self.scans += 1
        try:
            self.uid = next((uid for box in ui.bbox_result if (uid := parse_uid(box.text))), "")
            if not self.uid:
                import cv2
                frame = ui.img
                h, w = frame.shape[:2]
                crop = frame[int(h * .95):, int(w * .78):]
                enlarged = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                boxes = ui.ctx.ocr_service.query(enlarged, resize=False).results
                text = "".join(b.text for b in sorted(boxes, key=lambda b: b.x1)).strip()
                # On some resolutions only the digits survive OCR in the UID corner.
                self.uid = text if re.fullmatch(r"[0-9]{9,10}", text) else parse_uid(text)
            if self.uid:
                self.record("身份")
        except Exception:
            logger.warning("Could not read player ID for statistics", exc_info=True)

    def record(self, kind, target="", cost=0, balance=None, crystal=None):
        now = datetime.now(timezone(timedelta(hours=8)))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=.3)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS events(
                    day TEXT, stamp TEXT, run TEXT, suffix TEXT, uid TEXT,
                    kind TEXT, target TEXT, cost INTEGER, balance INTEGER)""")
                db.execute("CREATE INDEX IF NOT EXISTS by_day ON events(day)")
                if crystal is not None and not 0 <= crystal <= 480:
                    crystal = None
                if crystal is not None and "crystal" not in {c[1] for c in db.execute("PRAGMA table_info(events)")}:
                    db.execute("ALTER TABLE events ADD COLUMN crystal INTEGER")
                if self.sync:
                    from src.service.daily_sync import enqueue
                    db.execute("BEGIN IMMEDIATE")
                    enqueue(db, self, kind, target, cost, balance, crystal, now)
                if kind == "身份":
                    db.execute("UPDATE events SET uid=? WHERE run=?", (self.uid, self.run))
                    return
                db.execute("INSERT INTO events(day,stamp,run,suffix,uid,kind,target,cost,balance) VALUES(?,?,?,?,?,?,?,?,?)",
                           (game_day(now).isoformat(), now.strftime("%H:%M"), self.run, self.suffix,
                            self.uid, kind, target, cost, balance))
                if crystal is not None:
                    db.execute("UPDATE events SET crystal=? WHERE rowid=last_insert_rowid()", (crystal,))
        except (OSError, sqlite3.Error):
            logger.warning("Cannot save task statistics", exc_info=True)


def record(local, *args, **kwargs):
    if stats := getattr(local, "stats", None):
        stats.record(*args, **kwargs)


@dataclass
class Summary:
    runs: set = field(default_factory=set, init=False)
    suffix: str
    uid: str
    time: str = ""
    status: str = ""
    balance: int | None = None
    crystal: int | None = None
    costs: Counter = field(default_factory=Counter)
    claims: Counter = field(default_factory=Counter)
    plan: list = field(default_factory=list)
    cleared: set = field(default_factory=set)
    locked: set = field(default_factory=set)
    weekly: int = 0
    remaining: int | None = None
    games: int = 0
    week_games: int = 0
    game_limit: bool = False
    extras: set = field(default_factory=set)

    @property
    def spent(self):
        return sum(self.costs.values())

    def add(self, event, today):
        kind, target = event["kind"], event["target"]
        if kind == "周本":
            self.weekly += 1
            if self.remaining is not None:
                self.remaining = max(0, self.remaining - 1)
        elif kind == "周本剩余":
            self.remaining = int(target)
        elif kind == "周本上限":
            self.remaining = 0
        elif kind == "游园通关":
            self.week_games += 1
        elif kind == "游园上限":
            self.game_limit = True
        if not today:
            return
        self.time = event["stamp"]
        if event["balance"] is not None:
            self.balance = event["balance"]
        if "crystal" in event.keys() and event["crystal"] is not None:
            self.crystal = event["crystal"]
        if event["cost"]:
            self.costs[kind, target] += event["cost"]
            self.claims[kind, target] += 1
        elif kind == "计划":
            self.plan = json.loads(target)
        elif kind == "流程":
            self.status = target
        elif kind == "聚落":
            self.cleared.add(target)
        elif kind == "未解锁":
            self.locked.add(target)
        elif kind == "游园通关":
            self.games += 1
        elif kind in ("梦魇祓除", "日常", "游园失败"):
            self.extras.add(f"{kind} · {target}" if target else kind)


def summaries(day: date, path=DB, accounts=()):
    result = {}
    if path.exists():
        with closing(sqlite3.connect(path, timeout=.3)) as db:
            db.row_factory = sqlite3.Row
            start = day - timedelta(days=day.weekday())
            events = db.execute("SELECT * FROM events WHERE day BETWEEN ? AND ? ORDER BY rowid",
                                (start.isoformat(), day.isoformat())).fetchall()
            # Standalone runs have no phone suffix. Only link by an unambiguous UID.
            by_uid = defaultdict(set)
            for row in events:
                if row["uid"] and row["suffix"]:
                    by_uid[row["uid"]].add(row["suffix"])
            for row in events:
                suffix, uid = row["suffix"], row["uid"]
                if not suffix and len(by_uid[uid]) == 1:
                    suffix = next(iter(by_uid[uid]))
                key = (suffix, uid, "" if suffix or uid else row["run"])
                if key not in result:
                    result[key] = Summary(suffix, uid)
                if row["day"] == day.isoformat():
                    result[key].runs.add(row["run"])
                result[key].add(row, row["day"] == day.isoformat())
    rows = [r for r in result.values() if r.time or r.suffix in accounts
            or (not r.suffix and r.uid and (r.weekly or r.week_games or r.game_limit or r.remaining == 0))]
    for suffix in accounts:
        if not any(r.suffix == suffix for r in rows):
            rows.append(Summary(suffix, ""))
    return rows
