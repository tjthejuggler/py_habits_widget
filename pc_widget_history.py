#!/usr/bin/env python3
"""
pc_widget_history — local log of everything the bubble widget queued to
the phone, for the right-click "Today's history" editor.

The bridge PRUNES events once the phone acks them, so it can't show the
day's history by itself. The widget therefore appends every queued event
here the moment it is sent (in BubbleWidget.stop_timer), and the history
dialog reads/edits this file:

  ~/.config/pc_bubble_widget/history.json
  {"days": {"YYYY-MM-DD": [entry, ...]}}   entry = {
      "id":        bridge event id (or a local id when the bridge write
                   failed — those are marked "failed" and never sent),
      "habit":     habit name,
      "kind":      "session" | "tap",
      "start":     "YYYY-MM-DDTHH:MM:SS",
      "end":       "YYYY-MM-DDTHH:MM:SS",
      "minutes":   int,
      "queued_at": "YYYY-MM-DDTHH:MM:SS",
      "status":    "sent" | "failed",
      "correction": "edited" | "deleted" | absent
  }

Edits and deletes update the local entry AND queue a correction event on
the bridge (kind session_edit / session_delete, carrying `ref_id` plus
the original values) — the phone inverts the original and applies the
corrected one. Entries whose correction already went out are marked so
the UI can show they've been superseded.

Qt-free and side-effect-light so it stays smoke-testable; all errors
swallow to empty results (a broken history must never crash the widget).
"""

import json
import os
import uuid
from datetime import datetime, timedelta

CONFIG_DIR = os.path.expanduser('~/.config/pc_bubble_widget')
HISTORY_FILE = os.path.join(CONFIG_DIR, 'history.json')
KEEP_DAYS = 14          # history older than this is pruned on write


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat(timespec='seconds')


def _parse_iso(text):
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _load() -> dict:
    """{'days': {date_str: [entries]}} — fresh dict when unreadable."""
    try:
        with open(HISTORY_FILE) as f:
            data = json.load(f)
        days = data.get('days')
        if isinstance(days, dict):
            return {'days': {str(d): [e for e in lst if isinstance(e, dict)]
                             for d, lst in days.items()
                             if isinstance(lst, list)}}
    except (OSError, ValueError):
        pass
    return {'days': {}}


def _save(data: dict) -> bool:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(HISTORY_FILE + '.tmp', 'w') as f:
            json.dump(data, f, indent=1)
        os.replace(HISTORY_FILE + '.tmp', HISTORY_FILE)
        return True
    except OSError:
        return False


def _prune(data: dict):
    """Drops day buckets older than KEEP_DAYS (called on every write)."""
    cutoff = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%d')
    data['days'] = {d: lst for d, lst in data['days'].items() if d >= cutoff}


def record_event(habit, kind, start, end, minutes, event_id=None):
    """
    Appends one queued event. Returns the entry's id (the bridge's event
    id when the write succeeded — the key corrections reference — else a
    local id, with status 'failed' so the UI can flag it).
    """
    entry_id = event_id or 'local-{}'.format(uuid.uuid4().hex[:8])
    now = datetime.now()
    data = _load()
    day = (start or now).strftime('%Y-%m-%d')
    data['days'].setdefault(day, []).append({
        'id': entry_id,
        'habit': habit,
        'kind': kind if kind in ('session', 'tap') else 'tap',
        'start': _iso(start or now),
        'end': _iso(end or start or now),
        'minutes': max(0, int(minutes or 0)),
        'queued_at': _iso(now),
        'status': 'sent' if event_id else 'failed',
    })
    _prune(data)
    _save(data)
    return entry_id


def today_entries():
    """
    Today's entries, MOST RECENT FIRST (by queued_at, then list order —
    the list itself is append-ordered, so the reversal puts the newest
    at the top where quick edits usually target).
    """
    today = datetime.now().strftime('%Y-%m-%d')
    entries = list(_load()['days'].get(today, []))
    entries.sort(key=lambda e: (e.get('queued_at') or '',
                                e.get('start') or ''), reverse=True)
    return entries


def find_entry(entry_id):
    """The entry dict with this id (searched across kept days), or None."""
    for lst in _load()['days'].values():
        for e in lst:
            if e.get('id') == entry_id:
                return e
    return None


def update_entry(entry_id, start, end, minutes, correction='edited'):
    """
    Rewrites one entry's times/minutes locally and marks it corrected.
    Returns the PREVIOUS entry dict (what the phone originally got — the
    correction event's `orig` payload), or None when the id is unknown.
    """
    data = _load()
    for lst in data['days'].values():
        for i, e in enumerate(lst):
            if e.get('id') != entry_id:
                continue
            before = dict(e)
            e['start'] = _iso(start)
            e['end'] = _iso(end)
            e['minutes'] = max(0, int(minutes or 0))
            e['correction'] = correction
            lst[i] = e
            _prune(data)
            _save(data)
            return before
    return None


def remove_entry(entry_id):
    """
    Drops one entry locally (it was a mistake — the phone must forget
    it too, via a session_delete correction). Returns the entry dict as
    it stood (the correction's `orig` payload), or None when unknown.
    """
    data = _load()
    for lst in data['days'].values():
        for i, e in enumerate(lst):
            if e.get('id') == entry_id:
                before = dict(e)
                del lst[i]
                _prune(data)
                _save(data)
                return before
    return None


def entry_times(entry):
    """(start, end) datetimes parsed out of an entry (Nones when absent)."""
    return (_parse_iso(entry.get('start')), _parse_iso(entry.get('end')))


def entry_duration_minutes(entry):
    """Duration in whole minutes from the entry's own start/end."""
    start, end = entry_times(entry)
    if start is None or end is None:
        return int(entry.get('minutes') or 0)
    return max(0, int((end - start).total_seconds() // 60))
