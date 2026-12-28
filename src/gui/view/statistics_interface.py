import sqlite3
from datetime import timedelta

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, CaptionLabel, LineEdit, MessageBox, PushButton, isDarkTheme, qconfig,
                            StrongBodyLabel)

from src.config.config import DailyConfig, parse_daily_account_suffixes
from src.core.i18n import I18nTr, Language
from src.core.runtime import DailyRuntimeConfig
from src.gui.common.config import paramConfig
from src.gui.view.gallery_interface import GalleryInterface
from src.service.daily_stats import game_day, summaries
from src.service.sync_status import GLOBAL, State, remove_day, resume, states


def enabled_accounts():
    if not paramConfig.dailyMultiAccount.value:
        return ()
    try:
        suffixes = parse_daily_account_suffixes(paramConfig.dailyAccountSuffixes.value)
    except ValueError:
        return ()
    return tuple(s for s in suffixes if s not in paramConfig.dailyAccountDisabledSuffixes.value)


# Colors are paired with explicit labels for both themes.
COLORS = {
    "error": ("#b32036", "#ff929b"),
    "warning": ("#985400", "#ffc36a"),
    "idle": ("#5b6070", "#afb6c4"),
    "active": ("#075ca8", "#81c5ff"),
    "done": ("#087451", "#66deb0"),
}


def daily_state(row):
    """Daily status covers waveplates and preset nests. Weekly goals are independent."""
    if row.status in ("异地登录", "流程失败", "流程异常", "已停止"):
        return 0, row.status, "error"
    if not row.time:
        return 1, "未开始", "idle"
    if row.status == "已开始":
        return 3, "进行中", "active"
    if row.balance is not None and row.balance >= 40:
        return 2, "体力未清", "warning"
    if row.cleared.intersection(row.plan) != set(row.plan):
        return 2, "聚落未清", "warning"
    if row.balance is None or row.status != "流程结束":
        return 2, "待确认", "warning"
    return 4, "已清完", "done"


def columns(parent, texts, tones=()):
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(6, 0, 8, 0)
    layout.setSpacing(0)
    labels = []
    for i, (text, width) in enumerate(zip(texts, (16, 38, 80, 68, 36, 36, 38, 38, 38, 68))):
        label = QLabel(text, parent)
        label.setAlignment(Qt.AlignCenter)
        label.setAttribute(Qt.WA_TransparentForMouseEvents)
        label.setMinimumWidth(width)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        if not tones:
            label.setStyleSheet("font-size: 12px; font-weight: 600;")
        elif tones[i]:
            color = COLORS[tones[i]][isDarkTheme()]
            if i in (3, 9):
                rgb = QColor(color)
                label.setFixedHeight(26)
                label.setStyleSheet(f"color: {color}; font-weight: 600; border-radius: 6px;"
                                    f"background: rgba({rgb.red()}, {rgb.green()}, {rgb.blue()}, 32);")
            else:
                label.setStyleSheet(f"color: {color}; font-weight: 600;")
        elif i == 1:
            label.setStyleSheet("font-weight: 600;")
        layout.addWidget(label, width)
        labels.append(label)
    return labels


class AccountRow(QPushButton):
    def __init__(self, row, sync, parent):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(49)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        _, status, tone = daily_state(row)
        done = len(row.cleared.intersection(row.plan))
        nests = f"{done}/{len(row.plan)}" if row.plan else "—"
        weekly = "已满" if row.remaining == 0 else f"{row.weekly} 次" if row.weekly else "—"
        games = "已满" if row.game_limit else f"{row.week_games} 次" if row.week_games else "—"
        if "游园失败" in row.extras and not row.week_games and not row.game_limit:
            games = "失败"
        balance = str(row.balance) if row.balance is not None else "—"
        texts = ("›", row.suffix or "当前", row.uid or "未识别", status,
                 str(row.spent) if row.time else "—", balance, nests, weekly, games, sync.label)
        tones = ("idle", None, None if row.uid else "idle", tone, None,
                 "idle" if row.balance is None else "done" if row.balance < 40 else "warning",
                 "idle" if not row.plan else "done" if done == len(row.plan) else "warning",
                 "done" if row.remaining == 0 else "active" if row.weekly else "idle",
                 "error" if games == "失败" else "done" if row.game_limit else "active" if row.week_games else "idle",
                 sync.tone)
        self.arrow = columns(self, texts, tones)[0]
        self.arrow.setStyleSheet("font-size: 20px;")
        self.setAccessibleName(" ".join(texts[1:]) + "，展开或收起详情")
        self.toggled.connect(self.update_arrow)

    def update_arrow(self, checked):
        self.arrow.setText("⌄" if checked else "›")


