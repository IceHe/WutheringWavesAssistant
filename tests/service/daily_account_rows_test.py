import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.config.config import Config, parse_daily_account_suffixes
from src.core.i18n import I18nText


class DailyAccountRowsTest(unittest.TestCase):
    def test_daily_rows_use_drop_order_and_preserve_each_account_selection(self):
        from PySide6.QtCore import QPointF, Qt, QTranslator
        from PySide6.QtWidgets import QApplication, QDialog
        from qfluentwidgets import CheckBox, SwitchButton

        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            app = QApplication.instance() or QApplication([])
        from src.gui.common.config import paramConfig
        from src.gui.components.my_tree_combo_box import IconTreeComboBox
        from src.gui.view.home.daily import DailyWidget
        from src.gui.view.home.daily_account_rows import _NestSelectionDialog

        translator = QTranslator()
        translations = Path(__file__).resolve().parents[2] / "src/gui/resource/i18n/gallery.zh_CN.qm"
        self.assertTrue(translator.load(str(translations)))
        app.installTranslator(translator)
        self.addCleanup(app.removeTranslator, translator)

        items = (paramConfig.dailyMultiAccount, paramConfig.dailyAccountSuffixes,
                 paramConfig.dailyAccountTacetSuppression, paramConfig.dailyAccountForgeryChallenge,
                 paramConfig.dailyAccountTacetDiscordNest, paramConfig.dailyAccountDisabledSuffixes,
                 paramConfig.dailyAccountTacetSuppressionDisabledSuffixes,
                 paramConfig.dailyAccountForgeryChallengeDisabledSuffixes, paramConfig.dailyAccountWeeklyChallenge,
                 paramConfig.dailyAccountWeeklyChallengeDisabledSuffixes)
        original = [paramConfig.get(item) for item in items]
        for item, value in zip(items, original):
            self.addCleanup(paramConfig.set, item, value, False)

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "param-config.json"
            with patch.object(paramConfig._cfg, "file", path):
                for item, value in zip(items, (False, "6663, 9892", {}, {}, {}, [], [], [], {}, [])):
                    paramConfig.set(item, value, save=False)
                widget = DailyWidget()
                self.addCleanup(widget.close)
                widget.resize(850, 700)
                widget.show()
                rows = widget.dailyAccountRows
                self.assertTrue(rows.isHidden())
                widget.multiAccountCheckBox.setChecked(True)
                self.assertFalse(rows.isHidden())
                first, second = rows._rows()
                self.assertEqual(first.dungeon.currentText(), "沿用全局")
                self.assertEqual(first.dungeon_icon.toolTip(), "无音区")
                self.assertEqual(first.forgery_icon.toolTip(), "武器及技能材料")
                self.assertEqual(first.forgery.currentText(), "沿用全局")
                self.assertEqual(first.nests.text(), "聚落：沿用全局")
                self.assertIsInstance(first.enabled_switch, SwitchButton)
                self.assertIsInstance(first.dungeon_checkbox, CheckBox)
                self.assertIsInstance(first.forgery_checkbox, CheckBox)
                self.assertTrue(first.enabled_switch.isChecked())
                self.assertTrue(second.enabled_switch.isChecked())
                self.assertTrue(first.dungeon_checkbox.isChecked())
                self.assertTrue(first.forgery_checkbox.isChecked())
                self.assertEqual(rows.configuration(require_minimum=True), ("6663, 9892", {}, {}, {}, [], [], [], {}, []))

                def select(combo, dungeon_id):
                    model = combo.model()
                    if dungeon_id is None:
                        index = model.index(0, 0)
                    else:
                        matches = model.match(model.index(0, 0), Qt.ItemDataRole.UserRole, dungeon_id, 1,
                                              Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
                        index = matches[0]
                    combo.setCurrentModelIndex(index)

                stillness, flames = I18nText.TacetFieldHeartOfStillness, I18nText.TacetFieldHeartOfFlames
                app.processEvents()
                self.assertGreater(first.dungeon_checkbox.x(), first.enabled_switch.geometry().right())
                self.assertEqual(first.weekly_checkbox.x(), first.forgery_checkbox.x())
                self.assertEqual(first.weekly_label.text(), "周本")
                weekly = I18nText.AnchorThatDefinesTheEra
                select(first.weekly, weekly)
                second.weekly_checkbox.click()
                self.assertFalse(second.weekly.isEnabled())
                select(first.dungeon, stillness)
                select(second.dungeon, flames)
                wingfall, silent = I18nText.WingfallChasm, I18nText.SilentChasm
                select(first.forgery, wingfall)
                select(second.forgery, silent)
                for combo, source, source_index in (
                    (first.dungeon, widget.tacetSuppressionComboBox, widget.tacetSuppressionNodes[stillness]),
                    (first.forgery, widget.forgeryChallengeComboBox, widget.forgeryChallengeNodes[wingfall]),
                ):
                    self.assertIsInstance(combo, IconTreeComboBox)
                    self.assertTrue(combo.isAutoWidth())
                    actual_icons = combo.itemIcons(combo.currentModelIndex())
                    expected_icons = source.itemIcons(source_index)
                    self.assertTrue(actual_icons and all(not icon.isNull() for icon in actual_icons))
                    self.assertEqual([icon.cacheKey() for icon in actual_icons],
                                     [icon.cacheKey() for icon in expected_icons])
                    self.assertEqual(combo.currentModelIndex().parent().data(), source_index.parent().data())
                first.dungeon_checkbox.click()
                second.forgery_checkbox.click()
                self.assertFalse(first.dungeon.isEnabled())
                self.assertTrue(first.forgery.isEnabled())
                self.assertTrue(second.dungeon.isEnabled())
                self.assertFalse(second.forgery.isEnabled())
                rows.add_button.click()
                third = rows._rows()[2]
                third.suffix.setText("917")
                self.assertEqual(Config.load(path).daily.accountSuffixes, "6663, 9892")
                third.suffix.setText("917a")
                self.assertEqual(Config.load(path).daily.accountSuffixes, "6663, 9892, 917A")

                def edit_nests(row, choose):
                    def apply(dialog):
                        choose(dialog)
                        return QDialog.DialogCode.Accepted
                    with patch.object(_NestSelectionDialog, "exec", apply):
                        row.nests.click()

                def choose_one(dialog):
                    dialog.inherit.click()
                    dialog.checks[simulacrum].click()

                simulacrum = I18nText.SimulacrumNexusTacetDiscordNest
                dust_plains = I18nText.DustPlainsTacetDiscordNest
                edit_nests(first, lambda dialog: dialog.select_all.click())
                edit_nests(second, choose_one)
                self.assertEqual(Config.load(path).daily.accountTacetDiscordNest["9892"], [simulacrum])
                def choose_dust_plains(dialog):
                    checkbox = dialog.checks[dust_plains]
                    self.assertIn("荒弃平原残象聚落", checkbox.text())
                    checkbox.click()

                edit_nests(second, choose_dust_plains)
                edit_nests(third, lambda dialog: dialog.skip.click())
                selected_nests = {"6663": "All", "9892": [dust_plains, simulacrum], "917A": []}
                second.enabled_switch.indicator.click()
                app.processEvents()
                self.assertLess(first.handle.geometry().right(), first.enabled_switch.geometry().left())
                self.assertLess(first.enabled_switch.geometry().right(), first.suffix.geometry().left())
                self.assertLess(first.suffix.geometry().bottom(), first.dungeon.geometry().top())
                self.assertLess(first.remove.geometry().bottom(), first.nests.geometry().top())
                self.assertEqual(first.dungeon.y(), first.forgery.y())
                self.assertEqual(first.forgery.y(), first.nests.y())
                self.assertLess(first.dungeon_checkbox.geometry().right(), first.dungeon.x())
                self.assertLess(first.forgery_checkbox.geometry().right(), first.forgery.x())
                self.assertLess(first.dungeon.geometry().right(), first.forgery.x())
                self.assertLess(first.forgery.geometry().right(), first.nests.x())
                self.assertLess(first.nests.geometry().right(), first.width())
                self.assertEqual(first.forgery.x(), second.forgery.x())
                self.assertEqual(first.nests.x(), second.nests.x())

                event = Mock(source=lambda: third.handle, position=lambda: QPointF(15, first.geometry().top()))
                event.mimeData.return_value.hasFormat.return_value = True
                rows.dragEnterEvent(event)
                rows.dragMoveEvent(event)
                self.assertEqual(rows._drop_before, 0)
                rows.dragLeaveEvent(event)
                self.assertIsNone(rows._drop_before)
                self.assertEqual(rows._rows(), [first, second, third])
                rows.dropEvent(event)
                self.assertEqual(rows._rows(), [third, first, second])

                app.processEvents()
                event = Mock(source=lambda: first.handle, position=lambda: QPointF(15, second.geometry().bottom()))
                event.mimeData.return_value.hasFormat.return_value = True
                rows.dropEvent(event)
                self.assertEqual(rows._rows(), [third, second, first])
                event = Mock(source=lambda: first.handle, position=lambda: QPointF(-1, -1))
                event.mimeData.return_value.hasFormat.return_value = True
                rows.dropEvent(event)
                event.ignore.assert_called_once()
                self.assertEqual(rows._rows(), [third, second, first])

                snapshot = Config.load(path).daily
                self.assertEqual(parse_daily_account_suffixes(snapshot.accountSuffixes), ("917A", "9892", "6663"))
                self.assertEqual(snapshot.accountTacetSuppression, {"6663": stillness, "9892": flames})
                selected_forgeries = {"6663": wingfall, "9892": silent}
                self.assertEqual(snapshot.accountForgeryChallenge, selected_forgeries)
                self.assertEqual(snapshot.accountTacetDiscordNest, selected_nests)
                self.assertEqual(snapshot.accountDisabledSuffixes, ["9892"])
                self.assertEqual(snapshot.accountTacetSuppressionDisabledSuffixes, ["6663"])
                self.assertEqual(snapshot.accountForgeryChallengeDisabledSuffixes, ["9892"])
                self.assert_submission_order(path, snapshot)
                paramConfig.load(path)
                reopened = DailyWidget()
                self.addCleanup(reopened.close)
                editor = reopened.dailyAccountRows
                self.assertEqual(editor.configuration(require_minimum=True),
                                 ("917A, 9892, 6663", {"6663": stillness, "9892": flames},
                                  selected_forgeries, selected_nests, ["9892"], ["6663"], ["9892"],
                                  {"6663": weekly}, ["9892"]))
                row, disabled, last = editor._rows()
                self.assertFalse(disabled.enabled_switch.isChecked())
                self.assertFalse(disabled.forgery_checkbox.isChecked())
                self.assertEqual(disabled.forgery.currentData(), silent)
                self.assertFalse(last.dungeon_checkbox.isChecked())
                last.dungeon_checkbox.click()
                self.assertTrue(last.dungeon.isEnabled())
                self.assertEqual(last.dungeon.currentData(), stillness)
                self.assertEqual(Config.load(path).daily.accountTacetSuppressionDisabledSuffixes, [])
                select(last.forgery, None)
                self.assertEqual(Config.load(path).daily.accountForgeryChallenge, {"9892": silent})
                row.enabled_switch.indicator.click()
                self.assertTrue(reopened.task.validate().success)
                last.enabled_switch.indicator.click()
                self.assertEqual(reopened.task.validate().message, "请至少勾选一个账号。")
                disabled.enabled_switch.indicator.click()
                self.assertTrue(reopened.task.validate().success)
                row.enabled_switch.indicator.click()
                last.enabled_switch.indicator.click()
                self.assertEqual(Config.load(path).daily.accountDisabledSuffixes, [])
                self.assertEqual([row.nests.text() for row in editor._rows()],
                                 ["聚落：跳过", "聚落：已选 2 个", "聚落：全选"])
                edit_nests(editor._rows()[0], lambda dialog: dialog.inherit.click())
                self.assertNotIn("917A", Config.load(path).daily.accountTacetDiscordNest)
                row = editor._rows()[0]
                row.suffix.setText("9892")
                with self.assertRaisesRegex(ValueError, "9892"):
                    editor.configuration(require_minimum=True)
                row.suffix.setText("")
                select(row.dungeon, stillness)
                with self.assertRaises(ValueError):
                    editor.configuration(require_minimum=True)
                row.suffix.setText("0063")
                select(row.dungeon, None)
                self.assertTrue(editor.configuration(require_minimum=True)[0].startswith("0063"))
                row.remove.click()
                self.assertEqual(Config.load(path).daily.accountSuffixes, "9892, 6663")
                self.assertEqual(Config.load(path).daily.accountTacetDiscordNest,
                                 {"6663": "All", "9892": [dust_plains, simulacrum]})

    def assert_submission_order(self, path, saved):
        from src import application
        from src.controller.main_controller import MainController
        from src.util import file_util

        submissions = []

        def build_task(*, args, **options):
            event, spec, _ = args

            def start():
                config = spec.user_config.rebuild().daily
                submissions.append((parse_daily_account_suffixes(config.accountSuffixes),
                                    config.accountTacetSuppression, config.accountForgeryChallenge,
                                    config.accountTacetDiscordNest,
                                    config.accountDisabledSuffixes, config.accountTacetSuppressionDisabledSuffixes,
                                    config.accountForgeryChallengeDisabledSuffixes))
                event.clear()

            return Mock(start=start)

        monitor = Mock(game_path="game.exe", game_launch=None)
        with (
            patch.object(file_util, "get_temp_config", return_value=path),
            patch("src.controller.main_controller.ProcessBridge"),
            patch("src.controller.main_controller.TaskMonitor", return_value=monitor),
            patch("src.core.tasks.DailyTask.build", side_effect=build_task),
        ):
            self.assertTrue(MainController().execute("DailyTask", "START")[0])
            with patch.object(application, "before"), patch("sys.argv", ["main.py", "--task", "DailyTask"]):
                application.run()
        self.assertEqual(submissions, [(("917A", "9892", "6663"), saved.accountTacetSuppression,
                                        saved.accountForgeryChallenge, saved.accountTacetDiscordNest,
                                        saved.accountDisabledSuffixes, saved.accountTacetSuppressionDisabledSuffixes,
                                        saved.accountForgeryChallengeDisabledSuffixes)] * 2)
