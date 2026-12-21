#!/usr/bin/env python3
"""
pc_auto_detect_dialog — per-habit auto-detect trigger editor.

A habit can have ANY NUMBER of triggers; while you type in a window that
matches ANY of them the habit's timer runs. Each trigger is one window
class with its OWN title refinements, so the same application can drive
different habits (the writing VSCode project vs every other code
window) and one habit can follow the same work across several programs
(a konsole AND an editor project):

  Trigger 1   Window class          base match
              Only when title…      caption must contain one of these
              Except when title…    caption containing one never triggers
  Trigger 2   …with its own patterns

"Add trigger…" (and each trigger's "Pick window…") lists every open
window individually (class + caption); choosing one can drop its caption
straight into either pattern list. Patterns are editable in place —
double-click to trim a full window title down to just the project name.
"Test" checks every trigger against the window that is active right now.
"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from auto_detect import MappingRule


class _PatternGroup(QListWidget):
    """An editable list of title-substring patterns."""

    changed = pyqtSignal()          # a pattern was added / removed / edited

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(84)
        self._add_button = QPushButton('Add')
        # drive the summary off the MODEL's signals: however a pattern
        # is added, removed or renamed (buttons, inline edit, a
        # caller's takeItem), the trigger's description follows
        self.itemChanged.connect(self.changed.emit)
        self.model().rowsInserted.connect(self.changed.emit)
        self.model().rowsRemoved.connect(self.changed.emit)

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
            self.takeItem(self.row(item))     # rowsRemoved → changed

    def add_pattern(self, text: str, select_and_edit: bool = False):
        """Appends a pattern; blank ones open for immediate typing."""
        item = QListWidgetItem(str(text or ''))
        item.setFlags(item.flags() | Qt.ItemIsEditable)
        self.addItem(item)                   # rowsInserted → changed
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


class _TriggerGroup(QGroupBox):
    """
    ONE trigger: a window class with its OWN only-when / except-when
    title pattern lists. Knows nothing about the controller — it just
    reports `changed` while being edited and asks the dialog for a
    window pick (`pick_requested`) or its own removal.
    """

    changed = pyqtSignal()
    pick_requested = pyqtSignal()
    remove_requested = pyqtSignal()

    def __init__(self, number, rule=None, parent=None):
        super().__init__('Trigger {}'.format(number), parent)
        rule = rule or MappingRule('')
        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel('Window class:'))
        self.class_edit = QLineEdit(rule.window_class, self)
        self.class_edit.textChanged.connect(self.changed)
        row.addWidget(self.class_edit, 1)
        pick_btn = QPushButton('Pick window…', self)
        pick_btn.clicked.connect(self.pick_requested)
        row.addWidget(pick_btn)
        remove_btn = QPushButton('Remove trigger', self)
        remove_btn.setToolTip('Delete this one trigger')
        remove_btn.clicked.connect(self.remove_requested)
        row.addWidget(remove_btn)
        layout.addLayout(row)

        columns = QHBoxLayout()
        self.only_list = self._pattern_column(
            columns, 'Only when the title contains:', rule.title_matches)
        self.except_list = self._pattern_column(
            columns, 'Except when the title contains:', rule.title_exceptions)
        layout.addLayout(columns)

    def _pattern_column(self, columns, title, patterns):
        col = QVBoxLayout()
        col.addWidget(QLabel(title))
        group = _PatternGroup(self)
        for pattern in patterns:
            group.add_pattern(pattern)
        group.changed.connect(self.changed)
        col.addWidget(group)
        col.addLayout(group.widget_row())
        columns.addLayout(col, 1)
        return group

    def rule(self) -> MappingRule:
        return MappingRule(self.class_edit.text().strip(),
                           self.only_list.patterns(),
                           self.except_list.patterns())

    def is_blank(self) -> bool:
        """
        Nothing entered at all (an empty "Add" pattern row doesn't
        count) — an untouched "Add trigger" slot.
        """
        return not (self.class_edit.text().strip()
                    or self.only_list.patterns()
                    or self.except_list.patterns())

    def set_number(self, number):
        self.setTitle('Trigger {}'.format(number))


class PcAutoDetectDialog(QDialog):
    """
    Edits one habit's trigger list: any number of (window class + title
    refinements) rules stacked as individual groups — the timer runs
    while typing in a window that matches ANY of them.
    """

    def __init__(self, controller, habit_name: str, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.habit = habit_name
        self.setWindowTitle('Auto-detect triggers — {}'.format(habit_name))
        self.setModal(True)
        self.resize(600, 760)
        rules = controller.mapping_for(habit_name) or [MappingRule('')]

        layout = QVBoxLayout(self)
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        # the triggers stack vertically; a scroll area keeps the dialog
        # on screen once there are more than fit
        stack = QWidget(self)
        self._stack_layout = QVBoxLayout(stack)
        self._stack_layout.addStretch(1)     # groups hug the top
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(stack)
        layout.addWidget(self._scroll, 1)

        self._groups = []
        for rule in rules:
            self._append_group(rule)

        add_btn = QPushButton('Add trigger…', self)
        add_btn.clicked.connect(self._add_trigger)
        layout.addWidget(add_btn)

        self.note = QLabel(self)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        test_btn = QPushButton(
            'Test every trigger against the active window', self)
        test_btn.clicked.connect(self._test_rules)
        layout.addWidget(test_btn)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok |
                                   QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        remove_btn = QPushButton('Remove all triggers', self)
        remove_btn.clicked.connect(self._remove_trigger)
        buttons.addButton(remove_btn, QDialogButtonBox.DestructiveRole)
        layout.addWidget(buttons)
        self._refresh_summary()

    # -- the trigger stack ----------------------------------------------

    def _append_group(self, rule) -> _TriggerGroup:
        """Adds a trigger group at the bottom of the stack."""
        group = _TriggerGroup(len(self._groups) + 1, rule)
        group.changed.connect(self._refresh_summary)
        group.pick_requested.connect(lambda g=group: self._pick_for(g))
        group.remove_requested.connect(lambda g=group: self._remove_group(g))
        # before the trailing stretch, so groups stay top-aligned
        self._stack_layout.insertWidget(
            self._stack_layout.count() - 1, group)
        self._groups.append(group)
        self._scroll.ensureWidgetVisible(group)
        self._refresh_summary()
        return group

    def _remove_group(self, group):
        self._groups.remove(group)
        self._stack_layout.removeWidget(group)
        group.hide()
        group.deleteLater()
        for number, other in enumerate(self._groups, 1):
            other.set_number(number)
        self._refresh_summary()

    def _add_trigger(self):
        """
        "Add trigger…": a new trigger straight from the window picker.
        With no desktop backend to list windows, a blank one to type a
        class into instead — the dialog must never dead-end.
        """
        self.controller.request_raw_windows(self._add_from_pick)

    def _add_from_pick(self, windows):
        if not windows:
            group = self._append_group(MappingRule(''))
            group.class_edit.setFocus()
            self.note.setText('No windows could be listed — the desktop '
                              'backend is unavailable. Enter the window '
                              'class by hand.')
            return
        pick = self._run_picker(windows)
        if pick is not None:
            self._apply_pick(self._append_group(MappingRule('')), pick)

    def _pick_for(self, group):
        """A trigger's own "Pick window…": retargets that trigger."""
        self.controller.request_raw_windows(
            lambda windows: self._apply_pick(group, self._run_picker(windows)))

    def _run_picker(self, windows):
        """The picker over `windows` → (class, caption, mode) or None."""
        if not windows:
            self.note.setText('No windows could be listed — the desktop '
                              'backend is unavailable.')
            return None
        dlg = _WindowPickDialog(windows, self)
        if dlg.exec_() != QDialog.Accepted or dlg.chosen is None:
            return None
        cls, caption = dlg.chosen
        return cls, caption, dlg.mode

    def _apply_pick(self, group, pick):
        """Fold a picker result into one trigger group."""
        if pick is None:
            return
        cls, caption, mode = pick
        group.class_edit.setText(cls)
        if mode == _WindowPickDialog.ONLY_WHEN and caption:
            group.only_list.add_pattern(caption)
            self.note.setText('Added to "only when" — double-click the '
                              'pattern to trim it to just the project '
                              'name.')
        elif mode == _WindowPickDialog.EXCEPT_WHEN and caption:
            group.except_list.add_pattern(caption)
            self.note.setText('Added to "except when" — double-click the '
                              'pattern to trim it to just the project '
                              'name.')
        else:
            self.note.setText('Window class set to "{}".'.format(cls))
        self._refresh_summary()

    # -- rule plumbing ---------------------------------------------------

    def _rules(self):
        """Every trigger with something entered; blank slots skipped."""
        return [group.rule() for group in self._groups
                if not group.is_blank()]

    def _refresh_summary(self):
        rules = self._rules()
        if not rules:
            self.summary.setText('No triggers yet — use "Add trigger…" or '
                                 'a trigger\'s "Pick window…".')
        else:
            self.summary.setText(
                'Timer runs while typing in ANY of:\n'
                + '\n'.join('• ' + rule.describe() for rule in rules))

    def _test_rules(self):
        cls, caption = self.controller.active_window()
        if not cls:
            self.note.setText('No window is known to be active right now.')
            return
        for number, group in enumerate(self._groups, 1):
            rule = group.rule()
            if rule.window_class and rule.matches(cls, caption):
                self.note.setText('✓ Would trigger for: [{}] "{}" — '
                                  'Trigger {} ({})'.format(
                                      cls, caption, number,
                                      rule.describe()))
                return
        self.note.setText('✗ Would NOT trigger for: [{}] "{}" — no '
                          'trigger matches.'.format(cls, caption))

    def _save(self):
        rules, missing = [], []
        for number, group in enumerate(self._groups, 1):
            if group.is_blank():
                continue          # an untouched "Add trigger" slot
            rule = group.rule()
            if rule.window_class:
                rules.append(rule)
            else:
                missing.append(number)
        if missing:
            self.note.setText('{} — use "Pick window…" or remove '
                              'it.'.format('; '.join(
                                  'Trigger {} has no window class'.format(n)
                                  for n in missing)))
            return
        if rules:
            self.controller.set_rules(self.habit, rules)
        else:
            self.controller.clear_mapping(self.habit)
        self.accept()

    def _remove_trigger(self):
        self.controller.clear_mapping(self.habit)
        self.accept()
