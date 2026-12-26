from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDrag, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, CheckBox, FluentIcon, IconWidget, LineEdit, MessageBoxBase, PushButton,
                           SimpleCardWidget, SubtitleLabel, SwitchButton, ToolButton, TransparentToolButton)

from src.config.config import TacetNestSelection, normalize_daily_account_suffix, split_daily_account_suffixes
from src.gui.components.my_tree_combo_box import IconTreeComboBox


_ROW_MIME = "application/x-wwa-daily-account-row"


class _DragHandle(BodyLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setText("⠿")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedWidth(24)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._press = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        if (event.position().toPoint() - self._press).manhattanLength() < QApplication.startDragDistance():
            return
        self._press = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_ROW_MIME, b"")
        drag.setMimeData(mime)
        drag.setPixmap(self.parentWidget().grab())
        drag.exec(Qt.DropAction.MoveAction)

    def mouseReleaseEvent(self, event):
        self._press = None
        super().mouseReleaseEvent(event)


class _AccountComboBox(IconTreeComboBox):
    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(80)
        self.setShowParentPath(False)
        self.setChildIndentation(15)
        self.setAutoWidth(True)


class _AccountRow(SimpleCardWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.handle = _DragHandle(self)
        self.enabled_switch = SwitchButton(parent=self)
        self.enabled_switch.label.hide()
        self.suffix_label = BodyLabel(self)
        self.suffix = LineEdit(self)
        self.suffix.setFixedWidth(100)
        self.weekly_checkbox = CheckBox(parent=self)
        self.weekly_label = BodyLabel(self)
        self.weekly = _AccountComboBox(self)
        self.dungeon_checkbox = CheckBox(parent=self)
        self.dungeon_icon = IconWidget(FluentIcon.PIN, self)
        self.dungeon = _AccountComboBox(self)
        self.forgery_checkbox = CheckBox(parent=self)
        self.forgery_icon = IconWidget(FluentIcon.BOOK_SHELF, self)
        self.forgery = _AccountComboBox(self)
        self.nests = PushButton(parent=self)
        self.nest_selection: TacetNestSelection | None = None
        self.remove = TransparentToolButton(FluentIcon.DELETE, self)
        for checkbox in (self.weekly_checkbox, self.dungeon_checkbox, self.forgery_checkbox):
            checkbox.setFixedWidth(24)
        for icon in (self.dungeon_icon, self.forgery_icon):
            icon.setFixedSize(16, 16)

        account = QHBoxLayout()
        account.setSpacing(8)
        account.addWidget(self.handle)
        account.addWidget(self.enabled_switch)
        account.addWidget(self.suffix_label)
        account.addWidget(self.suffix)
        account.addStretch()

        layout = QGridLayout(self)
        layout.setContentsMargins(12, 6, 12, 10)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(4)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)
        layout.addLayout(account, 0, 0)
        layout.addWidget(self.remove, 0, 2, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self.nests, 1, 2)
        for line, column, checkbox, label, combo in (
            (0, 1, self.weekly_checkbox, self.weekly_label, self.weekly),
            (1, 0, self.dungeon_checkbox, self.dungeon_icon, self.dungeon),
            (1, 1, self.forgery_checkbox, self.forgery_icon, self.forgery),
        ):
            group = QHBoxLayout()
            group.setSpacing(6)
            if column == 0:
                group.addSpacing(self.handle.width() + self.enabled_switch.sizeHint().width() + 16)
            group.addWidget(checkbox)
            group.addWidget(label)
            group.addWidget(combo, 1)
            layout.addLayout(group, line, column)
        self.setMinimumHeight(layout.sizeHint().height())


class _NestSelectionDialog(MessageBoxBase):
    def __init__(self, options, selection: TacetNestSelection | None, parent):
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel(self.tr("Tacet Discord Nests"), self.widget))
        self.inherit = CheckBox(self.tr("Use global setting"), self.widget)
        self.viewLayout.addWidget(self.inherit)
        actions = QHBoxLayout()
        self.select_all = PushButton(self.tr("Select all"), self.widget)
        self.skip = PushButton(self.tr("Skip"), self.widget)
        actions.addWidget(self.select_all)
        actions.addWidget(self.skip)
        self.viewLayout.addLayout(actions)
        self.checks = {}
        for nest_id, label in options.items():
            checkbox = CheckBox(label, self.widget)
            checkbox.setChecked(selection == "All" or nest_id in (selection or []))
            self.viewLayout.addWidget(checkbox)
            self.checks[nest_id] = checkbox
        self.inherit.toggled.connect(self._set_inherit)
        self.inherit.setChecked(selection is None)
        self.select_all.clicked.connect(lambda: self._set_all(True))
        self.skip.clicked.connect(lambda: self._set_all(False))
        self.yesButton.setText(self.tr("Save"))
        self.cancelButton.setText(self.tr("Cancel"))

    def _set_inherit(self, inherit):
        for checkbox in self.checks.values():
            checkbox.setEnabled(not inherit)

    def _set_all(self, checked):
        self.inherit.setChecked(False)
        for checkbox in self.checks.values():
            checkbox.setChecked(checked)

    def selection(self) -> TacetNestSelection | None:
        if self.inherit.isChecked():
            return None
        selected = [nest_id for nest_id, checkbox in self.checks.items() if checkbox.isChecked()]
        return "All" if selected and len(selected) == len(self.checks) else selected


