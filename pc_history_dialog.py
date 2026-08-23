#!/usr/bin/env python3
"""
pc_history_dialog — the bubble widget's "Today's history" editor.

Opened from the bubble's right-click menu, it lists everything the
widget queued to the phone today (newest first, from the local log in
pc_widget_history) and lets each entry be edited or deleted:

  · Edit opens a linked start / end / duration editor — moving the
    start slides the end (duration preserved), changing the end
    recomputes the duration, and changing the duration moves the end.
  · Edits/deletes rewrite the local log AND queue a correction event
    (session_edit / session_delete) so the phone inverts the original
    and applies the corrected values. Corrections are only queued when
    the phone app advertises support (pc_widget_sync.corrections_
    supported); otherwise the change stays local and the dialog says so.
"""

from datetime import datetime, timedelta

from PyQt5.QtCore import QDateTime, Qt
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QDateTimeEdit,
    QVBoxLayout,
)

import pc_widget_history as history
import pc_widget_sync as sync


class HistoryEntryEditDialog(QDialog):
    """
    Linked start / end / duration editor for one history entry.

    The three fields are kept consistent live: start moves the end
    (duration preserved), the end recomputes the duration, and the
    duration moves the end. OK returns the corrected triple via
    start_time() / end_time() / minutes().
    """

    def __init__(self, habit_name: str, start: datetime, end: datetime,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle('Edit entry — {}'.format(habit_name))
        self.setModal(True)
        self._syncing = False
        layout = QFormLayout(self)
        self.start_edit = QDateTimeEdit(QDateTime(start), self)
        self.end_edit = QDateTimeEdit(QDateTime(end or start), self)
        for editor in (self.start_edit, self.end_edit):
            editor.setCalendarPopup(True)
            editor.setDisplayFormat('yyyy-MM-dd HH:mm')
        self.end_edit.setMinimumDateTime(self.start_edit.dateTime())
        self.minutes_spin = QSpinBox(self)
        self.minutes_spin.setRange(0, 24 * 60)
        self.minutes_spin.setSuffix(' min')
        self.minutes_spin.setValue(max(0, int(
            ((end or start) - start).total_seconds() // 60)))
        self.start_edit.dateTimeChanged.connect(self._start_moved)
        self.end_edit.dateTimeChanged.connect(self._end_moved)
        self.minutes_spin.valueChanged.connect(self._duration_moved)
        layout.addRow('Started', self.start_edit)
        layout.addRow('Ended', self.end_edit)
        layout.addRow('Duration', self.minutes_spin)
        hint = QLabel('Changing the end time updates the duration and '
                      'vice versa; moving the start keeps the duration.')
        hint.setWordWrap(True)
        layout.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok |
                                   QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    # -- linkage -----------------------------------------------------

    def _start_moved(self, _):
        if self._syncing:
            return
        self._syncing = True
        try:
            # duration is authoritative: slide the end along
            start = self.start_edit.dateTime().toPyDateTime()
            self.end_edit.setMinimumDateTime(self.start_edit.dateTime())
            self.end_edit.setDateTime(
                QDateTime(start + timedelta(minutes=self.minutes_spin.value())))
        finally:
            self._syncing = False

    def _end_moved(self, _):
        if self._syncing:
            return
        self._syncing = True
        try:
            start = self.start_edit.dateTime().toPyDateTime()
            end = self.end_edit.dateTime().toPyDateTime()
            if end < start:
                end = start
                self.end_edit.setDateTime(QDateTime(end))
            self.minutes_spin.setValue(
                max(0, int((end - start).total_seconds() // 60)))
        finally:
            self._syncing = False

    def _duration_moved(self, _):
        if self._syncing:
            return
        self._syncing = True
        try:
            start = self.start_edit.dateTime().toPyDateTime()
            self.end_edit.setDateTime(
                QDateTime(start + timedelta(minutes=self.minutes_spin.value())))
        finally:
            self._syncing = False

    # -- results -----------------------------------------------------

    def start_time(self) -> datetime:
        return self.start_edit.dateTime().toPyDateTime()

    def end_time(self) -> datetime:
        return self.end_edit.dateTime().toPyDateTime()

    def minutes(self) -> int:
        return self.minutes_spin.value()


def _entry_label(entry: dict) -> str:
    """One row of the list: times, duration, habit, status flags."""
    start, end = history.entry_times(entry)
    habit = entry.get('habit') or '?'
    if entry.get('kind') == 'session' and start is not None and end is not None:
        label = '{:%H:%M}–{:%H:%M}  ({} min)  {}'.format(
            start, end, history.entry_duration_minutes(entry), habit)
    else:
        label = 'tap  {:%H:%M}  {}'.format(start or datetime.now(), habit)
    if entry.get('status') == 'failed':
        label += '   [not sent]'
    if entry.get('correction') == 'edited':
        label += '   [edited]'
    return label


class PcHistoryDialog(QDialog):
    """Today's queued events, newest first, each editable/deletable."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Today's history — {}".format(
            datetime.now().strftime('%Y-%m-%d')))
        self.setModal(True)
        self.resize(520, 420)
        self._corrections_ok = sync.corrections_supported()
        layout = QVBoxLayout(self)
        self.info = QLabel(self)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.list = QListWidget(self)
        self.list.itemDoubleClicked.connect(lambda _a, _b: self.edit_selected())
        layout.addWidget(self.list, 1)
        self.note = QLabel(self)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        row = QHBoxLayout()
        self.edit_btn = QPushButton('Edit…', self)
        self.delete_btn = QPushButton('Delete', self)
        refresh_btn = QPushButton('Refresh', self)
        self.edit_btn.clicked.connect(self.edit_selected)
        self.delete_btn.clicked.connect(self.delete_selected)
        refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.edit_btn)
        row.addWidget(self.delete_btn)
        row.addWidget(refresh_btn)
        row.addStretch(1)
        close_box = QDialogButtonBox(QDialogButtonBox.Close)
        close_box.rejected.connect(self.reject)
        row.addWidget(close_box)
        layout.addLayout(row)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.refresh()

    # -- list --------------------------------------------------------

    def refresh(self):
        self.list.clear()
        entries = history.today_entries()
        if entries:
            self.info.setText('{} entr{} today, newest first — double-click '
                              'to edit.'.format(
                                  len(entries),
                                  'y' if len(entries) == 1 else 'ies'))
        else:
            self.info.setText('Nothing sent to the phone yet today.')
        for entry in entries:
            item = QListWidgetItem(_entry_label(entry))
            item.setData(Qt.UserRole, entry.get('id'))
            self.list.addItem(item)
        self._update_buttons()

    def _selected_id(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _update_buttons(self):
        has = self._selected_id() is not None
        self.edit_btn.setEnabled(has)
        self.delete_btn.setEnabled(has)

    # -- actions -----------------------------------------------------

    def edit_selected(self):
        entry_id = self._selected_id()
        if not entry_id:
            return
        entry = history.find_entry(entry_id)
        if not entry:
            self.refresh()
            return
        start, end = history.entry_times(entry)
        if start is None:
            self.note.setText('This entry has no readable times.')
            return
        dlg = HistoryEntryEditDialog(entry.get('habit') or '?',
                                     start, end or start, self)
        if dlg.exec_() != QDialog.Accepted:
            return
        orig = history.update_entry(entry_id, dlg.start_time(),
                                    dlg.end_time(), dlg.minutes())
        self._queue_correction(orig, 'session_edit',
                               start=dlg.start_time(), end=dlg.end_time(),
                               minutes=dlg.minutes())
        self.refresh()

    def delete_selected(self):
        entry_id = self._selected_id()
        if not entry_id:
            return
        entry = history.find_entry(entry_id)
        if not entry:
            self.refresh()
            return
        start, _ = history.entry_times(entry)
        what = '{} at {:%H:%M}'.format(entry.get('habit') or '?',
                                       start or datetime.now())
        if QMessageBox.question(
                self, 'Delete entry',
                'Delete "{}" from today\'s history?'.format(what),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        orig = history.remove_entry(entry_id)
        self._queue_correction(orig, 'session_delete')
        self.refresh()

    def _queue_correction(self, orig, action, start=None, end=None,
                          minutes=0):
        """
        Sends the correction for an entry the phone already applied.
        Local-only entries (bridge write failed) never reached the
        phone, so they need no correction; unsupported phones get a
        clear note instead of a misread event.
        """
        if not orig or orig.get('status') != 'sent':
            self.note.setText('Updated the local log only — this entry '
                              'never reached the phone.')
            return
        if not self._corrections_ok:
            self.note.setText('Saved locally — the phone app does not yet '
                              'support corrections (update the app to sync '
                              'edits and deletes).')
            return
        if sync.append_correction_event(orig.get('habit') or '?', action,
                                        orig, start=start, end=end,
                                        minutes=minutes):
            self.note.setText('Correction queued ✓ — the phone will pick '
                              'it up on its next sync.')
        else:
            self.note.setText('Local entry updated, but the correction '
                              'could not be queued (bridge unreachable).')
