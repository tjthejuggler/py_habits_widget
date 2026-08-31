"""
ai_icon_sync — Pulls AI-generated habit icons from the phone via adb.

The Android app (com.example.tail) stores AI-generated icons as
white-on-transparent PNGs in its internal storage:

    /data/data/com.example.tail/files/ai_icons/ai_<timestamp>.png

and records habit → icon assignments in its DataStore file
(files/datastore/tail_settings.preferences_pb) as `ai_<id>|||<Habit Name>`
entries inside the `habit_icons` preference.

This module mirrors both onto the PC so the grid widget can render them:

  1. sync_ai_icons()          pulls every ai_*.png into icons/ai_icons/
  2. sync_habit_icon_overrides() extracts the icon|||habit pairs from the
                              DataStore protobuf and merges them into the
                              PC settings.json habit_icons map
  3. sync_all()               does both and returns a summary dict

The module is Qt-free and side-effect-light (same style as pc_widget_sync):
every transport error is swallowed and reported via the returned summary,
so a missing phone never crashes the widget.

Requirements: adb on PATH, phone connected (USB or wireless) and the app
installed as a debuggable build (run-as needs that). Override the device
with PY_WIDGET_ADB_SERIAL; disable the whole thing with
PY_WIDGET_AI_ICON_SYNC=0.
"""

import os
import re
import subprocess
from typing import Dict, List, Optional, Tuple

PACKAGE = 'com.example.tail'
REMOTE_ICONS_DIR = 'files/ai_icons'
REMOTE_SETTINGS_PB = 'files/datastore/tail_settings.preferences_pb'

# Local mirror of the phone's AI icons, relative to this file.
LOCAL_AI_ICONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  'icons', 'ai_icons')

ADB_TIMEOUT = 10

# The phone's habit_icons preference is one long string of
# "HabitName\x00icon|||HabitName\x00icon|||..." pairs, where icon is either
# an ai_<timestamp> id, a drawable resource name (e.g. starburst), or a
# "text:<emoji>" emoji icon (multi-byte UTF-8). We match only the habit
# name + \x00 separator and scan the icon bytes manually.
_PAIR_RE = re.compile(rb'([\x20-\x7e]{1,120}?)\x00')


def _enabled() -> bool:
    return os.environ.get('PY_WIDGET_AI_ICON_SYNC', '1') != '0'


def _adb_base() -> List[str]:
    cmd = ['adb']
    serial = os.environ.get('PY_WIDGET_ADB_SERIAL')
    if serial:
        cmd += ['-s', serial]
    return cmd


def _adb_exec_out(remote_args: List[str], timeout: int = ADB_TIMEOUT) -> Optional[bytes]:
    """
    Runs `adb exec-out ...` and returns raw stdout bytes, or None on any
    failure (no adb, no device, timeout, remote error).
    """
    cmd = _adb_base() + ['exec-out'] + remote_args
    try:
        r = subprocess.run(cmd, check=False, capture_output=True, timeout=timeout)
        if r.returncode != 0 or not r.stdout:
            return None
        return r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return None


def _run_as(remote_path_args: List[str], timeout: int = ADB_TIMEOUT) -> Optional[bytes]:
    return _adb_exec_out(['run-as', PACKAGE] + remote_path_args, timeout=timeout)


def list_phone_ai_icons() -> List[str]:
    """Returns the ai_*.png filenames on the phone, [] on any failure."""
    out = _run_as(['ls', REMOTE_ICONS_DIR])
    if out is None:
        return []
    # `run-as ls` may print several filenames per line (columnar output),
    # so split the whole buffer on whitespace.
    names = []
    for token in out.decode('utf-8', 'replace').split():
        if token.startswith('ai_') and token.endswith('.png'):
            names.append(token)
    return names


def sync_ai_icons() -> Tuple[int, int]:
    """
    Pulls every phone AI icon into icons/ai_icons/, skipping files that
    already exist locally with the same size. Returns (pulled, total).
    """
    os.makedirs(LOCAL_AI_ICONS_DIR, exist_ok=True)
    names = list_phone_ai_icons()
    pulled = 0
    for name in names:
        dest = os.path.join(LOCAL_AI_ICONS_DIR, name)
        data = _run_as(['cat', '{}/{}'.format(REMOTE_ICONS_DIR, name)],
                       timeout=30)
        if data is None:
            continue
        # Skip identical files (same size and content prefix check is enough
        # here — icons are immutable once generated).
        if os.path.exists(dest) and os.path.getsize(dest) == len(data):
            continue
        with open(dest, 'wb') as f:
            f.write(data)
        pulled += 1
    return pulled, len(names)