class AccountDetails(QWidget):
    retryRequested = Signal()
    removeRequested = Signal()

    def __init__(self, row, sync, parent):
        super().__init__(parent)
        self.setObjectName("accountDetails")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 12, 16, 14)
        layout.setSpacing(5)

        def line(text, label=BodyLabel):
            widget = label(text, self)
            widget.setWordWrap(True)
            widget.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(widget)

        if sync.reason:
            actions = QHBoxLayout()
            message = BodyLabel("网站同步  ·  " + sync.reason, self)
            message.setTextFormat(Qt.PlainText)
            message.setWordWrap(True)
            actions.addWidget(message, 1)
            if sync.action and sync.runs != (GLOBAL,):
                retry = PushButton(sync.action, self)
                retry.clicked.connect(lambda: self.retryRequested.emit())
                actions.addWidget(retry)
            layout.addLayout(actions)

        suffix = f"尾号 {row.suffix}" if row.suffix else "当前账号"
        identity = QHBoxLayout()
        identity.addWidget(StrongBodyLabel(f"{suffix}    ·    玩家 ID  {row.uid or '未识别'}", self), 1)
        if row.runs:
            remove = PushButton("移除当天记录", self)
            remove.clicked.connect(self.removeRequested.emit)
            identity.addWidget(remove)
        layout.addLayout(identity)
        if row.time:
            balance = row.balance if row.balance is not None else "未知"
            crystal = row.crystal if row.crystal is not None else "未知"
            low = "（不足 40）" if row.balance is not None and row.balance < 40 else ""
            line(f"消耗 {row.spent} 体力    ·    最近余量 {balance}{low}    ·    结晶波片 {crystal}    ·    {row.time}  {row.status}")
        else:
            line("当天暂无记录", CaptionLabel)

        weekly = f"领奖 {row.weekly} 次" if row.weekly else "暂无领奖记录"
        games = f"通关 {row.week_games} 次" if row.week_games else "暂无通关记录"
        if row.remaining is not None:
            weekly += f"（剩余 {row.remaining} 次）" if row.remaining else "（次数已用完）"
        if row.game_limit:
            games += "（游历值已满）"
        line(f"周本  ·  本周{weekly}      幻梦游园  ·  本周{games}")
        if row.games:
            line(f"当天幻梦游园通关 {row.games} 次")
        for key, spent in row.costs.items():
            category, name = key
            line(f"{category}  ·  {name}     {spent} 体力  /  领奖 {row.claims[key]} 次")

        if row.plan:
            done = row.cleared.intersection(row.plan)
            line(f"预设聚落    {len(done)} / {len(row.plan)}", StrongBodyLabel)
            pending = [n for n in row.plan if n not in done and n not in row.locked]
            if pending:
                line("待确认    " + "、".join(pending))
            locked = row.locked.intersection(row.plan) - done
            if locked:
                line("未解锁    " + "、".join(sorted(locked)))
        if row.cleared:
            line("已清理    " + "、".join(sorted(row.cleared)))
        if row.extras:
            line("    ".join(sorted(row.extras)), CaptionLabel)