class DailyAccountRows(QWidget):
    changed = Signal()

    def __init__(self, dungeons, forgeries, nests, parent=None, *, weeklies=()):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._dungeons = dungeons
        self._weeklies = {item.id: item for item in weeklies}
        self._forgeries = {item.id: item for item in forgeries}
        self._nests = {item.id: f"{item.name} - {item.region}" for item in nests if item.enable}
        self._drop_before = None
        self.rows_layout = QVBoxLayout()
        self.rows_layout.setContentsMargins(1, 3, 1, 3)
        self.rows_layout.setSpacing(8)
        self.add_button = ToolButton(FluentIcon.ADD, self)
        self.add_button.setAccessibleName(self.tr("Add account"))
        self.add_button.setToolTip(self.tr("Add account"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self.rows_layout)
        layout.addWidget(self.add_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.add_button.clicked.connect(self._add_blank_row)

    def _rows(self):
        return [self.rows_layout.itemAt(index).widget() for index in range(self.rows_layout.count())]

    def _add_row(self, suffix="", dungeon=None, forgery=None, nests=None, *,
                 enabled=True, dungeon_enabled=True, forgery_enabled=True, weekly=None, weekly_enabled=True):
        row = _AccountRow(self)
        row.handle.setAccessibleName(self.tr("Drag to reorder account"))
        row.handle.setToolTip(self.tr("Drag to reorder account"))
        enabled_label = self.tr("Run dailies for this account")
        row.enabled_switch.indicator.setAccessibleName(enabled_label)
        row.enabled_switch.indicator.setToolTip(enabled_label)
        row.enabled_switch.setChecked(enabled)
        suffix_label = self.tr("Account suffix")
        row.suffix_label.setText(suffix_label)
        row.suffix.setAccessibleName(suffix_label)
        dungeon_label = self.tr("Tacet Field")
        row.dungeon_icon.setToolTip(dungeon_label)
        row.dungeon.setAccessibleName(self.tr("Account Tacet Field"))
        row.dungeon.currentTextChanged.connect(lambda text: row.dungeon.setToolTip(f"{dungeon_label}\n{text}"))
        forgery_label = self.tr("Weapon and skill materials")
        row.forgery_icon.setToolTip(forgery_label)
        row.forgery.setAccessibleName(self.tr("Account weapon and skill materials"))
        forgery_help = self.tr(
            "With Tacet Field off, claim double for every 80 waveplates. With both enabled, claim double then single for 120 waveplates.")
        row.forgery.currentTextChanged.connect(
            lambda text: row.forgery.setToolTip(f"{forgery_label}\n{text}\n{forgery_help}"))
        row.weekly_label.setText(self.tr("Weekly Challenge"))
        row.weekly.setAccessibleName(row.weekly_label.text())
        row.weekly.currentTextChanged.connect(row.weekly.setToolTip)
        for checkbox, combo, checked, label in (
            (row.weekly_checkbox, row.weekly, weekly_enabled, self.tr("Run weekly challenge for this account")),
            (row.dungeon_checkbox, row.dungeon, dungeon_enabled, self.tr("Run Tacet Field for this account")),
            (row.forgery_checkbox, row.forgery, forgery_enabled, self.tr("Run weapon and skill materials for this account")),
        ):
            checkbox.setAccessibleName(label)
            checkbox.setToolTip(label)
            checkbox.setChecked(checked)
            combo.setEnabled(checked)
            checkbox.toggled.connect(combo.setEnabled)
            checkbox.toggled.connect(self.changed)
        row.nests.clicked.connect(lambda: self._edit_nests(row))
        summaries = (self._nest_summary(selection) for selection in (None, "All", [], list(self._nests)))
        row.nests.setText(max(summaries, key=row.nests.fontMetrics().horizontalAdvance))
        row.nests.setMinimumWidth(row.nests.sizeHint().width())
        self._set_nests(row, nests)
        row.remove.setAccessibleName(self.tr("Remove account"))
        row.remove.setToolTip(self.tr("Remove account"))
        row.suffix.setText(suffix)
        self._populate_challenges(row.dungeon, self._dungeons, dungeon, lambda item: item.name)
        self._populate_challenges(row.forgery, self._forgeries.values(), forgery,
                                  lambda item: f"{item.name} - {item.weapon}")
        self._populate_challenges(row.weekly, self._weeklies.values(), weekly,
                                  lambda item: f"{item.name} - {item.enemy}")
        row.weekly.currentModelIndexChanged.connect(self.changed)
        row.suffix.textChanged.connect(self.changed)
        row.enabled_switch.checkedChanged.connect(self.changed)
        row.dungeon.currentModelIndexChanged.connect(self.changed)
        row.forgery.currentModelIndexChanged.connect(self.changed)
        row.remove.clicked.connect(lambda: self._remove_row(row))
        self.rows_layout.addWidget(row)
        return row

    def _populate_challenges(self, combo, items, selection, label):
        inherited = combo.addItem(self.tr("Use global setting"))
        regions = {}
        nodes = {}
        for item in items:
            if item.region not in regions:
                regions[item.region] = combo.addItem(item.region)
            index = combo.addItem(label(item), parent=regions[item.region], userData=item.id, icons=item.icons)
            combo.setItemEnabled(index, item.enable)
            nodes[item.id] = index

        if selection is None:
            index = inherited
        elif selection in nodes:
            index = nodes[selection]
        else:
            index = combo.addItem(selection, userData=selection)
        combo.setCurrentModelIndex(index)

    def _nest_summary(self, selection):
        if selection is None:
            return self.tr("Nests: use global setting")
        if selection == "All":
            return self.tr("Nests: all")
        if not selection:
            return self.tr("Nests: skip")
        return self.tr("Nests: {count} selected").format(count=len(selection))

    def _set_nests(self, row, selection):
        row.nest_selection = selection
        summary = self._nest_summary(selection)
        row.nests.setText(summary)
        row.nests.setToolTip("\n".join(self._nests.get(nest_id, nest_id) for nest_id in selection)
                            if isinstance(selection, list) and selection else summary)

    def _edit_nests(self, row):
        dialog = _NestSelectionDialog(self._nests, row.nest_selection, self.window())
        if dialog.exec():
            selection = dialog.selection()
            if selection != row.nest_selection:
                self._set_nests(row, selection)
                self.changed.emit()
        dialog.deleteLater()

    def _add_blank_row(self):
        self._add_row().suffix.setFocus()

    def _remove_row(self, row):
        self.rows_layout.removeWidget(row)
        row.hide()
        row.deleteLater()
        self.changed.emit()

    def restore(self, suffix_text, dungeons, forgeries, nests, disabled_suffixes,
                dungeon_disabled_suffixes, forgery_disabled_suffixes, weeklies=None, weekly_disabled_suffixes=()):
        weeklies = {suffix.upper(): value for suffix, value in (weeklies or {}).items()}
        weekly_disabled_suffixes = {normalize_daily_account_suffix(suffix) for suffix in weekly_disabled_suffixes}
        dungeons = {suffix.upper(): dungeon for suffix, dungeon in dungeons.items()}
        forgeries = {suffix.upper(): dungeon for suffix, dungeon in forgeries.items()}
        nests = {suffix.upper(): selection for suffix, selection in nests.items()}
        disabled_suffixes = {normalize_daily_account_suffix(suffix) for suffix in disabled_suffixes}
        dungeon_disabled_suffixes = {normalize_daily_account_suffix(suffix) for suffix in dungeon_disabled_suffixes}
        forgery_disabled_suffixes = {normalize_daily_account_suffix(suffix) for suffix in forgery_disabled_suffixes}
        for row in self._rows():
            self.rows_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        for suffix in split_daily_account_suffixes(suffix_text):
            key = suffix.upper()
            self._add_row(suffix, dungeons.get(key), forgeries.get(key), nests.get(key),
                          enabled=key not in disabled_suffixes,
                          dungeon_enabled=key not in dungeon_disabled_suffixes,
                          forgery_enabled=key not in forgery_disabled_suffixes,
                          weekly=weeklies.get(key), weekly_enabled=key not in weekly_disabled_suffixes)
        if not self.rows_layout.count():
            self._add_row()

    def configuration(self, *, require_minimum=False):
        suffixes = []
        overrides = {}
        weekly_overrides = {}
        weekly_disabled_suffixes = []
        forgery_overrides = {}
        nest_overrides = {}
        disabled_suffixes = []
        dungeon_disabled_suffixes = []
        forgery_disabled_suffixes = []
        for index, row in enumerate(self._rows(), 1):
            text = row.suffix.text().strip()
            dungeon = row.dungeon.currentData()
            forgery = row.forgery.currentData()
            enabled = row.enabled_switch.isChecked()
            dungeon_enabled = row.dungeon_checkbox.isChecked()
            forgery_enabled = row.forgery_checkbox.isChecked()
            weekly = row.weekly.currentData()
            weekly_enabled = row.weekly_checkbox.isChecked()
            if not text and weekly is None and dungeon is None and forgery is None and row.nest_selection is None:
                continue
            if not text:
                raise ValueError(self.tr("Enter an account suffix on row {row}.").format(row=index))
            try:
                suffix = normalize_daily_account_suffix(text)
            except ValueError:
                raise ValueError(self.tr("Use four letters or digits on row {row}.").format(row=index)) from None
            if suffix in suffixes:
                raise ValueError(self.tr("Account suffix {suffix} is already listed.").format(suffix=suffix))
            if dungeon is not None:
                if enabled and dungeon_enabled and not any(item.id == dungeon for item in self._dungeons):
                    raise ValueError(self.tr("Choose a valid Tacet Field on row {row}.").format(row=index))
                overrides[suffix] = dungeon
            if weekly is not None:
                if enabled and weekly_enabled and (weekly not in self._weeklies or not self._weeklies[weekly].enable):
                    raise ValueError(self.tr("Choose a valid weekly challenge on row {row}.").format(row=index))
                weekly_overrides[suffix] = weekly
            if not weekly_enabled:
                weekly_disabled_suffixes.append(suffix)
            if forgery is not None:
                if (enabled and forgery_enabled
                        and (forgery not in self._forgeries or not self._forgeries[forgery].enable)):
                    raise ValueError(self.tr("Choose a valid weapon and skill materials challenge on row {row}.")
                                     .format(row=index))
                forgery_overrides[suffix] = forgery
            if row.nest_selection is not None:
                nest_overrides[suffix] = row.nest_selection
            suffixes.append(suffix)
            if not enabled:
                disabled_suffixes.append(suffix)
            if not dungeon_enabled:
                dungeon_disabled_suffixes.append(suffix)
            if not forgery_enabled:
                forgery_disabled_suffixes.append(suffix)
        if require_minimum and len(suffixes) == len(disabled_suffixes):
            raise ValueError(self.tr("Select at least one account for dailies."))
        return (", ".join(suffixes), overrides, forgery_overrides, nest_overrides, disabled_suffixes,
                dungeon_disabled_suffixes, forgery_disabled_suffixes, weekly_overrides, weekly_disabled_suffixes)

    def _dragged_row(self, event):
        handle = event.source()
        if not event.mimeData().hasFormat(_ROW_MIME) or not isinstance(handle, _DragHandle):
            return None
        row = handle.parentWidget()
        return row if self.rows_layout.indexOf(row) >= 0 else None

    def _insertion_index(self, position):
        rows = self._rows()
        if (not rows or not self.rect().contains(position)
                or position.y() < rows[0].geometry().top() - 3 or position.y() > rows[-1].geometry().bottom() + 3):
            return None
        for index, row in enumerate(rows):
            if position.y() < row.geometry().center().y():
                return index
        return len(rows)

    def _show_insertion(self, index):
        self._drop_before = index
        self.update()

    def dragEnterEvent(self, event):
        if self._dragged_row(event) is not None:
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        index = self._insertion_index(event.position().toPoint())
        self._show_insertion(index)
        if index is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._show_insertion(None)

    def dropEvent(self, event):
        row = self._dragged_row(event)
        index = self._insertion_index(event.position().toPoint())
        self._show_insertion(None)
        if row is None or index is None:
            event.ignore()
            return
        self._move_row(row, index)
        event.acceptProposedAction()

    def _move_row(self, row, before):
        previous = self.rows_layout.indexOf(row)
        if before > previous:
            before -= 1
        if before != previous:
            self.rows_layout.removeWidget(row)
            self.rows_layout.insertWidget(before, row)
            self.changed.emit()

    def paintEvent(self, event):
        super().paintEvent(event)
        index = self._drop_before
        if index is None:
            return
        rows = self._rows()
        if index == 0:
            y = rows[0].geometry().top() - 2
        elif index == len(rows):
            y = rows[-1].geometry().bottom() + 2
        else:
            y = (rows[index - 1].geometry().bottom() + rows[index].geometry().top()) // 2
        painter = QPainter(self)
        painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 2))
        painter.drawLine(2, y, self.width() - 2, y)
