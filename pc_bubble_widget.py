#!/usr/bin/env python3
"""
pc_bubble_widget — the PC floating bubble widget for Tail habits.

A small frameless always-on-top circle with the tail icon, draggable
anywhere on screen, with one habit square per habit toggled "PC widget"
in the phone app's edit mode. Clicking a square starts that habit's
timer; clicking again stops it and queues an event (duration + the real
start time) on the local Tail Bridge server — the phone pulls it from
there, applies it and acks. Zero setup: same bridge as Garmin/movies.

Idle squares tuck in around the bubble (overlapping) while the mouse is
away; running timers always stay out at rest radius, and an approaching
mouse spreads the whole ring so every square is easy to click.
Right-clicking a square offers a repeatable "Started 1 min earlier"
action that backdates the running timer, plus "Stop and edit times"
which finalizes the session with user-corrected start/end times.
Every right-click menu action carries an icon (system icon theme,
with the bundled transparent-glass set as fallback).

Lives in the system tray (no taskbar entry). Tray click or menu item
recalls the bubble next to the tray so it can always be found.

Run with the project venv:
  ./py_habits_widget/bin/python pc_bubble_widget.py
"""

import json
import math
import os
import subprocess
import sys
import html
import time
from datetime import datetime, timedelta

# The mouse-avoid (flee/spread) behaviour needs global cursor polling,
# which only works under the xcb platform plugin (XWayland). A bare launch
# on a Wayland session (e.g. the autostart .desktop entry) otherwise comes
# up as a native Wayland client where QCursor.pos() freezes outside our
# windows and _can_poll_cursor is False — no flee. Apply only when nothing
# forced a platform already and XWayland is actually available (DISPLAY set).
if not os.environ.get("QT_QPA_PLATFORM") and os.environ.get("DISPLAY"):
    os.environ["QT_QPA_PLATFORM"] = "xcb"

from PyQt5.QtCore import (Qt, QTimer, QPoint, QPointF, QRect, QRectF,
                          QDateTime, QUrl)
from PyQt5.QtNetwork import QLocalSocket, QLocalServer
from PyQt5.QtGui import (QIcon, QPixmap, QPainter, QColor, QFont, QPen,
                         QFontMetrics, QCursor, QRegion, QDesktopServices)
from PyQt5.QtWidgets import (
    QApplication, QWidget, QSystemTrayIcon, QMenu, QAction, QToolTip,
    QDialog, QDateTimeEdit, QDialogButtonBox, QGridLayout, QLabel,
    QPushButton, QVBoxLayout,
)

from pc_widget_sync import (
    load_config, load_today, append_event, pending_events,
)
from pc_widget_stats import HabitStats, habit_style
from auto_detect import AutoDetectController, open_window_picker
from pc_settings_dialog import PcSettingsDialog
from pc_auto_detect_dialog import PcAutoDetectDialog
import pc_widget_history as widget_history

try:
    from habit_colors import get_habit_icon_path
except ImportError:  # standalone fallback if habit_colors is unavailable
    def get_habit_icon_path(habit_name, custom_overrides=None):
        return None

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TAIL_ICON = os.path.join(SCRIPT_DIR, 'icons', 'tail_icon.png')
STATE_FILE = os.path.expanduser('~/.config/pc_bubble_widget/state.json')
INSTANCE_KEY = 'pc-bubble-widget-singleton'
ICON_SET_DIR = os.path.join(SCRIPT_DIR, 'icons', 'transparentglasshd')


TAIL_DASHBOARD_URL = 'http://localhost:8001/'


