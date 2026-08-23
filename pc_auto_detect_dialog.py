#!/usr/bin/env python3
"""
pc_auto_detect_dialog — per-habit auto-detect rule editor.

Extends the plain "window class" trigger with title refinements so one
application can drive different habits (the writing VSCode project vs
every other code window):

  Window class          base match, as before
  Only when title…      caption must contain one of these patterns
  Except when title…    caption containing one of these never triggers

"Pick window…" lists every open window individually (class + caption);
choosing one can drop its caption straight into either pattern list.
Patterns are editable in place — double-click to trim a full window
title down to just the project name. "Test" checks the rule against
the window that is active right now.
"""

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from auto_detect import MappingRule


class _PatternGroup(QListWidget):
    """An editable list of title-substring patterns."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(84)
        self._add_button = QPushButton('Add')

    def widget_row(self) -> QHBoxLayout:
        """Row with the Add / Remove buttons, wired to this list."""
        remove = QPushButton('Remove selected')
        self._add_button.clicked.connect(self._add_blank)
        remove.clicked.connect(self._remove_selected)
        row = QHBoxLayout()
        row.addWidget(self._add_button)
        row.addWidget(remove)
        row.addStretch(1)
        return row

    def _add_blank(self):
        self.add_pattern('', select_and_edit=True)

    def _remove_selected(self):
        for item in self.selectedItems():
            self.takeItem(self.row(item))

    def add_pattern(self, text: str, select_and_edit: bool = False):
        """Appends a pattern; blank ones open for immediate typing."""
        item = QListWidgetItem(str(text or ''))
        item.setFlags(item.flags() | Qt.ItemIsEditable)
        self.addItem(item)
        if select_and_edit or not str(text or '').strip():
            self.editItem(item)
        self.scrollToItem(item)

    def patterns(self):
        return [self.item(i).text().strip()
                for i in range(self.count())
                if self.item(i).text().strip()]


class _WindowPickDialog(QDialog):
    """
    Lists every open window individually and asks what to take from
    the chosen one: just its class, or its caption as a pattern too.
    """

    CLASS_ONLY, ONLY_WHEN, EXCEPT_WHEN = 0, 1, 2

    def __init__(self, windows, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Pick a window')
        self.setModal(True)
        self.resize(480, 360)
        self.chosen = None            # (class, caption) of the pick
        self.mode = self.CLASS_ONLY
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('Every open window — pick the one this '
                                'trigger is for:'))
        self.list = QListWidget(self)
        for cls, caption in windows:
            item = QListWidgetItem('{}   —   {}'.format(caption or cls, cls))
            item.setData(Qt.UserRole, (cls, caption or ''))
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(self.accept)
        layout.addWidget(self.list, 1)
        self.radio_class = QRadioButton('Use only its window class')
        self.radio_only = QRadioButton(
            'Class + title as an "only when" pattern')
        self.radio_except = QRadioButton(
            'Class + title as an "except when" pattern')
        self.radio_class.setChecked(True)
        group = QButtonGroup(self)
        for radio in (self.radio_class, self.radio_only, self.radio_except):
            group.addButton(radio)
            layout.addWidget(radio)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok |
                                   QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        item = self.list.currentItem()
        if item is not None:
            self.chosen = item.data(Qt.UserRole)
            if self.radio_only.isChecked():
                self.mode = self.ONLY_WHEN
            elif self.radio_except.isChecked():
                self.mode = self.EXCEPT_WHEN
        super().accept()


class PcAutoDetectDialog(QDialog):
    """Edits one habit's MappingRule (class + title refinements)."""

    def __init__(self, controller, habit_name: str, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.habit = habit_name
        self.setWindowTitle('Auto-detect trigger — {}'.format(habit_name))
        self.setModal(True)
        self.resize(460, 480)
        rule = controller.mapping_for(habit_name) or MappingRule('')

        layout = QVBoxLayout(self)
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        layout.addWidget(QLabel('Window class:'))
        self.class_edit = QLineEdit(rule.window_class, self)
        self.class_edit.textChanged.connect(self._refresh_summary)
        pick_btn = QPushButton('Pick window…', self)
        pick_btn.clicked.connect(
            lambda: controller.request_raw_windows(self._show_picker))
        row = QHBoxLayout()
        row.addWidget(self.class_edit, 1)
        row.addWidget(pick_btn)
        layout.addLayout(row)

        layout.addWidget(QLabel('Only when the window title contains '
                                '(leave empty to match every title):'))
        self.only_list = _PatternGroup(self)
        for pattern in rule.title_matches:
            self.only_list.add_pattern(pattern)
        layout.addWidget(self.only_list)
        layout.addLayout(self.only_list.widget_row())

        layout.addWidget(QLabel('Except when the window title contains:'))
        self.except_list = _PatternGroup(self)
        for pattern in rule.title_exceptions:
            self.except_list.add_pattern(pattern)
        layout.addWidget(self.except_list)
        layout.addLayout(self.except_list.widget_row())

        self.note = QLabel(self)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        test_btn = QPushButton('Test against the active window', self)
        test_btn.clicked.connect(self._test_rule)
        layout.addWidget(test_btn)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok |
                                   QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        remove_btn = QPushButton('Remove trigger', self)
        remove_btn.clicked.connect(self._remove_trigger)
        buttons.addButton(remove_btn, QDialogButtonBox.DestructiveRole)
        layout.addWidget(buttons)
        self._refresh_summary()

    # -- rule plumbing -------------------------------------------------

    def _build_rule(self) -> MappingRule:
        return MappingRule(self.class_edit.text().strip(),
                           self.only_list.patterns(),
                           self.except_list.patterns())

    def _refresh_summary(self):
        rule = self._build_rule()
        self.summary.setText('Current rule: {}'.format(rule.describe()))

    def _show_picker(self, windows):
        if not windows:
            self.note.setText('No windows could be listed — the desktop '
                              'backend is unavailable.')
            return
        dlg = _WindowPickDialog(windows, self)
        if dlg.exec_() != QDialog.Accepted or dlg.chosen is None:
            return
        cls, caption = dlg.chosen
        self.class_edit.setText(cls)
        if dlg.mode == _WindowPickDialog.ONLY_WHEN and caption:
            self.only_list.add_pattern(caption)
            self.note.setText('Added to "only when" — double-click the '
                              'pattern to trim it to just the project '
                              'name.')
        elif dlg.mode == _WindowPickDialog.EXCEPT_WHEN and caption:
            self.except_list.add_pattern(caption)
            self.note.setText('Added to "except when" — double-click the '
                              'pattern to trim it to just the project '
                              'name.')
        else:
            self.note.setText('Window class set to "{}".'.format(cls))
        self._refresh_summary()

    def _test_rule(self):
        cls, caption = self.controller.active_window()
        if not cls:
            self.note.setText('No window is known to be active right now.')
            return
        rule = self._build_rule()
        if rule.matches(cls, caption):
            self.note.setText('✓ Would trigger for: [{}] "{}"'.format(
                cls, caption))
        else:
            self.note.setText('✗ Would NOT trigger for: [{}] "{}"'.format(
                cls, caption))

    def _save(self):
        if not self.class_edit.text().strip():
            self.note.setText('A window class is required — use '
                              '"Pick window…" to choose one.')
            return
        self.controller.set_rule(self.habit, self._build_rule())
        self.accept()

    def _remove_trigger(self):
        self.controller.clear_mapping(self.habit)
        self.accept()