class StatisticsInterface(GalleryInterface):
    def __init__(self, parent=None):
        super().__init__("统计", "本机时间 04:00 换日，周一换周。仅统计本机助手确认的记录。", parent,
                         needButtonLayout=False)
        self.setObjectName("statisticsInterface")
        self.day = None
        self.last = None
        self.vBoxLayout.setSpacing(14)
        controls = QHBoxLayout()
        prev = PushButton("前一天", self.view)
        self.dateLabel = StrongBodyLabel(self.view)
        self.next = PushButton("后一天", self.view)
        today = PushButton("今天", self.view)
        self.search = LineEdit(self.view)
        self.search.setPlaceholderText("尾号或玩家 ID")
        self.search.setClearButtonEnabled(True)
        for widget in (prev, self.dateLabel, self.next, today, self.search):
            controls.addWidget(widget)
        self.vBoxLayout.addLayout(controls)
        self.total = StrongBodyLabel(self.view)
        self.total.setWordWrap(True)
        self.vBoxLayout.addWidget(self.total)
        self.reactivate = PushButton("恢复全部同步", self.view)
        self.reactivate.clicked.connect(lambda: self.retry((GLOBAL,)))
        self.pauseText = BodyLabel(self.view)
        self.pauseText.setWordWrap(True)
        banner = QHBoxLayout()
        banner.addWidget(self.pauseText, 1)
        banner.addWidget(self.reactivate)
        self.vBoxLayout.addLayout(banner)
        self.expanded = set()
        self.table = QWidget(self.view)
        self.table.setObjectName("statsTable")
        self.table.setAttribute(Qt.WA_StyledBackground)
        self.lines = QVBoxLayout(self.table)
        self.lines.setSpacing(0)
        self.lines.setContentsMargins(1, 1, 1, 1)
        self.header = QWidget(self.table)
        self.header.setObjectName("statsHeader")
        self.header.setFixedHeight(38)
        columns(self.header, ("", "尾号", "玩家 ID", "日常状态", "消耗", "剩余", "聚落", "周本", "游园", "网站同步"))
        self.lines.addWidget(self.header)
        self.vBoxLayout.addWidget(self.table)
        self.note = CaptionLabel("点击账号行查看详情。已清完表示流程结束、体力不足 40 且预设聚落已清。"
                                 "周本和游园按周统计，— 表示暂无记录或未设置。", self.view)
        self.note.setWordWrap(True)
        self.vBoxLayout.addWidget(self.note)
        qconfig.themeChangedFinished.connect(self.refresh)
        prev.clicked.connect(lambda: self.change(-1))
        self.next.clicked.connect(lambda: self.change(1))
        today.clicked.connect(lambda: self.change(0))
        self.search.textChanged.connect(self.refresh)
        self.timer = QTimer(self, interval=3000)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def change(self, offset):
        day = (self.day or game_day()) + timedelta(days=offset)
        self.day = day if offset and day < game_day() else None
        self.refresh()

    def remove_record(self, day, row):
        account = f"尾号 {row.suffix}" if row.suffix else "当前账号"
        content = (f"{day}  ·  {account}  ·  玩家 ID {row.uid or '未识别'}\n"
                   f"将移除当天 {len(row.runs)} 次运行的本地统计及仅属于当天的同步队列记录。"
                   "已发送的网站数据和账号配置会保留。正在执行的任务可能产生新记录。此操作无法撤销。")
        dialog = MessageBox("确认移除当天记录？", content, self.window())
        dialog.yesButton.setText("确认移除")
        dialog.cancelButton.setText("取消")
        dialog.cancelButton.setFocus()
        if not dialog.exec():
            return
        try:
            remove_day(day, row.runs)
        except sqlite3.Error:
            self.total.setText("移除失败，统计库正忙或无法写入，请稍后重试")
            self.last = None
            return
        self.expanded.clear()
        self.refresh()

    def retry(self, runs):
        try:
            resume(runs)
        except sqlite3.Error:
            self.total.setText("队列正忙，请稍后重试")
            self.last = None
            return
        self.refresh()

    def refresh(self):
        day = self.day or game_day()
        self.dateLabel.setText(day.isoformat())
        self.next.setEnabled(day < game_day())
        query = self.search.text().strip().upper()
        error = ""
        try:
            accounts = enabled_accounts() if not self.day else ()
            rows = summaries(day, accounts=accounts)
            if accounts:
                cfg = DailyRuntimeConfig(DailyConfig(
                    tacetDiscordNestOpen=paramConfig.tacetDiscordNestOpen.value,
                    tacetDiscordNest=paramConfig.tacetDiscordNest.value,
                    accountTacetDiscordNest=paramConfig.dailyAccountTacetDiscordNest.value,
                ))
                tr = I18nTr(Language.ZH)
                for row in rows:
                    if not row.time and row.suffix in accounts:
                        row.plan = sorted(tr(n).raw for n in cfg.tacet_discord_nests(row.suffix) if tr(n))
        except (sqlite3.Error, OSError, ValueError):
            rows = []
            error = "统计记录暂时无法读取，稍后自动重试"
        rows = [r for r in rows if query in r.suffix or query in r.uid]
        rows.sort(key=lambda r: daily_state(r)[0])
        try:
            statuses, pause = states(rows)
        except (sqlite3.Error, OSError, ValueError):
            statuses = {id(r): State("读取失败", "error", "同步队列暂时无法读取，稍后自动重试") for r in rows}
            pause = ""
        syncs = [statuses.get(id(r), State()) for r in rows]
        state = (day, rows, query, error, isDarkTheme(), syncs, pause)
        if self.last == state:
            return
        if not self.last or self.last[0] != day:
            self.expanded.clear()
        self.last = state
        self.pauseText.setVisible(bool(pause))
        self.reactivate.setVisible(bool(pause))
        self.pauseText.setText("网站同步已全局暂停  ·  " + pause)
        while self.lines.count() > 1:
            widget = self.lines.takeAt(1).widget()
            widget.hide()
            widget.deleteLater()
        self.table.setVisible(bool(rows))
        self.note.setVisible(bool(rows))
        if not rows:
            self.total.setText(error or ("没有匹配的账号" if query else "当天暂无记录"))
            return
        spent = sum(r.spent for r in rows)
        complete = sum(daily_state(r)[2] == "done" for r in rows)
        self.total.setText(f"{len(rows)} 个账号    ·    未清完或待确认 {len(rows) - complete}    ·    "
                           f"已清完 {complete}    ·    共消耗 {spent} 体力")
        fg, bg, shade = ("#f2f3f6", "#292a2e", "255,255,255") if isDarkTheme() else (
            "#22252b", "#ffffff", "0,0,0")
        self.table.setStyleSheet(f"""
            QWidget#statsTable {{background: {bg}; border: 1px solid rgba({shade}, 24); border-radius: 8px;}}
            QWidget#statsHeader {{background: rgba({shade}, 12); border-top-left-radius: 7px;
                                  border-top-right-radius: 7px;}}
            QWidget#statsHeader QLabel, AccountRow QLabel {{color: {fg}; font-size: 13px;}}
            AccountRow {{border: none; border-top: 1px solid rgba({shade}, 22); background: transparent;}}
            AccountRow:hover {{background: rgba({shade}, 14);}}
            AccountRow:checked, QWidget#accountDetails {{background: rgba(66, 150, 232, 22);}}
            AccountRow:focus {{border: 1px solid #4598d6;}}
        """)
        for index, row in enumerate(rows):
            key = (row.suffix, row.uid, index if not row.suffix and not row.uid else None)
            sync = syncs[index]
            button = AccountRow(row, sync, self.table)
            details = AccountDetails(row, sync, self.table)
            details.removeRequested.connect(lambda d=day, r=row: self.remove_record(d, r))
            details.retryRequested.connect(lambda runs=sync.runs: self.retry(runs))
            details.setAttribute(Qt.WA_StyledBackground)
            self.lines.addWidget(button)
            self.lines.addWidget(details)
            details.setVisible(key in self.expanded)
            button.setChecked(key in self.expanded)
            button.toggled.connect(details.setVisible)
            button.toggled.connect(lambda checked, k=key: self.toggle(k, checked))

    def toggle(self, key, checked):
        if checked:
            self.expanded.add(key)
        else:
            self.expanded.discard(key)