def open_tail_dashboard():
    """
    Circle right-click → 'Tail bridge dashboard…'. Module-level seam so
    the smoke test can intercept the URL instead of opening a browser.

    Spawns xdg-open with MOZ_ENABLE_WAYLAND=1 rather than calling
    QDesktopServices directly: the default browser here is a custom
    Firefox build whose X11 startup dies with 'cannot open display'
    when spawned from terminal-launched processes — every step of the
    plain chain reports success while no browser appears. The Wayland
    flag makes firefox hand the URL to the running instance instead
    (harmless for non-Mozilla handlers). QDesktopServices remains as
    the fallback when xdg-open is unavailable.
    """
    env = dict(os.environ, MOZ_ENABLE_WAYLAND='1')
    try:
        subprocess.Popen(
            ['xdg-open', TAIL_DASHBOARD_URL], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        return
    except OSError:
        pass
    QDesktopServices.openUrl(QUrl(TAIL_DASHBOARD_URL))


def menu_icon(png_name, *theme_names):
    """
    Icon for a right-click menu action. Prefers the system icon theme
    (Breeze on KDE — scales crisply and matches the desktop), falling
    back to the bundled transparent-glass icon set so every action
    still gets an icon on themeless setups.
    """
    for theme_name in theme_names:
        icon = QIcon.fromTheme(theme_name)
        if not icon.isNull():
            return icon
    path = os.path.join(ICON_SET_DIR, png_name)
    return QIcon(path) if os.path.exists(path) else QIcon()


def show_tip_text(pos, text, target):
    """
    Tooltip display seam (the smoke test records calls through it).
    QToolTip popups are positioned by the platform itself — on Wayland
    clients may not place their own top-level windows (our hand-rolled
    tooltip kept appearing at its spawn point), but popup tooltips are
    anchored properly, right at the cursor.
    """
    QToolTip.showText(pos, text, target)


def hide_tip_text():
    QToolTip.hideText()

BUBBLE_D = 64          # bubble diameter (px)
SQUARE_D = 46          # habit square size (px)
RUN_GROW = 1.45        # running squares grow 45% — room for ✕/←/✎/A + countdown
SQUARE_D_RUN = int(round(SQUARE_D * RUN_GROW))   # 46 → 67 while running
# running squares carry corner chips (✕ / countdown / ←) that stick a
# little past the body — the widget grows a transparent margin for them
BADGE_OVERHANG = 6     # transparent margin around a running square's body
SQUARE_D_RUN_W = SQUARE_D_RUN + 2 * BADGE_OVERHANG  # widget side, running
BADGE_D = 20           # ✕ / ← chip side (px)
COUNTDOWN_W, COUNTDOWN_H = 26, 20   # countdown chip box
BADGE_STICK = 5        # how far chips stick out past the body corner
BADGE_RADIUS = 6       # chip corner rounding (matches the square body)
RUN_GAP = 10           # extra ring distance for a running square while spread
REST_GAP = 4           # bubble↔square gap at rest — just a sliver
RUN_SLIVER = 4         # circle-rim ↔ running-square gap — just a sliver
REST_R = BUBBLE_D // 2 + REST_GAP + SQUARE_D // 2   # base rest ring (indicator squares)
TUCK_R = BUBBLE_D // 2 + SQUARE_D // 2 - 26         # idle: mostly BEHIND the bubble
SPREAD_PAD = 10        # ring spacing per square when spread out for clicking
CORE_PAD = 18          # margin around the circle for its all-timers chips
BUBBLE_D_MULTI = 80    # circle grows to this while 2+ timers run (chips move to its rim)
CORE_D = BUBBLE_D_MULTI + 2 * CORE_PAD   # center-circle widget side (fits the enlarged circle)
CORE_BADGE_D = 22      # the circle's ✕ / ← chips (act on ALL timers)
DRAG_THRESHOLD = 8     # px before a square press becomes a whole-widget drag
PINCH = 0.38           # black-hole: max squeeze of a tucked square's near edge
PINCH_FADE = 0.45      # black-hole: max transparency of that near edge


def core_bubble_d(n_timers: int) -> int:
    """
    Center-circle diameter: it grows while 2+ timers run so the
    all-timers chips sit out near the rim instead of crowding the
    middle of the circle's face.
    """
    return BUBBLE_D_MULTI if n_timers >= 2 else BUBBLE_D


def run_radius(n_timers: int, angle: float = math.pi / 4) -> float:
    """
    Ring radius for a RUNNING square at ring position `angle`: the
    circle's rim nearly touches the square's NEAREST point — just a
    sliver of gap, never an overlap, at any angle and however many
    timers are going. Squares stay axis-aligned, so near cardinal
    angles the near EDGE faces the circle, but at diagonal angles
    it's the near CORNER — which reaches h·(√2 − 1) closer for the
    same radius — so the orbit widens with the diagonal to keep the
    identical sliver everywhere. The default angle is the 45° worst
    case, which window sizing uses for headroom.
    """
    rim = core_bubble_d(n_timers) / 2
    gap = rim + RUN_SLIVER            # the rim may come this close, no nearer
    h = SQUARE_D_RUN / 2
    u, v = abs(math.cos(angle)), abs(math.sin(angle))
    if u < v:
        u, v = v, u                   # u = radial component, v = along-rim
    # corner regime: both axes clear the body — nearest point is the
    # near corner; solve (R·u − h)² + (R·v − h)² = gap² for R
    r_corner = h * (u + v) + math.sqrt(
        max(0.0, gap * gap - h * h * (2 - (u + v) * (u + v))))
    if r_corner * v > h:
        return r_corner               # diagonal-ish: the corner faces out
    return (gap + h) / u              # cardinal-ish: the near edge faces out


def window_side(spread_r: int) -> int:
    """
    Widget window side for a given spread radius: it must cover the
    worst case the window can see at runtime (it can't resize then —
    Wayland): the spread ring plus a running square's nudge, or a
    running square orbiting the fully-grown circle.
    """
    reach = max(spread_r + RUN_GAP, run_radius(2)) + SQUARE_D_RUN_W // 2
    return 2 * int(math.ceil(reach)) + 8

BG_COLOR = QColor(24, 24, 28, 225)
BORDER_IDLE = QColor(90, 90, 100)
BORDER_RUN = QColor(82, 196, 26)      # green ring while a timer runs
BORDER_SQ_RUN = QColor(82, 196, 26)
DOT_PENDING = QColor(255, 170, 0)     # orange dot: queued, not yet acked
DOT_ACKED = QColor(82, 196, 26)       # green dot: phone confirmed
TEXT_COLOR = QColor(235, 235, 235)
CANCEL_RED = QColor(232, 72, 72)       # ✕ strokes + countdown border
OVERLAY_BG = QColor(12, 12, 14, 235)   # countdown box / ✕ button fill
AUTO_ON = QColor(82, 196, 26)          # A chip: auto-detect armed
AUTO_OFF = QColor(130, 130, 138)       # A chip: auto-detect paused
AUTO_IDLE_ALPHA = 0.7                  # idle A chip: slightly transparent until its timer runs

# Ack-poll cadence: 1 s while events are queued (the phone long-polls the
# bridge, so its ack usually lands ~1 s after the timer stops), 30 s when
# the queue is empty. stop_timer() arms the fast cadence the moment an
# event is queued — waiting for the next idle tick to switch is what made
# the orange "waiting for the phone to sync" dot linger ~30 s after the
# phone had already confirmed.
ACK_POLL_FAST_MS = 1_000
ACK_POLL_IDLE_MS = 30_000

# Auto-detected stops run a VISIBLE countdown on the square: when a
# mapped window loses focus (or the user goes idle for idle_seconds —
# see auto_detect.json), a red-bordered countdown box appears on the
# habit square. Activity in that window again before it reaches zero
# → the SAME session simply continues. Reaching zero → the session is
# finalized retroactively with `idle + countdown` seconds (35 s with
# the 5 s / 30 s defaults) subtracted from its end — the idle gap and
# the countdown itself never happened.


def fmt_elapsed(seconds: int) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return '{}:{:02d}:{:02d}'.format(h, m, s) if h else '{:02d}:{:02d}'.format(m, s)


def square_d(running: bool) -> int:
    """
    Habit square WIDGET side — the body grows 30% while running, plus
    the transparent margin its corner chips stick out into.
    """
    return SQUARE_D_RUN_W if running else SQUARE_D


def _tint_pixmap_white(pm: QPixmap) -> QPixmap:
    """
    Recolours an icon to solid white (Android-app style): keep the
    alpha mask, replace every colour with white.
    """
    if pm.isNull():
        return pm
    tinted = QPixmap(pm.size())
    tinted.fill(Qt.transparent)
    p = QPainter(tinted)
    p.drawPixmap(0, 0, pm)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    p.fillRect(tinted.rect(), QColor(255, 255, 255))
    p.end()
    return tinted


def _badge_box(p: QPainter, rect: QRect, border: QColor):
    """Chip base: rounded dark box with a 1 px coloured border."""
    p.setPen(QPen(border, 1))
    p.setBrush(OVERLAY_BG)
    p.drawRoundedRect(QRectF(rect), BADGE_RADIUS, BADGE_RADIUS)
    p.setBrush(Qt.NoBrush)


def draw_x_badge(p: QPainter, rect: QRect):
    """✕ chip — discards the timer (red, like the menu's cancel)."""
    _badge_box(p, rect, CANCEL_RED)
    pen = QPen(CANCEL_RED, 2)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    m = 6
    p.drawLine(rect.left() + m, rect.top() + m,
               rect.right() - m, rect.bottom() - m)
    p.drawLine(rect.left() + m, rect.bottom() - m,
               rect.right() - m, rect.top() + m)


def draw_back_badge(p: QPainter, rect: QRect):
    """← chip — pulls the timer's start 1 minute further back."""
    _badge_box(p, rect, QColor(130, 130, 140))
    pen = QPen(TEXT_COLOR, 2)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    cy = rect.center().y()
    m, head = 5, 4
    p.drawLine(rect.right() - m, cy, rect.left() + m, cy)
    p.drawLine(rect.left() + m, cy, rect.left() + m + head, cy - head)
    p.drawLine(rect.left() + m, cy, rect.left() + m + head, cy + head)


def draw_edit_badge(p: QPainter, rect: QRect):
    """✎ chip — a classic pencil: shaft, triangular tip, eraser band."""
    _badge_box(p, rect, QColor(130, 130, 140))
    p.save()
    p.translate(QRectF(rect).center())
    p.rotate(-45)          # pencil lies along the diagonal, tip down-left
    shaft = QPen(TEXT_COLOR, 4)
    shaft.setCapStyle(Qt.FlatCap)
    p.setPen(shaft)
    p.drawLine(QPointF(5.0, 0), QPointF(-2.0, 0))     # shaft, eraser right
    tip = QPen(TEXT_COLOR, 2)
    tip.setCapStyle(Qt.RoundCap)
    p.setPen(tip)
    p.drawLine(QPointF(-2.0, -2.0), QPointF(-6.0, 0))  # triangular point
    p.drawLine(QPointF(-2.0, 2.0), QPointF(-6.0, 0))
    band = QPen(OVERLAY_BG, 2)     # eraser band: a gap across the end
    p.setPen(band)
    p.drawLine(QPointF(4.0, -2.2), QPointF(4.0, 2.2))
    p.restore()


def draw_countdown_badge(p: QPainter, rect: QRect, seconds_left):
    """Countdown chip — dark box, red border, the two big digits."""
    _badge_box(p, rect, CANCEL_RED)
    p.setPen(TEXT_COLOR)
    p.setFont(QFont('Sans', 9, QFont.Bold))
    p.drawText(rect, Qt.AlignCenter,
               '{:02d}'.format(max(0, int(seconds_left)) % 100))


def draw_auto_badge(p: QPainter, rect: QRect, on: bool):
    """
    A chip — the middle-right auto toggle on squares with an
    auto-detect mapping. Green A = armed (the window starts AND stops
    the timer); grey struck-through A = paused (the mapping stays, but
    a running timer keeps going when its window loses focus).
    """
    color = AUTO_ON if on else AUTO_OFF
    _badge_box(p, rect, color)
    p.setPen(color)
    p.setFont(QFont('Sans', 9, QFont.Bold))
    p.drawText(rect, Qt.AlignCenter, 'A')
    if not on:
        cy = rect.center().y()
        p.drawLine(rect.left() + 3, cy, rect.right() - 3, cy)


def draw_countdown_all_badge(p: QPainter, rect: QRect):
    """
    The core's # chip — the countdown chip's box and colouring with a
    single # standing for "several idle countdowns pend"; a click
    dismisses every one of them (all sessions keep running).
    """
    _badge_box(p, rect, CANCEL_RED)
    p.setPen(TEXT_COLOR)
    p.setFont(QFont('Sans', 9, QFont.Bold))
    p.drawText(rect, Qt.AlignCenter, '#')


class HabitSquare(QWidget):
    """One habit square: click to start/stop its timer."""

    def __init__(self, habit: dict, parent=None):
        super().__init__(parent)
        self.habit_name = habit['name']
        self.icon_name = habit.get('icon')
        self.minutes_primary = habit.get('minutes_primary', False)
        self.running = False
        self.countdown_left = None   # seconds shown in the idle-countdown box
        self.pending = 0          # queued-but-unacked events for this habit
        self.acked_flash_until = 0.0
        self._angle = 0.0         # ring position in radians (set by the bubble)
        self._radius = float(TUCK_R)  # current ring radius (animated)
        self._press_pos = None    # global press pos while click-vs-drag is pending
        self._x_rect = None       # hit rect of the ✕ chip (set while rendering)
        self._back_rect = None    # hit rect of the ← chip (set while rendering)
        self._countdown_rect = None   # hit rect of the countdown chip
        self._edit_rect = None    # hit rect of the ✎ chip (set while rendering)
        self.auto_on = None       # A-chip state: None/True/False (from the app)
        self._auto_rect = None    # hit rect of the A chip (set while rendering)
        self.setFixedSize(SQUARE_D, SQUARE_D)
        self.setMouseTracking(True)   # hover self-heal needs no-button moves
        self.setCursor(Qt.PointingHandCursor)
        self._icon_src = self._load_icon()   # tinted, unscaled
        self._icon_cache = {}     # (box_w, box_h) → scaled icon (2 sizes max)

    def _apply_size(self):
        """Running squares are 30% larger — room for the ✕ and countdown."""
        d = square_d(self.running)
        if self.width() != d or self.height() != d:
            self.setFixedSize(d, d)

    def set_auto_state(self, on):
        """A-chip state from the app: None (no mapping) / True / False."""
        if on != self.auto_on:
            self.auto_on = on
            self.update()

    def _load_icon(self):
        overrides = {self.habit_name: self.icon_name} if self.icon_name else None
        path = get_habit_icon_path(self.habit_name, overrides)
        if path and os.path.exists(path):
            pm = QPixmap(path)
            if not pm.isNull():
                # cap the source so the cache stays tiny; scaling to
                # the body happens per size in _icon_for()
                if pm.width() > 128 or pm.height() > 128:
                    pm = pm.scaled(128, 128,
                                   Qt.KeepAspectRatio, Qt.SmoothTransformation)
                return _tint_pixmap_white(pm)
        return QPixmap()

    def _icon_for(self, body_d: int):
        """
        The white icon scaled to nearly fill the body — only a slim
        margin, a little more at the bottom while running so the
        elapsed label fits underneath.
        """
        if self._icon_src is None or self._icon_src.isNull():
            return None
        box_w = body_d - 10
        box_h = body_d - (22 if self.running else 14)
        pm = self._icon_cache.get((box_w, box_h))
        if pm is None:
            pm = self._icon_src.scaled(
                box_w, box_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._icon_cache[(box_w, box_h)] = pm
        return pm

    def tooltip_lines(self):
        """
        This square's hover message: habit name, its count for today,
        and — while a dot is showing — what the dot is reporting
        (orange = queued events the phone hasn't picked up yet,
        green = the phone just confirmed).
        """
        win = self.window()
        win.stats.refresh()
        if self.minutes_primary:
            # the raw slot counts SESSIONS — headline the minutes the
            # phone writes to minutes:<habit>, session tally as the
            # detail (mirrors the Android habit screen's
            # "22 minutes, 3 timestamps")
            minutes = win.stats.habit_minutes_today(self.habit_name)
            sessions = win.stats.habit_today(self.habit_name)
            today = ('today: {} min ({} session{})'.format(
                minutes, sessions, '' if sessions == 1 else 's')
                if sessions else 'today: {} min'.format(minutes))
        else:
            today = 'today: {} pts'.format(
                win.stats.habit_today(self.habit_name))
        lines = [self.habit_name, today]
        if time.time() < self.acked_flash_until:
            lines.append('phone confirmed ✓')
        elif self.pending > 0:
            lines.append('{} events waiting for the phone to sync'.format(
                self.pending) if self.pending != 1
                else 'waiting for the phone to sync')
        if self.auto_on is True:
            lines.append('auto ON — window starts/stops (A: pause)')
        elif self.auto_on is False:
            lines.append('auto paused — timer is manual (A: arm)')
        return lines

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            if (self._auto_rect is not None
                    and self._auto_rect.contains(e.pos())):
                # the A chip (middle-right, mapped habits only): pause /
                # arm auto for this habit — must NOT fall through to the
                # center click that toggles the timer
                win = self.window()
                win._hide_tooltip()  # type: ignore[attr-defined]
                win.toggle_auto(self.habit_name)  # type: ignore[attr-defined]
                return
            if self.running:
                win = self.window()
                if (self._countdown_rect is not None
                        and self._countdown_rect.contains(e.pos())):
                    # the countdown chip: dismiss the pending auto-stop
                    # and keep the session running ("I'm still on it —
                    # more time"); must NOT fall through to the
                    # center-click stop that syncs the phone
                    win._hide_tooltip()  # type: ignore[attr-defined]
                    win.cancel_pending_stop(self.habit_name)  # type: ignore[attr-defined]
                    FlashLabel('{} — countdown off, timer continues'.format(
                        self.habit_name), win)
                    return
                if (self._x_rect is not None
                        and self._x_rect.contains(e.pos())):
                    # the ✕ chip: discard the timer outright — same as
                    # the right-click menu's "Cancel timer (discard)"
                    win._hide_tooltip()  # type: ignore[attr-defined]
                    win.cancel_timer(self.habit_name)  # type: ignore[attr-defined]
                    return
                if (self._back_rect is not None
                        and self._back_rect.contains(e.pos())):
                    # the ← chip: pull the start 1 min back — same as
                    # the right-click menu's backdate option
                    win._hide_tooltip()  # type: ignore[attr-defined]
                    win.backdate_timer(self.habit_name, 1)  # type: ignore[attr-defined]
                    return
                if (self._edit_rect is not None
                        and self._edit_rect.contains(e.pos())):
                    # the ✎ chip: stop the timer and edit its times —
                    # same as the right-click menu's "Stop and edit"
                    win._hide_tooltip()  # type: ignore[attr-defined]
                    win.stop_and_edit(self.habit_name)  # type: ignore[attr-defined]
                    return
            # click-vs-drag: don't toggle yet — a drag may take over
            self._press_pos = e.globalPos()
        elif e.button() == Qt.RightButton:
            win = self.window()
            win._hide_tooltip()  # type: ignore[attr-defined]
            win.open_square_menu(self, e.globalPos())  # type: ignore[attr-defined]

    def mouseMoveEvent(self, e):
        win = self.window()
        if win._drag_offset is not None:      # manual drag in progress
            win.move(e.globalPos() - win._drag_offset)
            win._save_state_throttled()
            return
        if (self._press_pos is not None and
                (e.globalPos() - self._press_pos).manhattanLength()
                > DRAG_THRESHOLD):
            self._press_pos = None            # consumed — a drag, not a click
            win.begin_widget_drag()  # type: ignore[attr-defined]
            return
        if not e.buttons() and self not in win._hover_set:
            # Wayland self-heal: after a compositor drag Qt may believe
            # the pointer never left, so no Enter ever fires — motion
            # over the square is proof enough of presence.
            win._hover_entered(self)
            win.request_tooltip(self)

    def mouseReleaseEvent(self, e):
        win = self.window()
        if win._drag_offset is not None:      # manual drag ends here too
            win._drag_offset = None
            win._save_state()
            return
        if e.button() == Qt.LeftButton and self._press_pos is not None:
            self._press_pos = None
            win.on_square_clicked(self)  # type: ignore[attr-defined]

    def enterEvent(self, _):
        win = self.window()
        win._hover_entered(self)  # type: ignore[attr-defined]
        win.request_tooltip(self)  # type: ignore[attr-defined]

    def leaveEvent(self, _):
        self.window()._hover_left(self)  # type: ignore[attr-defined]

    # ── habit style (Android-matched) ───────────────────────────────────

    def _today_style(self):
        """
        This square's colours for its EFFECTIVE points today (raw count,
        or minutes/divider for minutes-primary habits — what the phone
        shows) through the same ladder the phone's habit buttons use
        (pc_widget_stats.habit_style, mirroring HabitColors.kt
        getHabitStyle).
        """
        win = self.window()
        win.stats.refresh()
        return habit_style(win.stats.habit_effective(self.habit_name))

    # ── black-hole collapse ─────────────────────────────────────────────

    def _tuck_progress(self) -> float:
        """0 at rest/spread … 1 fully tucked — drives the pinch warp."""
        span = REST_R - TUCK_R
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (REST_R - self._radius) / span))

    def _render_body(self) -> QPixmap:
        """
        The square's normal look rendered offscreen — rounded rect in the
        habit's phone-matched tier colour, icon, dots, timer, and while
        running the ✕ / ← chips + idle-countdown box sticking slightly
        out past the body's corners — so the black-hole warp can distort
        all of it.
        """
        d = self.width()            # running squares are the larger widgets
        pm = QPixmap(d, d)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        bg_hex, border_hex, outer_hex, inner_hex = self._today_style()
        bg = QColor(bg_hex)
        bg.setAlpha(235)   # let the dark widget bleed through just slightly
        on_glass = QColor(bg_hex).lightness() > 128   # glass bg → dark text
        fg = QColor(20, 20, 24) if on_glass else TEXT_COLOR

        # the body: inset by the chip margin while running so the corner
        # chips can stick out beyond it
        bx = BADGE_OVERHANG if self.running else 1
        bd = d - 2 * bx
        r = 12.0
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(bx, bx, bd, bd, r, r)
        p.setBrush(Qt.NoBrush)
        if self.running:
            p.setPen(QPen(BORDER_SQ_RUN, 2))
            p.drawRoundedRect(bx, bx, bd, bd, r, r)
        elif inner_hex:
            # phone phase 4: double vivid border with a thin black gap
            p.setPen(QPen(QColor(outer_hex), 1))
            p.drawRoundedRect(QRectF(bx - 0.5, bx - 0.5, bd + 1, bd + 1), r, r)
            p.setPen(QPen(Qt.black, 1))
            p.drawRoundedRect(QRectF(bx + 1.5, bx + 1.5, bd - 3, bd - 3),
                              r - 2, r - 2)
            p.setPen(QPen(QColor(inner_hex), 1))
            p.drawRoundedRect(QRectF(bx + 3.5, bx + 3.5, bd - 7, bd - 7),
                              r - 4, r - 4)
        else:
            p.setPen(QPen(QColor(border_hex) if border_hex else BORDER_IDLE,
                          2 if border_hex else 1))
            p.drawRoundedRect(bx, bx, bd, bd, r, r)

        icon = self._icon_for(bd)
        if icon is not None:
            p.drawPixmap(bx + bd // 2 - icon.width() // 2,
                         bx + bd // 2 - icon.height() // 2
                         - (4 if self.running else 3),
                         icon)
        else:
            p.setPen(fg)
            p.setFont(QFont('Sans', 14 + (4 if self.running else 0),
                            QFont.Bold))
            initial = self.habit_name[:1].upper()
            p.drawText(QRect(bx, bx, bd, bd).adjusted(0, -4, 0, -4),
                       Qt.AlignCenter, initial)

        if self.running:
            secs = self.window().elapsed_for(self.habit_name)  # type: ignore[attr-defined]
            p.setPen(fg)
            p.setFont(QFont('Sans', 7, QFont.Bold))
            p.drawText(QRect(bx, bx + bd - 16, bd, 14),
                       Qt.AlignCenter, fmt_elapsed(secs))

        # idle countdown: rounded chip, red border, two digits — stuck
        # slightly out past the body's top-left corner; clickable —
        # a click dismisses the countdown and keeps the session alive
        self._countdown_rect = None
        if self.countdown_left is not None:
            cr = QRect(bx - BADGE_STICK, bx - BADGE_STICK,
                       COUNTDOWN_W, COUNTDOWN_H)
            self._countdown_rect = cr
            draw_countdown_badge(p, cr, self.countdown_left)

        # ✕ (top-right) discards the timer; ← (bottom-left) pulls its
        # start 1 min back; ✎ (bottom-right) stops it for editing —
        # all running-only, sticking out past the corners likewise
        self._x_rect = None
        self._back_rect = None
        self._edit_rect = None
        if self.running:
            xr = QRect(bx + bd - BADGE_D + BADGE_STICK, bx - BADGE_STICK,
                       BADGE_D, BADGE_D)
            self._x_rect = xr
            draw_x_badge(p, xr)
            br = QRect(bx - BADGE_STICK, bx + bd - BADGE_D + BADGE_STICK,
                       BADGE_D, BADGE_D)
            self._back_rect = br
            draw_back_badge(p, br)
            er = QRect(bx + bd - BADGE_D + BADGE_STICK,
                       bx + bd - BADGE_D + BADGE_STICK,
                       BADGE_D, BADGE_D)
            self._edit_rect = er
            draw_edit_badge(p, er)

        # A chip (middle-right): mapped habits only — pause/arm the
        # auto-detect without touching the mapping. BADGE_D-sized like
        # the corner ornaments; while running it shares their exact x
        # (sticking out past the right edge) and sits vertically
        # centered between the ✕ (top-right) and ✎ (bottom-right).
        # Idle squares park it flush on the body's outer rim and paint
        # it slightly transparent — it recedes until its timer runs.
        # Drawn on idle AND running squares alike: a manual session can
        # be armed before entering the program, an auto session paused
        # to outlive it
        self._auto_rect = None
        if self.auto_on is not None:
            ax = (bx + bd - BADGE_D + BADGE_STICK) if self.running \
                else (d - BADGE_D)
            ar = QRect(ax, bx + bd // 2 - BADGE_D // 2, BADGE_D, BADGE_D)
            self._auto_rect = ar
            if not self.running:
                p.setOpacity(AUTO_IDLE_ALPHA)
            draw_auto_badge(p, ar, self.auto_on)
            if not self.running:
                p.setOpacity(1.0)

        # sync dot: inside the body's top-right, clear of the ✕ chip
        dot_x = (bx + bd - 26) if self.running else (d - 12)
        dot_y = (bx + 4) if self.running else 5
        if self.pending > 0:
            p.setPen(Qt.NoPen)
            p.setBrush(DOT_PENDING)
            p.drawEllipse(dot_x, dot_y, 8, 8)
        elif time.time() < self.acked_flash_until:
            p.setPen(Qt.NoPen)
            p.setBrush(DOT_ACKED)
            p.drawEllipse(dot_x, dot_y, 8, 8)
        p.end()
        return pm

    def paintEvent(self, _):
        pm = self._render_body()
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        t = self._tuck_progress()
        if t <= 0.02:
            p.drawPixmap(0, 0, pm)
            p.end()
            return
        # black-hole collapse: thin strips perpendicular to the radial
        # axis, each squeezed toward the radial axis line and faded near
        # the center. Strips stay axis-aligned (orientation picked by the
        # dominant radial component) so the content — icon included —
        # never rotates; only the squeeze direction follows the ring.
        ux, uy = math.cos(self._angle), -math.sin(self._angle)
        vertical = abs(ux) >= abs(uy)   # radial mostly horizontal → columns
        d = self.width()
        n = 16
        w = d / n
        for i in range(n):
            c = (i + 0.5) * w           # strip centre along the axis
            outward = ux if vertical else uy
            f = (c / d) if outward > 0 else 1 - (c / d)
            s = 1.0 - PINCH * t * (1.0 - f)
            p.setOpacity(1.0 - PINCH_FADE * t * (1.0 - f))
            if vertical:
                p.drawPixmap(
                    QRectF(c - w / 2, d * (1 - s) / 2,
                           w, d * s),
                    pm, QRectF(c - w / 2, 0, w, d))
            else:
                p.drawPixmap(
                    QRectF(d * (1 - s) / 2, c - w / 2,
                           d * s, w),
                    pm, QRectF(0, c - w / 2, d, w))
        p.setOpacity(1.0)
        p.end()


class BubbleWidget(QWidget):
    """Frameless container: tail bubble in the middle, habit squares around."""

    def __init__(self):
        super().__init__(None,
                         Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.Tool | Qt.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowIcon(QIcon(TAIL_ICON))  # tail icon if a DE shows a taskbar entry
        self.setWindowTitle('Tail PC Widget')

        self.squares = []                 # type: list
        self.timers = {}                  # habit name -> datetime (start)
        self.pending_by_habit = {}        # habit name -> queued count
        # offline backlog: True while history.json holds events whose
        # bridge write failed (this session or a previous one) — the
        # ack poll flushes them once the bridge answers again
        self._replay_pending = bool(widget_history.failed_entries())
        # habit -> {stopped_at, deadline, deduct}: the visible idle
        # countdown state (deadline drives the box, deduct the retroactive
        # end-time correction when it fires)
        self.pending_auto_stops = {}
        self._grace_timers = {}           # habit -> single-shot countdown QTimer
        self.auto_note_toggle = None      # set by PcBubbleApp (auto-detect)
        self.auto_toggle = None           # A chip -> PcBubbleApp.toggle_auto_detect
        self.auto_state_provider = None   # habit -> None/True/False (A chip)
        self.auto_toggle_all = None       # core A chip -> PcBubbleApp.toggle_auto_all
        self._drag_offset = None          # type: QPoint | None
        self._input_mask = QRegion()      # last applied input mask (see below)
        self._pending_core_action = None  # circle/chip click awaiting release
        self._core_press = None           # global press pos while it pends
        self._config_sig = None          # (name, icon, minutes_primary) tuple
        self._spread_r = REST_R           # spread ring radius (per habit count)
        self._near = False                # mouse inside the approach zone?
        self.window_d = window_side(REST_R)
        self.setFixedSize(self.window_d, self.window_d)
        # the center circle as a child widget: painted ABOVE the squares
        # so tucked ones collapse behind it (black-hole). Transparent for
        # mouse events — clicks/drags/hover pass through to the container
        # exactly as when the container painted the circle itself.
        self.core = BubbleCore(self)

        # today/week/month numbers for the tooltips, from the
        # Syncthing-synced habitsdb (mtime-cached, re-read on mtime change)
        self.stats = HabitStats()

        # ~60 Hz layout easing: squares glide between tucked/rest/spread radii
        # (created early — rebuild_squares kicks the animation)
        self.anim_timer = QTimer(self)
        self.anim_timer.setInterval(16)
        self.anim_timer.timeout.connect(self._anim_step)

        # proximity: Enter/Leave events (Wayland-safe) drive the spread;
        # cursor polling only augments it on X11. Wayland clients cannot
        # query the global cursor — QCursor.pos() freezes at the last
        # in-window position once the pointer leaves our windows, so pure
        # polling would spread the ring once and never contract it again.
        self._hover_set = set()      # widgets currently under the pointer
        self._pin_spread = False     # context menu open → keep the ring out
        self._can_poll_cursor = QApplication.platformName() == 'xcb'
        self._leave_timer = QTimer(self)  # debounce Leave→Enter (child↔parent)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(120)
        self._leave_timer.timeout.connect(lambda: self._set_near(False))

        # Wayland presence watchdog: QCursor.pos() only updates while the
        # pointer is over one of our windows. A reading frozen for a while
        # that no longer lies inside the window means a Leave went missing
        # (typically after a compositor drag grabbed the pointer) — the
        # stale hover is dropped so the ring can contract again.
        self.setMouseTracking(True)     # no-button moves feed the self-heal
        self._last_cursor = QCursor.pos()
        self._cursor_still_since = time.monotonic()
        self._cursor_frozen = False     # poll stale >1 s (Wayland pointer
                                        # over native windows) — see
                                        # _check_proximity

        # custom per-widget tooltips: QToolTip popups (platform-placed,
        # Wayland-safe) driven by our own enter/leave tracking so each
        # square reliably gets its own message even while the ring
        # animates under a stationary cursor
        self._tip_target = None
        self._tip_timer = QTimer(self)
        self._tip_timer.setSingleShot(True)
        self._tip_timer.setInterval(600)
        self._tip_timer.timeout.connect(self._show_tooltip)

        self.hover_timer = QTimer(self)
        self.hover_timer.setInterval(40)
        self.hover_timer.timeout.connect(self._check_proximity)
        self.hover_timer.start()

        # flee-glide: approached from the outer side (below a bottom-half
        # bubble / above a top-half one) → glide to the opposite half
        # instead of expanding. Eased window moves, never a teleport.
        self._glide_target_y = None   # None = not gliding
        self.glide_timer = QTimer(self)
        self.glide_timer.setInterval(16)
        self.glide_timer.timeout.connect(self._glide_step)
        self._engaged = False         # expanded once → no flee until mouse leaves

        self._load_state()
        self._apply_config(load_config())

        # 1 Hz tick: elapsed labels + running ring
        self.tick_timer = QTimer(self)
        self.tick_timer.timeout.connect(self._on_tick)
        self.tick_timer.start(1000)

        # config poll (phone may toggle habits at any time)
        self.cfg_timer = QTimer(self)
        self.cfg_timer.timeout.connect(self._poll_config)
        self.cfg_timer.start(20_000)

        # ack poll (phone confirms applied events)
        self.ack_timer = QTimer(self)
        self.ack_timer.timeout.connect(self._poll_acks)
        self.ack_timer.start(ACK_POLL_IDLE_MS)
        self._poll_acks()

    # ── geometry helpers ────────────────────────────────────────────────

    def _center(self) -> QPoint:
        return QPoint(self.window_d // 2, self.window_d // 2)

    # ── squares / config ────────────────────────────────────────────────

    def rebuild_squares(self, habits):
        self._hide_tooltip()
        for sq in self.squares:
            self._hover_set.discard(sq)
            sq.deleteLater()
        self.squares = []
        n = len(habits)
        # spread radius: enough ring circumference for every square to get
        # its own non-overlapping clickable slot (sized for RUNNING
        # squares — they are the big ones); the window grows to match
        self._spread_r = (max(REST_R, int(math.ceil(
            n * (SQUARE_D_RUN_W + SPREAD_PAD) / (2 * math.pi)))) if n else REST_R)
        new_d = window_side(self._spread_r)
        if new_d != self.window_d:
            self.window_d = new_d
            self.setFixedSize(new_d, new_d)
        for i, habit in enumerate(habits):
            sq = HabitSquare(habit, self)
            sq._angle = math.radians(90 - i * 360.0 / n) if n else 0.0
            sq.running = habit['name'] in self.timers  # restore persisted timers
            sq._apply_size()           # running squares start out 30% larger
            sq._radius = self._target_radius(sq)
            self._place_square(sq)
            sq.show()
            self.squares.append(sq)
        self._raise_running()
        # drop timers for habits that lost their square
        gone = set(self.timers) - {h['name'] for h in habits}
        for name in gone:
            del self.timers[name]
        self._apply_pending_badges()
        self.refresh_auto_states()   # A chips follow the app's controller
        self._place_core()
        self._kick_anim()  # glide out if the mouse is already near
        self._update_input_mask()   # new squares/window side → reshape at once
        self.update()

    def _apply_config(self, habits):
        """Rebuilds the squares when the phone-pushed config actually
        changed. habits=None (bridge unreachable) keeps the current set."""
        if habits is None:
            return
        # effective-points inputs first: a divider change alone must not
        # rebuild the squares, but must recompute the point colours
        self.stats.set_point_config(habits)
        sig = tuple((h['name'], h['icon'], h['minutes_primary']) for h in habits)
        if sig == self._config_sig:
            return
        self._config_sig = sig
        self.rebuild_squares(habits)

    def _poll_config(self):
        self._apply_config(load_config())
        self._poll_today()

    def _poll_today(self):
        """
        Pulls the phone's bridge-pushed snapshot of today's values — the
        squares' tier colours and today's tooltip numbers. None (bridge
        unreachable) keeps the last snapshot.
        """
        self.stats.set_today_snapshot(load_today())
        for sq in self.squares:
            sq.update()
        self.update()

    # ── ring layout: tuck / rest / spread ───────────────────────────────

    def _target_radius(self, sq: HabitSquare) -> float:
        """
        Idle squares tuck in close to the bubble (overlapping) while the
        mouse is away; squares with ANY indicator — a running timer, a
        queued-events dot or the green just-acked flash — always stay
        out at rest radius so they stay prominent, and an approaching
        mouse spreads the whole ring out so every square is easy to click.
        """
        if sq.running:
            # a running square tracks the circle — which grows once 2+
            # timers run — sitting just clear of its rim AT ITS OWN RING
            # ANGLE: at diagonal angles an axis-aligned square faces the
            # circle with a CORNER, so it needs a wider orbit to keep
            # the same sliver of gap (never an overlap); hovered or
            # not, a running square never tucks back under the rim
            r = run_radius(len(self.timers), sq._angle)
            if self._near:
                # spread for clicking, but never closer than the rim
                return max(float(self._spread_r) + RUN_GAP, r)
            return r
        if self._near:
            return float(self._spread_r)
        has_indicator = (sq.pending > 0
                         or time.time() < sq.acked_flash_until)
        return float(REST_R if has_indicator else TUCK_R)

    def _place_square(self, sq: HabitSquare):
        c = self._center()
        x = c.x() + sq._radius * math.cos(sq._angle)
        y = c.y() - sq._radius * math.sin(sq._angle)
        half = sq.width() // 2            # running squares are larger
        sq.move(int(round(x)) - half,
                int(round(y)) - half)

    def _apply_layout_now(self):
        """Snaps every square onto its target radius (no animation)."""
        for sq in self.squares:
            sq._radius = self._target_radius(sq)
            self._place_square(sq)
        self._raise_running()
        self._update_input_mask()

    def _raise_running(self):
        """
        Running squares stack above tucked idle ones — and the center
        circle stays on top of everything so idle squares collapse
        behind it.
        """
        for sq in self.squares:
            if sq.running:
                sq.raise_()
        self.core.raise_()

    def _kick_anim(self):
        if not self.anim_timer.isActive():
            self.anim_timer.start()

    def _anim_step(self):
        """Exponential ease toward each square's target radius (~60 Hz)."""
        moving = False
        for sq in self.squares:
            target = self._target_radius(sq)
            if abs(sq._radius - target) > 0.5:
                sq._radius += (target - sq._radius) * 0.28
                moving = True
            else:
                sq._radius = target
            self._place_square(sq)
            sq.update()   # repaint even when the rounded position is unchanged
        if moving:
            self._raise_running()
        else:
            self.anim_timer.stop()
        self._update_input_mask()   # the mask follows the gliding squares

    def _hover_entered(self, w):
        """Pointer entered the container or a square → spread immediately."""
        self._hover_set.add(w)
        if self._leave_timer.isActive():
            self._leave_timer.stop()
        # Wayland-safe outer-side check: cursor pos is valid while over us
        if self._maybe_flee(QCursor.pos()):
            return          # fleeing: no spread while it glides away
        self._cancel_glide()
        self._set_near(True)

    def _hover_left(self, w):
        """
        Pointer left one of our widgets. Qt fires Leave on the container
        when the cursor moves onto a child square (and vice versa), so the
        contraction is debounced: only when nothing is hovered anymore does
        a short timer pull the ring back in (cancelled by any new Enter).
        """
        if self._tip_target is w:
            self._hide_tooltip()
        self._hover_set.discard(w)
        if self._hover_set or self._pin_spread:
            return
        if not self._can_poll_cursor:
            self._leave_timer.start()
        # X11: the cursor poll below owns the exit decision (hysteresis)

    def _set_near(self, near: bool):
        self._engaged = self._engaged or near
        if not near:
            self._engaged = False   # mouse fully left → flee re-armed
        if near and self._glide_target_y is not None:
            return          # fleeing: no expand while it glides away
        if near != self._near:
            self._near = near
            self._kick_anim()

    def _check_proximity(self):
        """
        Keeps the ring spread while the pointer is anywhere over the widget
        (or a context menu is open). The global cursor is polled to spread
        BEFORE the pointer enters the window and to notice the mouse had
        come near and then left.

        Wayland caveat: on this XWayland session QCursor.pos() only updates
        while the pointer is over an XWayland surface; over native Wayland
        windows it returns a FROZEN coordinate. A frozen reading therefore
        can never mean "the mouse is near" — it is treated as "mouse is
        gone": the ring contracts (unless a real hover/Enter is still held
        via _hover_set) and fleeing is suppressed until the reading moves
        again.
        """
        if not self.isVisible():
            self._hover_set.clear()
            self._hide_tooltip()
            self._set_near(False)
            return
        pos = QCursor.pos()
        if pos != self._last_cursor:
            self._last_cursor = pos
            self._cursor_still_since = time.monotonic()
            self._cursor_frozen = False
        elif not self._cursor_frozen:
            self._cursor_frozen = \
                time.monotonic() - self._cursor_still_since > 1.0
        if (self._hover_set and not self._pin_spread
                and time.monotonic() - self._cursor_still_since > 3.0
                and not self.rect().contains(self.mapFromGlobal(pos))):
            self._hover_set.clear()      # stale hover (lost Leave) — drop it
            self._hide_tooltip()
            self._set_near(False)
        if self._can_poll_cursor and not self._pin_spread and self._hover_set:
            # Truth check: a missed Leave (window glided away under the
            # cursor, input mask reshaped, …) would pin the ring open
            # forever — drop the hover when the reading is frozen AND the
            # frozen point lies outside our window (pointer must have moved
            # on to a native Wayland surface), or when it is clearly far.
            # A frozen point INSIDE the rect is just a mouse resting
            # motionless on the widget — keep that hover.
            inside = self.rect().contains(self.mapFromGlobal(pos))
            c0 = self.mapToGlobal(self._center())
            d0 = math.hypot(pos.x() - c0.x(), pos.y() - c0.y())
            if ((self._cursor_frozen and not inside)
                    or d0 > TUCK_R + SQUARE_D + 20):
                self._hover_set.clear()  # stale hover — recollapse
                self._hide_tooltip()
                self._set_near(False)
        if self._pin_spread or self._hover_set:
            self._set_near(True)
            return
        c = self.mapToGlobal(self._center())
        d = math.hypot(pos.x() - c.x(), pos.y() - c.y())
        if self._cursor_frozen:
            # Frozen poll = pointer over a native Wayland window = NOT near
            # us. Contract (unless held open by a genuine hover above) and
            # never flee on a stale coordinate.
            self._set_near(False)
            return
        if self._maybe_flee(pos):
            return          # outer-side approach: glide away, no expand
        # Hysteresis with BOTH radii sized to the tucked bubble: expand
        # when the cursor comes within ~the cluster's edge, contract as
        # soon as it drifts a little past that. (Previously the zone was
        # spread_r-sized — enormous on HiDPI — so a mouse parked well
        # clear of the tiny bubble still held it open.)
        enter_r = TUCK_R + SQUARE_D + 6    # ≈ the tucked cluster's edge
        exit_r = enter_r + 14              # > enter: no flicker at the rim
        self._set_near(d <= (exit_r if self._near else enter_r))

    # ── flee-glide: ushered away by the approaching mouse ───────────────

    def _maybe_flee(self, pos) -> bool:
        """
        True (and a glide started) when the cursor `pos` (global) is near
        AND approaches from the outer side: a bubble in the lower half
        pushed from below glides up; one in the upper half pushed from
        above glides down. Ends about an inch from the screen edge. Any
        other approach direction returns False → normal expand behaviour.
        """
        if self._engaged:
            return False    # already expanded for this visit: no fleeing
        screen = QApplication.primaryScreen().availableGeometry()
        c = self.mapToGlobal(self._center())
        d = math.hypot(pos.x() - c.x(), pos.y() - c.y())
        if d > TUCK_R + SQUARE_D + 20:           # not near → nothing to do
            return False
        mid_y = screen.top() + screen.height() / 2
        inch = int(round(QApplication.primaryScreen().logicalDotsPerInch()))
        inch = max(72, min(inch, 192))           # sane DPI range
        if c.y() > mid_y and pos.y() > c.y():    # lower half, from below
            target_y = screen.top() + inch
        elif c.y() < mid_y and pos.y() < c.y():  # upper half, from above
            target_y = (screen.bottom() - self.window_d + 1) - inch
        else:
            return False
        target_y = max(screen.top(),
                       min(target_y, screen.bottom() - self.window_d + 1))
        if self._glide_target_y == target_y:
            self.glide_timer.start()             # already fleeing: keep going
        else:
            self._glide_target_y = target_y
            self.glide_timer.start()
            self._set_near(False)                # contract while fleeing
        return True

    def _glide_step(self):
        """Eases the window toward the flee target (~60 Hz), then stops."""
        if self._glide_target_y is None:
            self.glide_timer.stop()
            return
        dy = self._glide_target_y - self.y()
        if abs(dy) <= 1:
            self.move(self.x(), self._glide_target_y)
            self._glide_target_y = None
            self.glide_timer.stop()
            self._save_state_throttled()
            self._check_proximity()
            return
        step = int(round(dy * 0.22))
        if step == 0:
            step = 1 if dy > 0 else -1   # ease tail: always ≥1 px, no stall
        self.move(self.x(), self.y() + step)
        self._save_state_throttled()

    def _cancel_glide(self):
        """A deliberate hover (inner-side approach) snaps out of a flee."""
        if self._glide_target_y is not None:
            self._glide_target_y = None
            self.glide_timer.stop()

    # ── interaction ─────────────────────────────────────────────────────

    def on_square_clicked(self, sq: HabitSquare):
        self._hide_tooltip()
        name = sq.habit_name
        if name not in self.timers:
            self.start_timer(name)
        else:
            self.stop_timer(name)
        if self.auto_note_toggle is not None:
            self.auto_note_toggle(name, name in self.timers)

    def toggle_auto(self, habit_name: str):
        """The square's A chip: pause/arm this habit's auto-detect."""
        if self.auto_toggle is not None:
            self.auto_toggle(habit_name)

    def refresh_auto_states(self):
        """Push every square's A-chip state from the app's controller."""
        if self.auto_state_provider is None:
            return
        for sq in self.squares:
            sq.set_auto_state(self.auto_state_provider(sq.habit_name))
        self.core.update()   # the core's A chip colour follows suit

    def toggle_auto_all(self):
        """The core's A chip: arm/pause auto for every running mapped habit."""
        if self.auto_toggle_all is not None:
            self.auto_toggle_all()

    def cancel_all_pending_stops(self):
        """
        The core's # chip: dismiss every pending auto-stop countdown at
        once — all those sessions keep running ("I'm still on it").
        """
        names = list(self.pending_auto_stops)
        for habit_name in names:
            self._cancel_pending_stop(habit_name)
        if names:
            self._save_state()
            FlashLabel('# countdowns off — {} timers continue'.format(
                len(names)), self)
        self.core.update()

    def start_timer(self, habit_name: str) -> bool:
        """Starts a habit's timer (manual click or auto-detect)."""
        if habit_name in self.timers:
            return False
        self.timers[habit_name] = datetime.now()
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.running = True
                sq._apply_size()          # 30% larger while running
                self._place_square(sq)
        self._raise_running()
        self._kick_anim()
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.update()
        self.update()
        self.core.update()   # the circle's border/chips react at once
        self._save_state()
        return True

    def stop_timer(self, habit_name: str, end=None, start=None):
        """
        Stops a habit's timer, queues the event on the bridge and
        flashes the confirmation. No-op when no timer is running.
        `end` overrides the finish time — auto-detect finalizes
        retroactively at the moment window activity stopped, after
        its grace period lapsed. `start` overrides the session start
        (right-click "Stop and edit": the timer began at the wrong
        time); minutes are recomputed from the corrected times.
        """
        self._cancel_pending_stop(habit_name)
        begun = self.timers.pop(habit_name, None)
        if begun is None:
            return
        if start is not None:
            begun = start
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.running = False
                sq._apply_size()          # back to the idle size
                self._place_square(sq)
        # Snap, don't glide: the core circle's diameter is painted live
        # from the timer count (it shrinks instantly), so an eased ring
        # would leave the squares stranded at the old big rim for a few
        # hundred ms — very visible on auto-stop countdowns, which fire
        # while the mouse is away (no spread ring to hide the jump).
        self._apply_layout_now()
        finish = end or datetime.now()
        elapsed = (finish - begun).total_seconds()
        minutes = int(elapsed // 60)
        kind = 'session' if minutes > 0 else 'tap'
        event_id = append_event(habit_name, kind=kind, start=begun,
                                minutes=minutes, end=finish)
        # local log for the right-click "Today's history" editor — the
        # bridge prunes events once the phone acks them, so this file is
        # the only place the day's full list lives. When the bridge is
        # down the entry lands here as status "failed": the offline
        # backlog that _poll_acks replays once the bridge is back.
        widget_history.record_event(habit_name, kind, begun, finish,
                                    minutes, event_id=event_id)
        if not event_id:
            self._replay_pending = True
        if event_id:
            self.pending_by_habit[habit_name] = \
                self.pending_by_habit.get(habit_name, 0) + 1
            # Arm the fast ack poll NOW. The phone long-polls the bridge
            # and typically acks within ~1 s; on the idle cadence the
            # widget wouldn't look again for up to 30 s, leaving the
            # orange "waiting for the phone to sync" dot up long after
            # the phone had actually applied the event. start() also
            # restarts the countdown from zero.
            self.ack_timer.start(ACK_POLL_FAST_MS)
        self._apply_pending_badges()
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.update()
        self.update()
        self.core.update()   # the circle's border/chips react at once
        self._save_state()
        self.window().show_flash(
            habit_name, minutes if kind == 'session' else 0,
            event_id is not None)

    def cancel_timer(self, habit_name: str, flash: bool = True):
        """
        Discards a running timer outright: nothing is queued on the
        bridge, nothing reaches the phone, no event is recorded —
        the session is forgotten as if it never ran.
        """
        self._cancel_pending_stop(habit_name)
        if self.timers.pop(habit_name, None) is None:
            return
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.running = False
                sq._apply_size()          # back to the idle size
                self._place_square(sq)
        self._apply_layout_now()   # same snap-as-the-circle rule as stop_timer
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.update()
        self.update()
        self.core.update()   # the circle's border/chips react at once
        self._save_state()
        if flash:
            FlashLabel('{} ✖ timer discarded'.format(habit_name), self)
        if self.auto_note_toggle is not None:
            # a mapped habit must not be instantly auto-restarted by
            # the still-focused window — same rule as a manual stop
            self.auto_note_toggle(habit_name, False)

    def stop_all_timers(self):
        """
        Center-circle left-click with timers running: stop (and queue to
        the phone) every active timer — exactly as if each square had
        been clicked in turn.
        """
        self._hide_tooltip()
        for name in list(self.timers):
            self.stop_timer(name)
            if self.auto_note_toggle is not None:
                # a mapped habit must not be instantly auto-restarted by
                # the still-focused window — same rule as manual stops
                self.auto_note_toggle(name, False)

    def cancel_all_timers(self):
        """
        The core circle's ✕ (shown while 2+ timers run): discard every
        active timer — as if each square's ✕ chip had been clicked at once.
        """
        self._hide_tooltip()
        for name in list(self.timers):
            self.cancel_timer(name, flash=False)
        FlashLabel('✖ all timers discarded', self)

    def backdate_all_timers(self, minutes: int = 1):
        """
        The core circle's ← (shown while 2+ timers run): pull every
        running start `minutes` further back — as if each square's ←
        chip had been clicked at once.
        """
        self._hide_tooltip()
        for name in list(self.timers):
            self.backdate_timer(name, minutes)

    # ── auto-stop countdown (visible debounce) ──────────────────────────

    def request_auto_stop(self, habit_name: str, countdown_s: int = 30,
                          deduct_s: int = 35):
        """
        Auto-detect says activity stopped (window lost focus or the user
        went idle). Don't stop outright — run the VISIBLE countdown on
        the square: activity in the mapped window again before it
        reaches zero continues this same session; at zero the session
        is finalized retroactively with `deduct_s` seconds (the idle
        gap + the countdown itself) subtracted from its end.
        """
        if habit_name not in self.timers:
            return
        now = datetime.now()
        self.pending_auto_stops[habit_name] = {
            'stopped_at': now,
            'deadline': now + timedelta(seconds=max(1, int(countdown_s))),
            'deduct': max(0, int(deduct_s)),
        }
        self._arm_grace(habit_name, countdown_s)
        self._update_countdown_displays()
        self.core.update()   # the core's # chip may just have appeared
        self._save_state()

    def cancel_pending_stop(self, habit_name: str):
        """Activity resumed → the countdown dies, the session keeps running."""
        self._cancel_pending_stop(habit_name)
        self.core.update()   # the core's # chip may need to disappear
        self._save_state()

    def finalize_pending_stops(self):
        """Flush every pending countdown stop now (retroactively) — shutdown."""
        for habit_name in list(self.pending_auto_stops):
            self._finalize_auto_stop(habit_name)

    def _arm_grace(self, habit_name: str, seconds: float):
        timer = self._grace_timers.get(habit_name)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(
                lambda h=habit_name: self._finalize_auto_stop(h))
            self._grace_timers[habit_name] = timer
        timer.start(max(0, int(seconds * 1000)))

    def _finalize_auto_stop(self, habit_name: str):
        info = self.pending_auto_stops.pop(habit_name, None)
        self._drop_grace_timer(habit_name)
        self._set_countdown_display(habit_name, None)
        if info is None or habit_name not in self.timers:
            return
        # the idle gap + the countdown itself never happened: finalize
        # retroactively with that time subtracted from the session's end
        self.stop_timer(
            habit_name,
            end=datetime.now() - timedelta(seconds=info['deduct']))

    def _cancel_pending_stop(self, habit_name: str):
        self.pending_auto_stops.pop(habit_name, None)
        self._drop_grace_timer(habit_name)
        self._set_countdown_display(habit_name, None)

    def _set_countdown_display(self, habit_name: str, seconds_left):
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.countdown_left = seconds_left
                sq.update()

    def _update_countdown_displays(self):
        """1 Hz: refresh every square's visible countdown number."""
        for habit_name, info in self.pending_auto_stops.items():
            left = max(0, int(math.ceil(
                (info['deadline'] - datetime.now()).total_seconds())))
            for sq in self.squares:
                if sq.habit_name == habit_name and sq.countdown_left != left:
                    sq.countdown_left = left
                    sq.update()

    def _drop_grace_timer(self, habit_name: str):
        timer = self._grace_timers.pop(habit_name, None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def elapsed_for(self, habit_name: str) -> int:
        start = self.timers.get(habit_name)
        return int((datetime.now() - start).total_seconds()) if start else 0

    def any_running(self) -> bool:
        return bool(self.timers)

    def backdate_timer(self, habit_name: str, minutes: int = 1) -> bool:
        """
        Pulls a running timer's start `minutes` further into the past
        (right-click menu: "as if I had started it a minute ago").
        Returns False when no timer is running for that habit.
        """
        start = self.timers.get(habit_name)
        if start is None:
            return False
        self.timers[habit_name] = start - timedelta(minutes=minutes)
        for sq in self.squares:
            if sq.habit_name == habit_name:
                sq.update()
        self._save_state()
        return True

    # ── acks / delivery state ───────────────────────────────────────────

    def _poll_acks(self):
        events = pending_events()
        if events is None:
            return  # bridge unreachable — keep current badges
        if self._replay_pending:
            # bridge just answered: flush the offline backlog first so
            # the re-fetch below sees the replayed events too
            self._replay_failed_events()
            events = pending_events()
        by_habit = {}
        for e in events:
            h = e.get('habit')
            if isinstance(h, str):
                by_habit[h] = by_habit.get(h, 0) + 1
        was_pending = self.pending_by_habit
        self.pending_by_habit = by_habit
        # flash a green dot on squares whose events were just acked
        now = time.time()
        for sq in self.squares:
            if was_pending.get(sq.habit_name, 0) > by_habit.get(sq.habit_name, 0):
                sq.acked_flash_until = now + 5.0
            sq.pending = by_habit.get(sq.habit_name, 0)
            sq.update()
        self._apply_pending_badges()
        if any(n > by_habit.get(h, 0) for h, n in was_pending.items()):
            # the phone just applied our events. It pushes its snapshot
            # of today's values right AFTER acking, so look again a few
            # seconds on (the 20 s config poll is the backstop).
            QTimer.singleShot(4000, self._poll_today)
        # fast follow-up while anything is queued (the phone long-polls,
        # so acks land within ~a second); relax when the queue is empty.
        # start() rather than setInterval(): the new interval's countdown
        # must begin now, not ride the remains of the previous schedule.
        self.ack_timer.start(
            ACK_POLL_FAST_MS if self.pending_by_habit else ACK_POLL_IDLE_MS)

    def _apply_pending_badges(self):
        for sq in self.squares:
            sq.pending = self.pending_by_habit.get(sq.habit_name, 0)
            sq.update()

    def _replay_failed_events(self):
        """
        Re-sends the events whose bridge write failed (the bridge was
        down when their timer stopped). Called from _poll_acks only
        after the bridge proved reachable, so each send is fast; if the
        bridge drops mid-sweep the loop stops and the flag stays armed
        for the next poll. Entries replay with their CURRENT values —
        edits made in the history dialog while offline are honored,
        deletions simply never replay — and mark_sent swaps in the
        bridge-assigned id so later corrections reference it.
        """
        for entry in widget_history.failed_entries():
            start, end = widget_history.entry_times(entry)
            if start is None:
                continue          # unreadable times — nothing to send
            event_id = append_event(
                entry.get('habit') or '?',
                kind=entry.get('kind') if entry.get('kind') in
                ('session', 'tap') else 'tap',
                start=start, end=end or start,
                minutes=int(entry.get('minutes') or 0))
            if not event_id:
                break             # bridge went away again — retry later
            widget_history.mark_sent(entry['id'], event_id)
        self._replay_pending = bool(widget_history.failed_entries())

    # ── ticking / painting ──────────────────────────────────────────────

    # ── custom tooltips ─────────────────────────────────────────────────

    def tooltip_lines(self):
        """Center-bubble message: today's points + week/month averages."""
        self.stats.refresh()
        return ['Tail'] + self.stats.summary_lines()

    def request_tooltip(self, w):
        """Cursor entered the container or a square: show its message shortly."""
        self._tip_target = w
        self._tip_timer.start()

    def _hide_tooltip(self):
        self._tip_timer.stop()
        self._tip_target = None
        hide_tip_text()

    def _square_at_cursor(self):
        """
        The habit square geometrically under the cursor, if any — the
        display-time truth for tooltip targeting. Qt's Enter events
        can't be trusted here: the container's Enter may be delivered
        AFTER a square's (stealing _tip_target), and a square gliding
        under a stationary cursor while the ring spreads never receives
        one at all. Tucked squares hide behind the center circle (which
        is raised above them), so positions inside the core circle
        belong to the center bubble, never to them.
        """
        pos = self.mapFromGlobal(QCursor.pos())
        if not self.rect().contains(pos):
            return None
        c = self._center()
        if (math.hypot(pos.x() - c.x(), pos.y() - c.y())
                <= core_bubble_d(len(self.timers)) / 2):
            return None          # the center circle (or a tucked square)
        for sq in self.squares:
            if sq.geometry().contains(pos):
                return sq
        return None

    def _show_tooltip(self):
        target = self._square_at_cursor()
        if target is None:
            # no square under the cursor: the container's own message
            # when it (or the mouse-transparent core over it) is hovered
            target = self if self in self._hover_set else self._tip_target
            if target is None or target not in self._hover_set:
                return
        # (a geometrically-resolved square skips the hover_set guard —
        #  the cursor being inside its rect is stronger evidence than
        #  Enter tracking, which is exactly what fails in the races above)
        lines = target.tooltip_lines()
        if lines:
            esc = [html.escape(l) for l in lines]
            text = '<b>{}</b>'.format(esc[0])
            if len(esc) > 1:
                text += '<br>' + '<br>'.join(esc[1:])
            show_tip_text(QCursor.pos(), text, target)

    def _on_tick(self):
        for sq in self.squares:
            if sq.running:
                sq.update()
        self._update_countdown_displays()
        self.core.update()   # the running-border colour lives on the core now
        self._update_input_mask()   # rim chips appear/vanish without a move
        self._save_state_throttled()

    def _place_core(self):
        """
        Keeps the center circle glued to the widget's middle (the window
        resizes when the habit count changes).
        """
        c = self._center()
        self.core.move(c.x() - CORE_D // 2, c.y() - CORE_D // 2)

    def _update_input_mask(self):
        """
        Shapes the window's input region to the VISIBLE UI only — the
        center circle, its rim chips and every habit square — so clicks
        on the big transparent margins (the window is sized for the
        fully spread ring it can never resize into) fall through to
        whatever is behind the widget instead of grabbing a bubble
        drag/menu. X11: XShape input region; Wayland: wl_surface input
        region. Cheap by design: a dozen rect/ellipse unions, and
        setMask() only fires when the region actually changed (squares
        glide at ~60 Hz while the ring spreads, so it tracks them).
        """
        c = self._center()
        d = core_bubble_d(len(self.timers)) + 4   # 2 px border pen + AA edge
        r = d // 2
        region = QRegion(c.x() - r, c.y() - r, d, d, QRegion.Ellipse)
        core_pos = self.core.pos()
        badges = self.core.badge_rects()
        for key in ('x', 'back', 'auto', 'count'):
            rect = badges.get(key)
            if rect is not None:
                region = region.united(QRegion(rect.translated(core_pos)))
        for sq in self.squares:
            region = region.united(QRegion(sq.geometry()))
        if region != self._input_mask:
            self._input_mask = region
            self.setMask(region)

    # ── dragging ────────────────────────────────────────────────────────

    def enterEvent(self, _):
        self._hover_entered(self)
        self.request_tooltip(self)

    def leaveEvent(self, _):
        self._hover_left(self)

    def begin_widget_drag(self):
        """
        Left-drag from the bubble OR any square moves the whole widget.
        Wayland: ask the compositor to run the move itself (Qt/Wayland
        ignores move() — clients cannot position their own windows; the
        still-held button provides the serial, so this is also legal when
        called from a move event, e.g. a drag that began on a square).
        X11 / fallback: manual offset dragging.
        """
        self._hide_tooltip()
        # the compositor grab eats our Leave events — reset the hover
        # state so the ring can't stay wedged spread after the drag
        # ends (motion over the window re-arms it via the self-heal)
        self._hover_set.clear()
        self._leave_timer.stop()
        if self._begin_system_move():
            self._drag_offset = None
            return
        self._drag_offset = QCursor.pos() - self.frameGeometry().topLeft()

    def _begin_system_move(self) -> bool:
        """
        Ask the compositor to run the interactive move itself. Wayland
        only: on xcb (X11 / XWayland) startSystemMove() would post
        _NET_WM_MOVERESIZE, which no WM honors for
        X11BypassWindowManagerHint windows — Qt still reports success,
        so the drag would silently die; there the manual offset drag is
        the right path. Returns True if the compositor took the grab.
        """
        wh = self.windowHandle()
        return (wh is not None
                and QApplication.platformName() != 'xcb'
                and wh.startSystemMove())

    def _arm_core_action(self, action):
        """
        A press on the center circle (or one of its chips) only counts
        as a click if the button comes back up without the pointer
        wandering past DRAG_THRESHOLD — press-then-drag moves the whole
        widget instead of stopping every timer (same click-vs-drag rule
        the squares use). The system move is NOT started here: on
        Wayland the compositor's grab would eat the release, and the
        old press-time shortcut (fire the action immediately, then hand
        the move to the compositor) stopped every timer even when the
        press turned into a drag. Instead the drag begins in
        mouseMoveEvent once the threshold is crossed — calling
        startSystemMove() from a move event is legal (the still-held
        button provides the serial; the squares already rely on it).
        """
        self._hide_tooltip()
        self._hover_set.clear()
        self._leave_timer.stop()
        self._pending_core_action = action
        self._core_press = QCursor.pos()
        self._drag_offset = None    # a drag starts only past the threshold

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            c = self._center()
            if len(self.timers) > 1:
                # the core's all-timers chips (painted on the circle,
                # hit-tested here — the core itself is mouse-transparent)
                badges = self.core.badge_rects()
                core_pos = self.core.pos()
                for key, action in (
                    ('x', self.cancel_all_timers),          # ✕ all
                    ('back', self.backdate_all_timers),     # ← all
                    ('auto', self.toggle_auto_all),         # A arm/pause all
                    ('count', self.cancel_all_pending_stops),  # # all
                ):
                    r = badges.get(key)
                    if r is not None and r.translated(core_pos).contains(e.pos()):
                        self._arm_core_action(action)
                        return
            if (self.timers and math.hypot(e.pos().x() - c.x(),
                                           e.pos().y() - c.y())
                    <= core_bubble_d(len(self.timers)) / 2):
                # press on the center circle with timers running: stop
                # (and queue) every active timer in one go — but only
                # if it stays a click and never becomes a drag
                # (see _arm_core_action)
                self._arm_core_action(self.stop_all_timers)
                return
            self.begin_widget_drag()
        elif e.button() == Qt.RightButton:
            self._hide_tooltip()
            self.window().open_bubble_menu(self.mapToGlobal(e.pos()))  # type: ignore[attr-defined]

    def mouseMoveEvent(self, e):
        if (self._pending_core_action is not None
                and e.buttons() & Qt.LeftButton
                and (e.globalPos() - self._core_press).manhattanLength()
                > DRAG_THRESHOLD):
            # the press on the circle / a chip became a drag — cancel
            # the pending click action (stop-all etc.) and hand the
            # move to the compositor (Wayland) or the offset drag (X11)
            self._pending_core_action = None
            self._core_press = None
            self.begin_widget_drag()
        if self._drag_offset is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPos() - self._drag_offset)
            self._save_state_throttled()
            return
        if not e.buttons() and self not in self._hover_set:
            # Wayland self-heal (see HabitSquare.mouseMoveEvent)
            self._hover_entered(self)
            self.request_tooltip(self)

    def mouseReleaseEvent(self, _):
        if self._pending_core_action is not None:
            # the press on the circle / a chip never became a drag —
            # it was a genuine click, fire the action now
            action = self._pending_core_action
            self._pending_core_action = None
            self._core_press = None
            action()
        self._drag_offset = None
        self._save_state()

    # ── host hooks (overridden by PcBubbleApp) ──────────────────────────

    def show_flash(self, habit: str, minutes: int, queued: bool):
        """Confirmation flash; replaced by the app host. No-op standalone."""

    def open_bubble_menu(self, global_pos):
        """Bubble right-click menu; replaced by the app host. No-op standalone."""

    def open_square_menu(self, sq: HabitSquare, global_pos):
        """Per-habit right-click menu; replaced by the app host. No-op standalone."""

    def stop_and_edit(self, habit_name: str):
        """Stop-and-edit dialog; replaced by the app host. No-op standalone."""

    # ── state persistence ───────────────────────────────────────────────

    _last_save = 0.0

    def _save_state_throttled(self):
        if time.time() - self._last_save > 2.0:
            self._save_state()

    def _save_state(self):
        self._last_save = time.time()
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            data = {
                'pos': [self.x(), self.y()],
                'timers': {h: s.isoformat(timespec='seconds')
                           for h, s in self.timers.items()},
                'pending_stops': {
                    h: {'stopped_at': i['stopped_at'].isoformat(
                            timespec='seconds'),
                        'deadline': i['deadline'].isoformat(
                            timespec='seconds'),
                        'deduct': i['deduct']}
                    for h, i in self.pending_auto_stops.items()},
            }
            with open(STATE_FILE + '.tmp', 'w') as f:
                json.dump(data, f)
            os.replace(STATE_FILE + '.tmp', STATE_FILE)
        except OSError:
            pass

    def _load_state(self):
        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
            pos = data.get('pos')
            if isinstance(pos, list) and len(pos) == 2:
                self.move(*pos)
                self._clamp_to_screen()
            for h, iso in (data.get('timers') or {}).items():
                try:
                    self.timers[h] = datetime.fromisoformat(iso)
                except ValueError:
                    pass
            for h, raw in (data.get('pending_stops') or {}).items():
                if h not in self.timers:
                    continue
                if isinstance(raw, str):   # old grace-era format
                    raw = {'stopped_at': raw}
                if not isinstance(raw, dict):
                    continue
                try:
                    stopped_at = datetime.fromisoformat(raw['stopped_at'])
                except (KeyError, ValueError):
                    continue
                try:
                    deadline = datetime.fromisoformat(raw['deadline'])
                except (KeyError, ValueError):
                    deadline = stopped_at + timedelta(seconds=30)
                deduct = raw.get('deduct')
                self.pending_auto_stops[h] = {
                    'stopped_at': stopped_at,
                    'deadline': deadline,
                    'deduct': deduct if isinstance(deduct, int)
                    and deduct >= 0 else 35,
                }
                remaining_s = (deadline - datetime.now()).total_seconds()
                # expired while we were down → 0 s: finalize as soon as
                # the event loop runs, never inline (init is still building
                # and e.g. ack_timer doesn't exist yet)
                self._arm_grace(h, remaining_s)
        except (OSError, ValueError):
            self.recall_to_tray(save=False)

    def _clamp_to_screen(self):
        screen = QApplication.primaryScreen().availableGeometry()
        x = min(max(screen.left(), self.x()),
                screen.right() - self.window_d + 1)
        y = min(max(screen.top(), self.y()),
                screen.bottom() - self.window_d + 1)
        self.move(x, y)

    def recall_to_tray(self, save=True):
        """
        Moves the bubble next to the system tray (bottom-right corner).
        On Wayland clients cannot position themselves — show + raise and
        start a compositor move so one drag flings it back wherever you
        want it (the tray click provides the input serial).
        """
        self.show()
        self.raise_()
        wh = self.windowHandle()
        if wh is not None and wh.startSystemMove():
            return
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.right() - self.window_d + 1,
                  screen.bottom() - self.window_d + 1)
        if save:
            self._save_state()


class BubbleCore(QWidget):
    """
    The center circle + tail icon, as a child widget stacked ABOVE the
    habit squares — collapsed squares slide behind it (black-hole
    collapse). It is transparent for mouse events, so clicking, dragging
    and hovering the middle behave exactly as they did when the
    container painted the circle itself. While 2+ timers run the
    circle itself is drawn larger (BUBBLE_D_MULTI) and carries its
    ✕ / ← chips out on the enlarged rim — the same actions as the
    squares' chips, applied to ALL running timers at once — plus an
    A chip while 2+ of the running timers are auto-mapped (arm/pause
    auto for all of them) and a # chip while 2+ idle countdowns pend
    (dismiss them all; the container hit-tests them; it sees the clicks).
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedSize(CORE_D, CORE_D)   # circle + chip margin
        pm = QPixmap(TAIL_ICON)
        self.tail_pm = QPixmap()
        self.tail_pm_multi = QPixmap()
        if not pm.isNull():
            # fill the circle: the icon's edge reaches the circle's inner
            # edge (the source image is square, so it spans the diameter)
            # — one scale per circle size (it grows while 2+ timers run)
            self.tail_pm = pm.scaled(BUBBLE_D - 4, BUBBLE_D - 4,
                                     Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
            self.tail_pm_multi = pm.scaled(BUBBLE_D_MULTI - 4,
                                           BUBBLE_D_MULTI - 4,
                                           Qt.KeepAspectRatio,
                                           Qt.SmoothTransformation)

    def badge_rects(self):
        """
        The core's all-timers chips, in core coordinates — each None
        unless its condition is met:

          'x'      ✕ upper-right rim — 2+ timers run (discard all)
          'back'   ← lower-left rim — 2+ timers run (backdate all)
          'auto'   A middle-right rim — 2+ of the running timers belong
                   to auto-mapped habits; 'auto_on' is True only while
                   ALL of them are armed (green) — a click flips the
                   whole set to the opposite state
          'count'  # upper-left rim, countdown styling — 2+ idle
                   countdowns pend; a click dismisses every one
        """
        win = self.window()
        out = {'x': None, 'back': None, 'auto': None, 'auto_on': None,
               'count': None}
        if len(win.timers) < 2:
            return out
        d = core_bubble_d(len(win.timers))
        k = int((d / 2 + 4) * 0.7071)   # chips pushed out past the (enlarged) rim
        c = CORE_D // 2
        half = CORE_BADGE_D // 2
        out['x'] = QRect(c + k - half, c - k - half,
                         CORE_BADGE_D, CORE_BADGE_D)
        out['back'] = QRect(c - k - half, c + k - half,
                            CORE_BADGE_D, CORE_BADGE_D)
        provider = win.auto_state_provider
        if provider is not None:
            mapped = [s for s in (provider(h) for h in win.timers)
                      if s is not None]
            if len(mapped) >= 2:
                out['auto'] = QRect(c + k - half, c - half,
                                    CORE_BADGE_D, CORE_BADGE_D)
                out['auto_on'] = all(mapped)
        if len(win.pending_auto_stops) >= 2:
            out['count'] = QRect(c - k - COUNTDOWN_W // 2,
                                 c - k - COUNTDOWN_H // 2,
                                 COUNTDOWN_W, COUNTDOWN_H)
        return out

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QPoint(CORE_D // 2, CORE_D // 2)
        d = core_bubble_d(len(self.window().timers))
        r = d // 2
        p.setPen(Qt.NoPen)
        p.setBrush(BG_COLOR)
        p.drawEllipse(c, r, r)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(BORDER_RUN if self.window().any_running()
                      else BORDER_IDLE, 2))
        p.drawEllipse(c, r, r)
        pm = self.tail_pm_multi if d == BUBBLE_D_MULTI else self.tail_pm
        if not pm.isNull():
            p.drawPixmap(c.x() - pm.width() // 2,
                         c.y() - pm.height() // 2, pm)
        else:
            p.setPen(TEXT_COLOR)
            p.setFont(QFont('Sans', 12, QFont.Bold))
            p.drawText(self.rect(), Qt.AlignCenter, 'tail')
        badges = self.badge_rects()
        if badges['x'] is not None:
            draw_x_badge(p, badges['x'])
            draw_back_badge(p, badges['back'])
        if badges['auto'] is not None:
            draw_auto_badge(p, badges['auto'], badges['auto_on'])
        if badges['count'] is not None:
            draw_countdown_all_badge(p, badges['count'])
        p.end()


class FlashLabel(QWidget):
    """Transient confirmation label shown near the bubble."""

    def __init__(self, text: str, anchor: 'BubbleWidget'):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle('Tail PC Widget Flash')  # matched by keep_above.js
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowIcon(QIcon(TAIL_ICON))
        f = QFont('Sans', 9, QFont.Bold)
        w = QFontMetrics(f).horizontalAdvance(text) + 20
        self.setFixedSize(w, 26)
        self._text, self._font = text, f
        geo = anchor.frameGeometry()
        self.move(geo.center().x() - w // 2, geo.top() - 32)
        self.show()
        QTimer.singleShot(2600, self.close)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(20, 20, 24, 235))
        p.drawRoundedRect(0, 0, self.width(), self.height(), 12, 12)
        p.setPen(DOT_ACKED if self._text.endswith('✓') else TEXT_COLOR)
        p.setFont(self._font)
        p.drawText(self.rect(), Qt.AlignCenter, self._text)
        p.end()


STOP_EDIT_QSS = """
QLabel { color: #ebebeb; background: transparent; font-size: 12px; }
QLabel#title { font-size: 15px; font-weight: bold; }
QLabel#dim { color: #9a9aa5; font-size: 11px; }
QDateTimeEdit {
    background: rgba(255, 255, 255, 0.10);
    color: #ebebeb;
    border: 1px solid #4a4a55;
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 13px;
    selection-background-color: #2f6b1a;
}
QDateTimeEdit:hover { border-color: #6a6a78; }
QDateTimeEdit::drop-down { width: 22px; border: none; }
QPushButton {
    background: #2c2c33;
    color: #ebebeb;
    border: 1px solid #4a4a55;
    border-radius: 9px;
    padding: 6px 16px;
    font-size: 12px;
}
QPushButton:hover { background: #3a3a44; }
QPushButton:pressed { background: #45454f; }
QPushButton#ok { border-color: rgb(82, 196, 26); color: rgb(120, 220, 80); }
QPushButton#ok:hover { background: rgba(82, 196, 26, 0.20); }
QPushButton[stepper="true"] { padding: 0; border-radius: 6px; font-size: 9px; }
QPushButton[stepper="true"]:hover { background: #4a4a55; }
"""


class StopEditDialog(QDialog):
    """
    "Stop and edit" popup: corrects a session's start/end times before
    the stop is finalized and queued to the bridge. OK stops the timer
    with the edited times; Cancel leaves the timer running untouched.

    Bubble-native, not a desktop window: frameless + translucent with a
    hand-painted rounded panel (same dark glass and running-green rim as
    the widget), sharing the bubble's bypass/stays-on-top flags so it can
    never sink behind the always-on-top widget, and parked right BELOW
    the widget (position_below) so it is instantly reachable. Each time
    field shows HH:mm only — the timer is always for today — keeps full
    keyboard editing and gains ▲/▼ steppers that nudge it ±1 minute per
    click (hold to ramp, rolling over the hour).
    """

    STEP_SECONDS = 60      # one ▲/▼ click = one minute

    def __init__(self, habit_name: str, start: datetime, parent=None):
        super().__init__(parent,
                         Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.X11BypassWindowManagerHint)
        self.setWindowTitle('Tail PC Widget Edit')  # matched by keep_above.js
        self.setModal(True)
        self.setWindowIcon(QIcon(TAIL_ICON))
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(STOP_EDIT_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(8)

        title = QLabel('✎ Stop timer — {}'.format(habit_name))
        title.setObjectName('title')
        root.addWidget(title)
        subtitle = QLabel('running {}'.format(
            fmt_elapsed((datetime.now() - start).total_seconds())))
        subtitle.setObjectName('dim')
        root.addWidget(subtitle)
        root.addSpacing(4)

        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        grid.setHorizontalSpacing(8)
        self.start_edit = self._time_edit(start)
        self.end_edit = self._time_edit(datetime.now())
        # a session can never end before it began — bump the end
        # along whenever the start moves past it
        self.end_edit.setMinimumDateTime(self.start_edit.dateTime())
        self.start_edit.dateTimeChanged.connect(
            self.end_edit.setMinimumDateTime)
        for row, (label, editor, name) in enumerate((
                ('Started', self.start_edit, 'start'),
                ('Ended', self.end_edit, 'end'))):
            lab = QLabel(label)
            lab.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            grid.addWidget(lab, row, 0)
            grid.addWidget(editor, row, 1)
            grid.addWidget(self._steppers(editor, name), row, 2)
        root.addLayout(grid)

        hint = QLabel('✓ Stop records the corrected times — '
                      'Keep running changes nothing.')
        hint.setObjectName('dim')
        hint.setWordWrap(True)
        root.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok |
                                   QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setText('✓ Stop timer')
        ok.setObjectName('ok')
        cancel = buttons.button(QDialogButtonBox.Cancel)
        cancel.setText('Keep running')
        cancel.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons, 0, Qt.AlignRight)

        self.adjustSize()   # geometry must be final before position_below()

    def _time_edit(self, value: datetime) -> QDateTimeEdit:
        """
        Dark editable field showing HH:mm only — the timer is always
        for today, so dates are noise (a session crossing midnight
        simply rolls into tomorrow under the hood).
        """
        editor = QDateTimeEdit(QDateTime(value), self)
        editor.setDisplayFormat('HH:mm')
        # the tiny native spin arrows are replaced by the fat ▲/▼ pair
        editor.setButtonSymbols(QDateTimeEdit.NoButtons)
        return editor

    def _steppers(self, editor: QDateTimeEdit, name: str) -> QWidget:
        """
        ▲/▼ pair next to a field: each click steps the time by one
        minute (auto-repeat ramps while held). The field itself stays
        fully editable by typing — the buttons only ever add ±60 s.
        """
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        for suffix, arrow, secs in (('_up', '▲', self.STEP_SECONDS),
                                    ('_down', '▼', -self.STEP_SECONDS)):
            btn = QPushButton(arrow)
            btn.setObjectName(name + suffix)
            btn.setProperty('stepper', True)
            btn.setFixedSize(26, 20)
            btn.setToolTip('1 minute {}'.format(
                'later' if secs > 0 else 'earlier'))
            btn.setAutoRepeat(True)          # hold to ramp through minutes
            btn.setAutoRepeatDelay(350)
            btn.setAutoRepeatInterval(70)
            btn.setAutoDefault(False)        # Enter must stay on ✓ Stop
            btn.clicked.connect(
                lambda _=False, ed=editor, s=secs:
                    ed.setDateTime(ed.dateTime().addSecs(s)))
            v.addWidget(btn)
        return box

    def paintEvent(self, _):
        """The bubble look: dark glass rounded panel, running-green rim."""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(BG_COLOR)
        p.drawRoundedRect(self.rect(), 16, 16)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(BORDER_RUN, 2))        # green rim — session is running
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 15, 15)
        p.end()

    def showEvent(self, event):
        super().showEvent(event)
        # override-redirect windows stack by raise order — ours is the
        # newest, so it rides above the always-on-top bubble
        self.raise_()
        self.activateWindow()

    def position_below(self, anchor: QWidget, gap: int = 8):
        """
        Centers the popup directly below the anchor widget (the bubble),
        flipping above it when the screen ends first, and clamping to
        the screen either way. Best-effort on platforms that refuse
        client-side positioning (native Wayland) — there the compositor
        decides.
        """
        geo, anchor_geo = self.frameGeometry(), anchor.frameGeometry()
        screen = QApplication.primaryScreen().availableGeometry()
        x = anchor_geo.center().x() - geo.width() // 2
        y = anchor_geo.bottom() + 1 + gap
        if y + geo.height() > screen.bottom():   # no room below → flip above
            y = anchor_geo.top() - geo.height() - gap
        x = min(max(screen.left(), x), screen.right() - geo.width() + 1)
        y = min(max(screen.top(), y), screen.bottom() - geo.height() + 1)
        self.move(x, y)

    def start_time(self) -> datetime:
        return self.start_edit.dateTime().toPyDateTime()

    def end_time(self) -> datetime:
        return self.end_edit.dateTime().toPyDateTime()


class KeepOpenMenu(QMenu):
    """
    QMenu that stays open when an action flagged `keep_open` is clicked,
    so the backdate item can be pressed repeatedly without reopening.
    """

    def mouseReleaseEvent(self, e):
        act = self.actionAt(e.pos())
        if act is not None and act.property('keep_open'):
            if act.isEnabled():
                act.trigger()
            e.accept()
            return
        super().mouseReleaseEvent(e)


class PcBubbleApp:
    """Wires the bubble, tray icon, menus and the single-instance guard."""

    def __init__(self, qapp: QApplication):
        self.qapp = qapp
        self.bubble = BubbleWidget()
        self.bubble.show()

        self.tray = QSystemTrayIcon(QIcon(TAIL_ICON), qapp)
        self.tray.setToolTip('Tail PC Widget')
        menu = QMenu()
        act_recall = QAction('Recall bubble to tray', menu)
        act_recall.triggered.connect(lambda: self.bubble.recall_to_tray())
        act_toggle = QAction('Hide / show bubble', menu)
        act_toggle.triggered.connect(self.toggle_bubble)
        act_quit = QAction('Quit', menu)
        act_quit.triggered.connect(self.quit)
        menu.addAction(act_recall)
        menu.addAction(act_toggle)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray_activated)
        self.tray.show()

        # expose helpers the bubble calls into
        self.bubble.open_bubble_menu = self.open_bubble_menu
        self.bubble.open_square_menu = self.open_square_menu
        self.bubble.show_flash = self.show_flash
        self.bubble.stop_and_edit = self.stop_and_edit

        # window-activity auto start/stop for mapped habits
        self.auto = AutoDetectController(
            # a timer inside its countdown counts as NOT running, so
            # the controller re-fires on_start when the window regains
            # focus — which cancels the pending stop and continues the
            # same session instead of letting the countdown expire under it
            is_running=lambda h: (h in self.bubble.timers
                                  and h not in self.bubble.pending_auto_stops),
            on_start=self._auto_started,
            on_stop=self._auto_stopped,
            on_info=lambda msg: FlashLabel(msg, self.bubble),
            habits_provider=lambda: {sq.habit_name
                                     for sq in self.bubble.squares},
        )
        self.bubble.auto_note_toggle = self.auto.note_manual_toggle
        self.bubble.auto_toggle = self.toggle_auto_detect
        self.bubble.auto_state_provider = self.auto_state_for
        self.bubble.auto_toggle_all = self.toggle_auto_all
        self.auto.start()
        # restored timers (widget restarted mid-session) re-enter the
        # controller's ownership, or idle/blur would never stop them
        self.auto.adopt_restored(list(self.bubble.timers))
        self.bubble.refresh_auto_states()

    def _auto_started(self, habit: str):
        # activity resumed before the countdown ran out → cancel the
        # pending stop; the timer never actually stopped, so this is
        # the SAME session
        self.bubble.cancel_pending_stop(habit)
        if self.bubble.start_timer(habit):
            # the trigger that fired (any of the habit's rules may
            # have matched the active window)
            rule = self.auto.matched_rule(habit)
            FlashLabel('{} ▶ auto ({})'.format(habit, rule or 'window'),
                       self.bubble)

    def _auto_stopped(self, habit: str):
        # visible countdown on the square; at zero the session is
        # finalized retroactively with idle + countdown seconds
        # subtracted from its end (the gap never happened)
        countdown = self.auto.countdown_seconds()
        self.bubble.request_auto_stop(
            habit, countdown_s=countdown,
            deduct_s=self.auto.idle_seconds() + countdown)

    def auto_state_for(self, habit: str):
        """A-chip state: None (unmapped), True (armed) or False (paused)."""
        if self.auto.mapping_for(habit) is None:
            return None
        return self.auto.auto_enabled(habit)

    def toggle_auto_detect(self, habit: str):
        """
        The square's A chip: pause/arm auto for one habit without
        touching its mapping. Pausing keeps a running session alive
        when its window loses focus — it simply becomes manual, and a
        countdown auto already armed dies too. Arming adopts a running
        manual session the moment its window is focused, so auto stops
        it again on the way out.
        """
        if self.auto.mapping_for(habit) is None:
            return
        enable = not self.auto.auto_enabled(habit)
        self.auto.set_auto_enabled(habit, enable)
        if enable:
            FlashLabel('{} auto⟳ ON'.format(habit), self.bubble)
        else:
            if habit in self.bubble.pending_auto_stops:
                self.bubble.cancel_pending_stop(habit)
            FlashLabel('{} auto⟳ OFF — timer keeps running'.format(habit),
                       self.bubble)
        self.bubble.refresh_auto_states()

    def toggle_auto_all(self):
        """
        The core's A chip: arm/pause auto for every RUNNING habit with
        a mapping in one go — the all-timers twin of the squares' A
        chips. Flips the set to the opposite of "all armed"; pausing
        also dismisses those habits' pending auto-stop countdowns (the
        point is to keep the sessions running).
        """
        habits = [h for h in self.bubble.timers
                  if self.auto.mapping_for(h) is not None]
        if len(habits) < 2:
            return
        enable = not all(self.auto.auto_enabled(h) for h in habits)
        for h in habits:
            self.auto.set_auto_enabled(h, enable)
        if not enable:
            for h in habits:
                if h in self.bubble.pending_auto_stops:
                    self.bubble.cancel_pending_stop(h)
        FlashLabel('auto⟳ {} — {} running timers'.format(
            'ON' if enable else 'OFF', len(habits)), self.bubble)
        self.bubble.refresh_auto_states()

    def on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if not self.bubble.isVisible():
                self.bubble.show()
            self.bubble.recall_to_tray()

    def toggle_bubble(self):
        self.bubble.setVisible(not self.bubble.isVisible())

    def open_bubble_menu(self, global_pos):
        menu = QMenu()
        act = menu.addAction('Recall to tray',
                             lambda: self.bubble.recall_to_tray())
        act.setIcon(menu_icon('home5.png', 'go-home'))
        act = menu.addAction('Hide bubble', self.toggle_bubble)
        act.setIcon(menu_icon('last_arrow_down.png', 'arrow-down'))
        menu.addSeparator()
        # "Today's history" now lives in the Tail bridge dashboard
        # (localhost:8001) — it edits the bridge's own event history.
        act = menu.addAction('Tail bridge dashboard…', open_tail_dashboard)
        act.setIcon(menu_icon('globe.png', 'applications-internet',
                              'internet-web-browser'))
        act = menu.addAction('Settings…', self.open_settings)
        act.setIcon(menu_icon('gears1_sc44.png', 'preferences-system',
                              'configure'))
        act = menu.addAction('Quit', self.quit)
        act.setIcon(menu_icon('power_button4.png', 'application-exit'))
        self.bubble._pin_spread = True   # keep the ring spread under the menu
        menu.exec_(global_pos)
        self.bubble._pin_spread = False
        self.bubble._check_proximity()

    def open_square_menu(self, sq, global_pos):
        """
        Per-habit right-click menu. The backdate action keeps the menu
        open, so clicking it again pushes the start another minute back.
        """
        bubble = self.bubble
        menu = KeepOpenMenu()
        running = sq.habit_name in bubble.timers
        head = menu.addAction('{} — {}'.format(
            sq.habit_name,
            'running {}'.format(fmt_elapsed(bubble.elapsed_for(sq.habit_name)))
            if running else 'timer idle'))
        habit_icon = get_habit_icon_path(sq.habit_name)
        head.setIcon(QIcon(habit_icon) if habit_icon
                     else menu_icon('clock1.png', 'chronometer'))
        head.setEnabled(False)
        menu.addSeparator()
        act = menu.addAction('Started 1 min earlier' if running
                             else 'No timer running')
        act.setIcon(menu_icon('a_media23_arrows_seek_back.png',
                              'media-seek-backward', 'edit-undo'))
        act.setEnabled(running)

        def backdate_one_more():
            if bubble.backdate_timer(sq.habit_name, 1):
                start = bubble.timers.get(sq.habit_name)
                act.setText('1 more min earlier (started {})'.format(
                    start.strftime('%H:%M') if start else '?'))

        act.setProperty('keep_open', True)
        act.triggered.connect(backdate_one_more)

        # stop now, but with corrected times — fixes a timer that
        # started (or should end) at the wrong moment
        act = menu.addAction('Stop and edit times…')
        act.setIcon(menu_icon('pencil1.png', 'document-edit'))
        act.setEnabled(running)
        act.triggered.connect(
            lambda: self.stop_and_edit(sq.habit_name))

        # throw the running session away entirely — nothing is
        # queued or synced, the timer is simply forgotten
        act = menu.addAction('Cancel timer (discard)')
        act.setIcon(menu_icon('trashcan3.png', 'edit-delete',
                              'edit-clear'))
        act.setEnabled(running)
        act.triggered.connect(
            lambda: bubble.cancel_timer(sq.habit_name))

        # window auto-detect: this habit's triggers — the timer runs
        # while typing in a window matching ANY of them
        menu.addSeparator()
        rules = self.auto.mapping_for(sq.habit_name)
        if rules:
            cur = menu.addAction('Auto-detect triggers (any one):')
            cur.setIcon(menu_icon('binocular.png', 'crosshairs'))
            cur.setEnabled(False)
            for rule in rules:
                item = menu.addAction('• {}'.format(rule))
                item.setEnabled(False)
            edit = menu.addAction('Edit triggers…')
            edit.setIcon(menu_icon('pencil1.png', 'document-edit'))
            edit.triggered.connect(
                lambda: self.edit_auto_rule(sq.habit_name))
            off = menu.addAction('Stop auto-detecting')
            off.setIcon(menu_icon('x_solid.png', 'window-close'))
            off.triggered.connect(
                lambda: self._clear_auto_mapping(sq.habit_name))
        else:
            pick = menu.addAction('Auto-detect window…')
            pick.setIcon(menu_icon('magnifying_glass_ps.png', 'edit-find'))
            pick.triggered.connect(lambda: open_window_picker(
                self.auto, sq.habit_name,
                lambda cls: self._set_auto_mapping(sq.habit_name, cls)))
            edit = menu.addAction('Edit triggers…')
            edit.setIcon(menu_icon('pencil1.png', 'document-edit'))
            edit.triggered.connect(
                lambda: self.edit_auto_rule(sq.habit_name))

        bubble._pin_spread = True   # keep the ring spread under the menu
        menu.exec_(global_pos)
        bubble._pin_spread = False
        bubble._check_proximity()

    def stop_and_edit(self, habit_name: str):
        """
        Right-click "Stop and edit times" (and the square's ✎ chip):
        opens the correction popup pre-filled with the running session's
        times, parked right BELOW the widget and painted like the bubble.
        OK finalizes the stop with whatever the user corrected; Cancel
        changes nothing and the timer keeps running.
        """
        start = self.bubble.timers.get(habit_name)
        if start is None:
            return
        dialog = StopEditDialog(habit_name, start, self.bubble)
        dialog.position_below(self.bubble)
        self.bubble._pin_spread = True   # keep the ring spread under the popup
        try:
            accepted = dialog.exec_() == QDialog.Accepted
        finally:
            self.bubble._pin_spread = False
            self.bubble._check_proximity()
        if accepted:
            self.bubble.stop_timer(habit_name, start=dialog.start_time(),
                                   end=dialog.end_time())

    def _set_auto_mapping(self, habit: str, window_class: str):
        self.auto.set_mapping(habit, window_class)
        FlashLabel('{} ↔ {} auto-detect ON'.format(habit, window_class),
                   self.bubble)
        self.bubble.refresh_auto_states()

    def _clear_auto_mapping(self, habit: str):
        self.auto.clear_mapping(habit)
        FlashLabel('{} auto-detect OFF'.format(habit), self.bubble)
        self.bubble.refresh_auto_states()

    def edit_auto_rule(self, habit_name: str):
        """
        Square menu "Edit triggers…": the full trigger editor — any
        number of triggers per habit, each a window class plus its own
        only-when / except-when title patterns, so e.g. a writing
        VSCode project can be the sole trigger for one habit and an
        exception on another's `code` rule, and one habit can follow
        the same work across a terminal AND an editor window.
        """
        PcAutoDetectDialog(self.auto, habit_name, self.bubble).exec_()
        self.bubble.refresh_auto_states()

    def open_settings(self):
        """Bubble menu "Settings…": habit picker + auto-detect timings."""
        dialog = PcSettingsDialog(self.bubble, self.auto, self.bubble)
        dialog.exec_()
        self.bubble._poll_config()

    def show_flash(self, habit: str, minutes: int, queued: bool):
        if minutes > 0:
            text = '{} {}m → phone {}'.format(
                habit, minutes, '✓' if queued else '(write FAILED)')
        else:
            text = '{} +1 → phone {}'.format(
                habit, '✓' if queued else '(write FAILED)')
        FlashLabel(text, self.bubble)

    def quit(self):
        self.auto.stop()
        # flush pending countdown stops now (retroactively) so quitting
        # the widget can't silently swallow a session mid-countdown
        self.bubble.finalize_pending_stops()
        self.bubble._save_state()
        self.tray.hide()
        self.qapp.quit()


KEEP_ABOVE_JS = """\
function tailPcKeepAbove(w) {
    var c = String(w.caption);
    if (c === "Tail PC Widget" || c === "Tail PC Widget Flash"
            || c === "Tail PC Widget Tip" || c === "Tail PC Widget Edit") {
        w.keepAbove = true;
        w.skipTaskbar = true;   // tray-only: no taskbar entry on KDE/Wayland
    }
}
workspace.windowAdded.connect(tailPcKeepAbove);
workspace.windowList().forEach(tailPcKeepAbove);
"""


def _enforce_keep_above() -> bool:
    """
    KDE/Wayland: clients cannot request keep-above (Qt's
    WindowStaysOnTopHint is X11-only), so load a tiny KWin script via
    DBus that sets keepAbove on our windows — now and for any window
    added later this session (flash labels). Silently no-ops on non-KDE
    or on any failure.
    """
    try:
        js_dir = os.path.expanduser('~/.config/pc_bubble_widget')
        # v4: also keeps the stop-and-edit popup above; fresh filename so
        # KWin reloads the content
        js_path = os.path.join(js_dir, 'keep_above_v4.js')
        os.makedirs(js_dir, exist_ok=True)
        with open(js_path, 'w', encoding='utf-8') as f:
            f.write(KEEP_ABOVE_JS)
        for cmd in (
            ['qdbus6', 'org.kde.KWin', '/Scripting',
             'org.kde.kwin.Scripting.loadScript', js_path],
            ['qdbus', 'org.kde.KWin', '/Scripting',
             'org.kde.kwin.Scripting.loadScript', js_path],
        ):
            try:
                subprocess.run(cmd, check=False, capture_output=True, timeout=5)
                break
            except (OSError, subprocess.TimeoutExpired):
                continue
        for cmd in (
            ['qdbus6', 'org.kde.KWin', '/Scripting',
             'org.kde.kwin.Scripting.start'],
            ['qdbus', 'org.kde.KWin', '/Scripting',
             'org.kde.kwin.Scripting.start'],
        ):
            try:
                subprocess.run(cmd, check=False, capture_output=True, timeout=5)
                break
            except (OSError, subprocess.TimeoutExpired):
                continue
        return True
    except Exception:
        return False


def _already_running() -> bool:
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    running = sock.waitForConnected(150)
    if running:
        sock.disconnectFromServer()
    return running


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName('Tail PC Widget')
    app.setWindowIcon(QIcon(TAIL_ICON))  # tail icon wherever the DE shows one
    if _already_running():
        return 0
    server = QLocalServer()  # kept alive for the app's lifetime
    QLocalServer.removeServer(INSTANCE_KEY)
    server.listen(INSTANCE_KEY)
    _ = PcBubbleApp(app)
    # KDE/Wayland: force keep-above via a KWin script (the bubble window
    # must already exist here; flash labels are covered by windowAdded).
    # No-op on other desktops. Qt's WindowStaysOnTopHint is X11-only.
    _enforce_keep_above()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