def _drawable_exists_locally(icon_name: str) -> bool:
    """True if a drawable-named icon resolves on the PC (res dir or icons/)."""
    drawable_dir = os.path.expanduser(
        '~/AndroidStudioProjects/tail/app/src/main/res/drawable/')
    if os.path.exists(os.path.join(drawable_dir, icon_name + '.png')):
        return True
    icons_base = os.path.expanduser('~/Projects/py_habits_widget/icons/')
    try:
        for subdir in os.listdir(icons_base):
            if os.path.exists(os.path.join(icons_base, subdir, icon_name + '.png')):
                return True
    except OSError:
        pass
    return False


def pull_habit_icon_overrides() -> Dict[str, str]:
    """
    Extracts the habit → icon mapping from the phone's DataStore.
    Returns {} on any failure. Includes both AI icons (ai_<id>, kept only
    when present in the local mirror — call sync_ai_icons() first) and
    drawable-name overrides (kept only when they resolve locally).
    """
    pb = _run_as(['cat', REMOTE_SETTINGS_PB])
    if pb is None:
        return {}

    # Anchor on the habit_icons key, then walk the value as one contiguous
    # chain of "Habit\x00icon|||" pairs so we never pick up look-alike
    # strings from other preferences elsewhere in the protobuf.
    idx = pb.find(b'habit_icons')
    if idx < 0:
        return {}
    first = _PAIR_RE.search(pb, idx + len(b'habit_icons'))
    if first is None or first.start() - idx > 32:
        return {}  # value not where expected — bail out safely

    overrides: Dict[str, str] = {}
    pos = first.start()
    while True:
        m = _PAIR_RE.match(pb, pos)
        if m is None:
            break
        raw_name = m.group(1)
        if b'|||' in raw_name:
            # External-app-namespaced habit keys, e.g.
            # "com.example.wags|||Anki created" — keep the plain habit name.
            raw_name = raw_name.rsplit(b'|||', 1)[1]
        habit_name = raw_name.decode('utf-8', 'replace').strip()

        # Icon runs from after \x00 to the "|||" separator (or, for the
        # last pair, to the first protobuf footer byte). Emoji "text:"
        # icons are multi-byte UTF-8, so accept any byte >= 0x80 too.
        icon_start = m.end()
        icon_end = icon_start
        limit = min(len(pb), icon_start + 60)
        while icon_end < limit and pb[icon_end] != 0x7c \
                and (0x20 <= pb[icon_end] <= 0x7e or pb[icon_end] >= 0x80):
            icon_end += 1
        icon_name = pb[icon_start:icon_end].decode('utf-8', 'replace').strip()

        if habit_name and icon_name:
            if icon_name.startswith('text:'):
                # Emoji/text icon — rendered directly by the widget.
                overrides[habit_name] = icon_name
            elif icon_name.startswith('ai_'):
                if os.path.exists(os.path.join(LOCAL_AI_ICONS_DIR, icon_name + '.png')):
                    overrides[habit_name] = icon_name
            elif icon_name.isascii() and icon_name.replace('_', '').isalnum() \
                    and _drawable_exists_locally(icon_name):
                overrides[habit_name] = icon_name

        # Advance past "icon|||" — the separator must directly follow the
        # icon, otherwise this was the final pair of the value.
        if pb[icon_end:icon_end + 3] != b'|||':
            break
        pos = icon_end + 3
    return overrides


def sync_habit_icon_overrides() -> Dict[str, str]:
    """
    Merges the phone's AI icon assignments into the PC settings.json
    habit_icons map (existing PC entries are kept; phone entries win only
    for habits whose AI icon is present locally). Returns the merged map,
    or {} when the phone is unreachable.
    """
    # Imported here so the module stays importable outside the app.
    from settings_repository import load_settings, save_habit_icons

    phone_overrides = pull_habit_icon_overrides()
    if not phone_overrides:
        return {}

    settings = load_settings()
    merged = dict(settings.habit_icons or {})
    # Drop stale ai_* entries (e.g. from an earlier buggy sync) and junk
    # names from earlier parser versions so the phone's authoritative
    # mapping fully replaces them.
    merged = {h: i for h, i in merged.items()
              if not i.startswith('ai_') and '|' not in h}
    merged.update(phone_overrides)
    if merged != settings.habit_icons:
        save_habit_icons(merged)
    return merged


def sync_all() -> Dict[str, object]:
    """
    Full sync: pull icons, then merge assignments. Returns a summary:
        {'reachable': bool, 'pulled': int, 'total': int,
         'overrides': {habit: icon_id}}
    """
    if not _enabled():
        return {'reachable': False, 'pulled': 0, 'total': 0, 'overrides': {},
                'disabled': True}
    pulled, total = sync_ai_icons()
    overrides = sync_habit_icon_overrides() if total else {}
    return {'reachable': total > 0, 'pulled': pulled, 'total': total,
            'overrides': overrides}


if __name__ == '__main__':
    print(sync_all())
