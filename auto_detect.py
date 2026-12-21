"""
auto_detect — window-activity auto start/stop for habit timers.

Right-click a habit square → "Auto-detect window…" lists every OPEN
window type (deduplicated by app class — four VSCode windows show up
as a single "code" entry). Pick one and the habit's timer starts by
itself whenever you TYPE in that app, and stops when you

  * cancel it manually (click the square — auto-start then stays off
    until you leave that window once, so it can't fight you), or
  * stop using the machine for `idle_seconds` (default 5 s), or
  * switch away / minimize the window (it is no longer the active
    window, so you're clearly not doing that habit right now).

Nothing is hardcoded: any habit can be paired with any window class,
the pairs live in ~/.config/pc_bubble_widget/auto_detect.json. A
habit may carry SEVERAL triggers (a konsole AND an editor project,
each with its own title rules) — the timer runs while you type in a
window that matches ANY of them.

Backends (probed in this order, silent no-op when none fits):
  * KDE/Wayland: a tiny KWin script (loaded via DBus, same trick as
    the keep-above script) pushes window-activation and minimize
    events to a DBus service this module registers; window listing
    uses a one-shot KWin script the same way. A 30 s heartbeat in
    the watcher feeds a watchdog that reinstalls the script when the
    pushes stop — a loaded-but-STOPPED script is otherwise invisible
    to isScriptLoaded and auto-detect silently goes blind.
  * X11: wmctrl -lx for the window list, xdotool polling (2 s) for
    the active window's class.

"Typing" is detected by reading the evdev devices
(/dev/input/event*) in a background thread — works on Wayland where
global input hooks don't exist; requires the user to be in the
`input` group (checked at runtime; without it the idle-stop rule is
disabled and focus alone drives the timer). Only KEYBOARD presses
(KEY_* event codes; mouse/touch buttons are BTN_* codes and never
qualify) can START a timer — clicks kept sneaking past the
"press inside the window" rule (the second click of a double-click
maximize, a submit click that closes a dialog and re-focuses the
mapped window behind it), so clicks were demoted to plain activity:
they still refresh the idle clock (a running auto timer is not
stopped while the mouse works) but they can never start one.
Presses are stamped with
the KERNEL event timestamp (each fd is switched to CLOCK_MONOTONIC —
the clock behind time.monotonic() — via EVIOCSCLOCKID, because evdev
defaults to wall-clock stamps), never with "when our thread read the
device": the
press that merely RAISES a window (alt-tab, taskbar click) is stamped
by the kernel strictly before the window manager can react to it, so
it can never masquerade as a press INSIDE the window no matter which
thread the scheduler happens to run first. The thread rescans
/dev/input periodically: keyboards and mice are re-enumerated on
every bluetooth reconnect, dock replug and suspend/resume cycle
(often with a NEW event node), and a monitor that only trusted the
startup device list eventually goes blind to the devices you
actually use — every habit then looks "idle" forever and auto-start
never fires again.
"""

import fcntl
import json
import os
import select
import struct
import subprocess
import threading
import time

from PyQt5.QtCore import QObject, QTimer, Q_CLASSINFO, pyqtSlot
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import QMenu

try:
    from PyQt5.QtDBus import (QDBusConnection, QDBusAbstractAdaptor,
                              QDBusMessage, QDBusServiceWatcher)
    HAVE_QTDBUS = True
except ImportError:          # pragma: no cover - unusual PyQt5 builds
    HAVE_QTDBUS = False

CONFIG_DIR = os.path.expanduser('~/.config/pc_bubble_widget')
CONFIG_FILE = os.path.join(CONFIG_DIR, 'auto_detect.json')
IDLE_SECONDS_DEFAULT = 5
COUNTDOWN_SECONDS_DEFAULT = 30
MANUAL_STOP_SUPPRESS_S = 5   # manual stop: auto re-arms once this much time passed

DBUS_SERVICE = 'org.pyhabits.AutoDetect'
DBUS_PATH = '/AutoDetect'
DBUS_IFACE = 'org.pyhabits.AutoDetect'

# window classes that are desktop plumbing, not "things I am doing"
NOISE_CLASSES = {
    'plasmashell', 'org.kde.plasmashell', 'kwin_wayland', 'kded6',
    'org.kde.kded6', 'xdg-desktop-portal-kde', 'xwaylandvideobridge',
    'org.kde.polkit-kde-authentication-agent-1',
}
OWN_CAPTION_PREFIX = 'Tail PC Widget'   # our bubble/flash/tip windows


def _diag_log(message):
    """
    Best-effort append-only diagnostics (CONFIG_DIR/auto_detect.log,
    capped at 256 KB). Auto-detect's failure modes are all "works at
    first, silently goes blind hours later" — without a trace the only
    symptom is "triggers stopped working". Never raises.
    """
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        path = os.path.join(CONFIG_DIR, 'auto_detect.log')
        try:
            if os.path.getsize(path) > 262144:
                with open(path, 'rb') as f:
                    tail = f.read()[131072:]
                with open(path, 'wb') as f:
                    f.write(tail)
        except OSError:
            pass
        with open(path, 'a', encoding='utf-8') as f:
            f.write('{} {}\n'.format(
                time.strftime('%Y-%m-%d %H:%M:%S'), message))
    except OSError:
        pass

# KWin watcher script: pushes the active window (class, caption,
# minimized, REASON) whenever activation/minimize state changes — and
# since v2, whenever a window's CAPTION changes too: title rules
# (only-when / except-when patterns) must re-evaluate when the same
# window renames itself, e.g. an editor whose title carries the open
# project's name. v3 tags every push with WHY it fired: a caption
# rename must refresh the title rules WITHOUT re-arming the "press
# inside the window" requirement — editors rename their window all the
# time (dirty marker, tab switches, AI edits) and each rename used to
# invalidate the user's latest keypress, silently deferring auto-start
# on busy windows (the "works sometimes, not always" bug). v4 added a
# 30 s heartbeat so the Python watchdog can tell a LIVE script from a
# loaded-but-stopped one (isScriptLoaded returns true for both — the
# "triggers stop working once the widget sat unused for hours" bug).
# v4 taught a hard lesson: KWin's engine exposes QTimer PROPERTY-style
# — setInterval() does not exist, and calling it throws, which makes
# KWin DISCARD the whole script (hooks gone, isScriptLoaded false).
# v5 sets the interval property directly and wraps the timer setup in
# try/catch so a timer-less engine degrades to event pushes only.
# Bump _V in the filename to force KWin to reload changed script content.
WATCH_V = 5
WATCH_HEARTBEAT_MS = 30000
WATCH_SCRIPT_NAME = 'pyhabits_watch_v{}'.format(WATCH_V)
WATCH_JS = '''
function push(w, reason) {
    if (!w) { callDBus("@S@", "@P@", "@I@", "ActiveWindow", "", "", true, reason); return; }
    callDBus("@S@", "@P@", "@I@", "ActiveWindow",
             String(w.resourceClass), String(w.caption),
             w.minimized === true, reason);
}
function hook(w) {
    if (!w) return;
    w.minimizedChanged.connect(function() { push(workspace.activeWindow, "minimized"); });
    w.activeChanged.connect(function() { push(workspace.activeWindow, "active"); });
    w.captionChanged.connect(function() { push(workspace.activeWindow, "caption"); });
}
workspace.windowActivated.connect(function(w) { push(w, "activated"); });
workspace.windowAdded.connect(hook);
workspace.windowList().forEach(hook);
push(workspace.activeWindow, "activated");
// v5 heartbeat — placed LAST on purpose: if the timer setup ever
// fails on some KWin build, everything above has already connected
// and the watcher still works; Python just never sees a heartbeat
// and stays on the isScriptLoaded-only watchdog rule. NB: this
// engine exposes QTimer PROPERTY-style — setInterval() does not
// exist and calling it made KWin discard the whole v4 script.
try {
    var hb = new QTimer();
    hb.interval = @H@;
    hb.timeout.connect(function() { push(workspace.activeWindow, "heartbeat"); });
    hb.start();
} catch (e) { /* no timer here — event pushes only */ }
'''

# One-shot KWin script: dumps every window's (class, caption) as JSON
# to our DBus service. Python unloads it once the answer arrives.
ENUM_SCRIPT_NAME = 'pyhabits_enum'
ENUM_JS = '''
var out = [];
workspace.windowList().forEach(function(w) {
    if (!w || w.specialWindow === true) return;
    out.push([String(w.resourceClass), String(w.caption)]);
});
callDBus("@S@", "@P@", "@I@", "WindowList", JSON.stringify(out));
'''


# ── keyboard/mouse activity (evdev; Wayland-safe, no root if in `input`) ──

EVIOCGBIT_EVTYPE = 0x80044520   # EVIOCGBIT(0, 4): supported-event-types bitmap
EVIOCSCLOCKID = 0x400445a0      # EVIOCSCLOCKID — _IOW('E', 0xa0, int), per
                                # linux/input.h: pick the event timestamp clock
EV_KEY_BIT = 0x02               # keyboards, mice, touchpads all set this

# evdev input_event on x86_64: timeval (16) + type (2) + code (2) + value (4)
_EVDEV_EVENT = struct.Struct('<QQHHi')
EVDEV_EV_KEY = 0x01             # key/button events (movement is EV_REL/EV_ABS)
EVDEV_KEY_DOWN = 1              # value 1 = press (0 = release, 2 = autorepeat)
EVDEV_KEY_CODE_MAX = 0x100      # KEY_* keyboard codes live strictly below
                                # this line; BTN_* (mouse/touch/stylus
                                # buttons) start at 0x100 — only KEY_*
                                # counts as "typing" for auto-start


def _buffer_times(data: bytes):
    """
    (last_event_ts, last_key_ts) for an evdev chunk: the kernel's
    CLOCK_MONOTONIC timestamps (same clock as time.monotonic()) of the
    newest event and of the newest KEYBOARD press — None where the
    chunk holds none. Mouse movement, releases, autorepeat and mouse/
    touch BUTTON clicks never produce a key timestamp; only a real
    KEY_* press counts as "typing in the window". Clicks were demoted
    from triggers on purpose: a click can land legitimately AFTER the
    window became active (the second click of a double-click maximize,
    a submit click that closes a dialog and re-focuses the mapped
    window behind it), so no ordering rule could ever separate a
    "starting" click from a "managing windows" click — typing can.

    The timestamps come from the KERNEL, not from when our thread got
    around to reading the device. That distinction is what makes the
    "key landed INSIDE the window" rule race-free — see
    InputActivityMonitor._loop.
    """
    size = _EVDEV_EVENT.size
    last = None
    key = None
    for off in range(0, len(data) - size + 1, size):
        sec, usec, ev_type, code, value = _EVDEV_EVENT.unpack_from(data, off)
        ts = sec + usec / 1e6
        if last is None or ts > last:
            last = ts
        if (ev_type == EVDEV_EV_KEY and value == EVDEV_KEY_DOWN
                and code < EVDEV_KEY_CODE_MAX):
            if key is None or ts > key:
                key = ts
    return last, key


class InputActivityMonitor:
    """
    Daemon thread that watches all evdev devices that can produce key
    events and timestamps the last real input. Reading evdev does not
    steal events from other readers, so this is passive and safe.

    Devices come and go: a bluetooth keyboard/mouse reconnects with a
    NEW /dev/input node after every sleep, USB docks replug, receivers
    re-enumerate. The thread therefore rescans /dev/input periodically
    (and every second once it holds no devices at all) instead of
    trusting the device list from startup day — a monitor that never
    rescans slowly goes blind to the keyboard you actually type on,
    `idle_seconds()` grows without bound and auto-detect dies of
    permanent "user is idle".
    """

    RESCAN_SECONDS = 30.0

    def __init__(self):
        self.last_activity = time.monotonic()
        # last KEYBOARD key DOWN (mouse buttons and movement never
        # count — typing is the only auto-start trigger); carries the
        # press's KERNEL CLOCK_MONOTONIC timestamp, not when our
        # thread read it — see _loop for why that is load-bearing
        self.last_key = 0.0
        self.available = False
        # None = not yet verified, True = kernel stamps are trusted
        # CLOCK_MONOTONIC, False = incomparable clock → read-time
        # stamping fallback (set once, in _loop)
        self._ts_ok = None
        self.rescan_interval = self.RESCAN_SECONDS
        self._stop_evt = threading.Event()
        self._thread = None
        self.device_count = 0         # diagnostics: watched-device count

    def start(self):
        probe = self._scan_devices()
        for fd in probe.values():
            os.close(fd)
        if not probe:
            return                      # not in `input` group — degrade
        self.available = True
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name='auto-detect-input')
        self._thread.start()

    def stop(self):
        self._stop_evt.set()            # thread closes its own fds

    def idle_seconds(self) -> float:
        return time.monotonic() - self.last_activity

    # ── internals ────────────────────────────────────────────────────────

    def _scan_devices(self):
        """Open every current key-capable event node → {path: fd}."""
        devices = {}
        try:
            names = sorted(os.listdir('/dev/input'))
        except OSError:
            return devices
        for name in names:
            if not name.startswith('event'):
                continue
            path = os.path.join('/dev/input', name)
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                buf = bytearray(4)
                fcntl.ioctl(fd, EVIOCGBIT_EVTYPE, buf, True)
                if buf[0] & EV_KEY_BIT:
                    # evdev stamps events with CLOCK_REALTIME (wall
                    # clock) by default — a DIFFERENT clock than the
                    # monotonic one focus.changed_at lives in, so raw
                    # kernel timestamps would always compare "newer"
                    # and every press would count as interaction.
                    # Switch the fd to CLOCK_MONOTONIC (kernel ≥ 3.19);
                    # if the ioctl fails, _loop's one-time domain
                    # check falls back to read-time stamping.
                    fcntl.ioctl(fd, EVIOCSCLOCKID,
                                struct.pack('i', time.CLOCK_MONOTONIC))
                    devices[path] = fd
                else:
                    os.close(fd)
            except OSError:
                # a half-probed device must never leak its fd — the
                # rescan runs every 30 s for the process's whole life
                try:
                    os.close(fd)
                except OSError:
                    pass
        return devices

    def _loop(self):
        fds = {}                        # fd -> device path
        next_rescan = 0.0               # scan immediately on entry
        try:
            while not self._stop_evt.is_set():
                now = time.monotonic()
                if now >= next_rescan or not fds:
                    next_rescan = now + self.rescan_interval
                    self._merge_scan(fds)
                if not fds:
                    self._stop_evt.wait(1.0)    # nothing to watch — retry
                    continue
                try:
                    ready, _, _ = select.select(list(fds), [], [], 1.0)
                except (OSError, ValueError):
                    # an fd went bad underneath us — rebuild, don't die
                    self._close_all(fds)
                    continue
                for fd in ready:
                    try:
                        data = os.read(fd, 8192)
                        if data:
                            # stamp with the KERNEL event time, not read
                            # time (the raising keystroke and the window's
                            # activation signal travel two independent
                            # paths — this thread vs KWin → DBus → the Qt
                            # main thread — and read-time stamping made
                            # which landed first a scheduler race). The
                            # kernel stamps the keystroke before the
                            # window manager can even see it, and
                            # focus.changed_at is only set once the
                            # activation has reached us, so the alt-tab
                            # keystroke that RAISED the window always
                            # compares older than changed_at BY
                            # CONSTRUCTION; a genuine keystroke inside the
                            # window (a human reaction time later) still
                            # beats it. Mouse buttons never reach last_key
                            # at all — see _buffer_times.
                            last_ts, key_ts = _buffer_times(data)
                            now = time.monotonic()
                            if self._ts_ok is None and last_ts is not None:
                                # one-time clock-domain check: only trust
                                # kernel stamps when they actually live in
                                # the monotonic clock (EVIOCSCLOCKID worked)
                                self._ts_ok = abs(last_ts - now) < 5.0
                            if self._ts_ok is not False:
                                self.last_activity = (last_ts
                                                      if last_ts is not None
                                                      else now)
                                if key_ts is not None:
                                    self.last_key = key_ts
                            else:
                                # incomparable clock — old read-time
                                # stamping (rare; keeps the feature alive)
                                self.last_activity = now
                                if key_ts is not None:
                                    self.last_key = now
                    except OSError:     # device vanished — drop it
                        self._drop(fds, fd)
        except Exception as exc:
            # a dead input thread is the other half of "triggers stop
            # working after a while" — never let it die without a trace
            _diag_log('input monitor CRASHED: {!r}'.format(exc))
            raise
        finally:
            _diag_log('input monitor thread exited ({} devices watched)'
                      .format(len(fds)))
            self._close_all(fds)

    def _merge_scan(self, fds):
        """Add devices that appeared, drop paths that disappeared."""
        fresh = self._scan_devices()
        watched = set(fds.values())
        for path, fd in fresh.items():
            if path in watched:
                os.close(fd)            # already watching this node
            else:
                fds[fd] = path
        for fd, path in list(fds.items()):
            if path not in fresh:
                self._drop(fds, fd)
        now_paths = set(fds.values())
        if now_paths != watched:
            # device churn is normal (BT reconnects, resume) but the
            # log must show it — a keyboard that vanished and never
            # came back is a classic silent-blindness cause
            added = ' '.join('+' + p for p in sorted(now_paths - watched))
            removed = ' '.join('-' + p for p in sorted(watched - now_paths))
            _diag_log('input devices {} → {}: {}'.format(
                len(watched), len(now_paths),
                ' '.join(x for x in (added, removed) if x)))
        self.device_count = len(now_paths)

    @staticmethod
    def _drop(fds, fd):
        fds.pop(fd, None)
        try:
            os.close(fd)
        except OSError:
            pass

    @staticmethod
    def _close_all(fds):
        for fd in list(fds):
            fds.pop(fd, None)
            try:
                os.close(fd)
            except OSError:
                pass


class _FocusTracker:
    """
    Remembers the active window's IDENTITY — not just its class, so
    cycling between two windows of the same app (same taskbar icon,
    same class) still counts as a focus change and re-arms the
    "must press something inside it afterwards" rule.
    """

    def __init__(self):
        self.key = None
        self.changed_at = time.monotonic()

    def update(self, cls, minimized, caption='', force=False):
        key = (cls or None, bool(minimized), caption)
        if force or key != self.key:
            self.key = key
            self.changed_at = time.monotonic()
            return True
        return False


# ── KDE / KWin backend (Wayland and X11 sessions of KDE) ──────────────────

if HAVE_QTDBUS:
    # PyQt5 builds differ on where the combined watch-mode flag lives
    # (flat enum on some, scoped on others); OR-ing the two base flags
    # is portable across all of them.
    _WATCH_REG_AND_UNREG = (QDBusServiceWatcher.WatchForRegistration
                            | QDBusServiceWatcher.WatchForUnregistration)

    class _AutoDetectAdaptor(QDBusAbstractAdaptor):
        """DBus surface KWin scripts call into."""

        Q_CLASSINFO("D-Bus Interface", DBUS_IFACE)

        def __init__(self, backend):
            super().__init__(backend)
            self._backend = backend

        @pyqtSlot(str)
        def WindowList(self, payload):
            self._backend._on_window_list(payload)

        @pyqtSlot(str, str, bool, str)
        def ActiveWindow(self, cls, caption, minimized, reason):
            self._backend._on_active(cls, caption, minimized, reason)


class _KWinBackend(QObject):
    """
    Talks to KWin over the session bus: a resident watcher script
    pushes active-window events; a one-shot script answers window
    enumeration. Both scripts live in CONFIG_DIR.

    Self-healing: KWin restarts (crash, update, --replace) silently
    unload the watcher script, and a loaded script can also be stopped
    without being unloaded. A service watcher reinstalls the script
    the moment KWin reappears on the bus, and a slow watchdog polls
    `isScriptLoaded` and reinstalls it if it went missing. Reinstalling
    re-pushes the current active window, so state re-syncs itself.
    The v5 script additionally pings a heartbeat every 30 s: once a
    heartbeat has arrived, the watchdog treats push silence longer
    than two intervals as "script stopped while still loaded" and
    reinstalls it — isScriptLoaded alone cannot see that failure mode
    (the "auto-detect goes blind after the widget sat unused for
    hours" bug).
    """

    WATCHDOG_MS = 60000

    def __init__(self, controller):
        super().__init__(controller)
        self.active_class = None
        self.active_caption = ''    # title rules match against this
        self.active_minimized = False
        self.focus = _FocusTracker()
        # liveness bookkeeping for the watchdog: ANY watcher push
        # stamps last_push_at; the script's 30 s heartbeat pings (v4)
        # flip _heartbeat_seen, after which push silence means the
        # script died even though KWin still lists it as loaded
        self.last_push_at = time.monotonic()
        self._heartbeat_seen = False
        self._bus = QDBusConnection.sessionBus()
        self._enum_cb = None
        self._enum_timer = QTimer(self)
        self._enum_timer.setSingleShot(True)
        self._enum_timer.timeout.connect(self._enum_timeout)
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(self.WATCHDOG_MS)
        self._watchdog.timeout.connect(self._watchdog_tick)
        self._kwin_watcher = None
        _AutoDetectAdaptor(self)
        if not self._bus.registerService(DBUS_SERVICE):
            raise RuntimeError('DBus service name taken: ' + DBUS_SERVICE)
        if not self._bus.registerObject(DBUS_PATH, self):
            raise RuntimeError('DBus object path taken: ' + DBUS_PATH)

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self):
        self._install_watch_script()
        self._watchdog.start()
        # KWin restarts (crash, Plasma update, --replace) unload our
        # watcher script with it — reinstall the moment KWin is back.
        self._kwin_watcher = QDBusServiceWatcher(
            'org.kde.KWin', self._bus, _WATCH_REG_AND_UNREG, self)
        self._kwin_watcher.serviceRegistered.connect(
            lambda _name: self._install_watch_script())

    def stop(self):
        self._watchdog.stop()
        if self._kwin_watcher is not None:
            self._kwin_watcher.deleteLater()
            self._kwin_watcher = None
        self._scripting('unloadScript', WATCH_SCRIPT_NAME)
        self._scripting('unloadScript', ENUM_SCRIPT_NAME)
        self._bus.unregisterObject(DBUS_PATH)
        self._bus.unregisterService(DBUS_SERVICE)

    def _install_watch_script(self):
        watch_js = os.path.join(CONFIG_DIR,
                                'auto_detect_watch_v{}.js'.format(WATCH_V))
        try:
            with open(watch_js, 'w', encoding='utf-8') as f:
                f.write(_fill_js(WATCH_JS))
        except OSError:
            return
        self._scripting('unloadScript', WATCH_SCRIPT_NAME)
        # older widget builds left their watcher loaded under a
        # versioned name; a stale v2 would keep calling the old
        # 3-argument DBus signature into our new 4-argument adaptor
        for old_v in range(1, WATCH_V):
            self._scripting('unloadScript',
                            'pyhabits_watch_v{}'.format(old_v))
        self._scripting('loadScript', watch_js, WATCH_SCRIPT_NAME)
        self._scripting('start')    # script pushes active window on load
        _diag_log('watcher script v{} installed'.format(WATCH_V))
        self._heartbeat_seen = False   # demand fresh heartbeat proof

    def _watchdog_tick(self):
        """
        Reinstall the watcher script when KWin no longer has it — or
        when it stopped PUSHING. isScriptLoaded cannot see the second
        failure mode: KWin keeps a STOPPED script "loaded" (script
        engine crash, scripting-console stop, internal Plasma
        cleanup), and from then on no active-window push ever arrives
        again — auto-detect goes blind on the window side while
        everything else looks alive. The v5 script pings a heartbeat
        every WATCH_HEARTBEAT_MS; once a heartbeat has been seen, a
        push silence longer than two intervals means the script is
        dead even though it is still 'loaded'.
        """
        now = time.monotonic()
        if (self._heartbeat_seen
                and now - self.last_push_at
                > 2 * WATCH_HEARTBEAT_MS / 1000):
            _diag_log('watchdog: no pushes for {:.0f}s '
                      '(script stopped while loaded?) — reinstalling'
                      .format(now - self.last_push_at))
            self._install_watch_script()
            return
        msg = QDBusMessage.createMethodCall(
            'org.kde.KWin', '/Scripting', 'org.kde.kwin.Scripting',
            'isScriptLoaded')
        msg.setArguments([WATCH_SCRIPT_NAME])
        try:
            reply = self._bus.call(msg, 2000)
        except Exception:
            return
        if reply.type() == QDBusMessage.ReplyMessage:
            args = reply.arguments()
            if args and not args[0]:
                _diag_log('watchdog: script no longer loaded — '
                          'reinstalling')
                self._install_watch_script()

    # ── window enumeration (async — arrives via DBus) ────────────────────

    def request_windows(self, callback):
        self._enum_cb = callback
        enum_js = os.path.join(CONFIG_DIR, 'auto_detect_enum.js')
        with open(enum_js, 'w', encoding='utf-8') as f:
            f.write(_fill_js(ENUM_JS))
        self._scripting('unloadScript', ENUM_SCRIPT_NAME)
        self._scripting('loadScript', enum_js, ENUM_SCRIPT_NAME)
        self._scripting('start')
        self._enum_timer.start(3000)    # KWin never answered → give up

    def _on_window_list(self, payload):
        if self._enum_cb is None:
            return
        self._enum_timer.stop()
        cb, self._enum_cb = self._enum_cb, None
        QTimer.singleShot(0, lambda: self._scripting(
            'unloadScript', ENUM_SCRIPT_NAME))   # not from inside the slot
        try:
            rows = json.loads(payload)
            cb([(str(c), str(t)) for c, t in rows])
        except (ValueError, TypeError):
            cb([])

    def _enum_timeout(self):
        if self._enum_cb is not None:
            cb, self._enum_cb = self._enum_cb, None
            self._scripting('unloadScript', ENUM_SCRIPT_NAME)
            cb([])

    # ── active window events ─────────────────────────────────────────────

    def _on_active(self, cls, caption, minimized, reason=''):
        # A caption-only push (reason 'caption') refreshes the title
        # the rules match against but must NOT re-arm the "press inside
        # the window" requirement — the user never left the window just
        # because it renamed itself. 'activated' always re-arms: a new
        # window took focus, so the press that raised it may not count
        # as interacting with it. 'heartbeat' (the v5 watcher's 30 s
        # liveness ping) refreshes the tracked state like 'caption' —
        # no re-arm — and proves the script is alive. ANY push stamps
        # last_push_at, the watchdog's death detector.
        self.active_class = cls or None
        self.active_caption = caption or ''
        self.active_minimized = bool(minimized)
        self.last_push_at = time.monotonic()
        if reason == 'heartbeat':
            self._heartbeat_seen = True
        if reason not in ('caption', 'heartbeat'):
            self.focus.update(cls, bool(minimized), caption,
                              force=(reason == 'activated'))

    # ── helpers ──────────────────────────────────────────────────────────

    def _scripting(self, member, *args):
        msg = QDBusMessage.createMethodCall(
            'org.kde.KWin', '/Scripting', 'org.kde.kwin.Scripting', member)
        msg.setArguments(list(args))
        try:
            self._bus.call(msg, 3000)
        except Exception:
            pass


# ── plain X11 backend (wmctrl + xdotool; non-KDE or KWin DBus refused) ────

class _X11Backend(QObject):
    """
    Polls the active window's class with xdotool every 2 s; enumerates
    windows with wmctrl -lx. Minimized windows are never the active
    window on X11, so "not active" already covers the minimize rule.
    """

    POLL_MS = 2000

    def __init__(self, controller):
        super().__init__(controller)
        self.active_class = None
        self.active_caption = ''    # title rules match against this
        self.active_minimized = False
        self.focus = _FocusTracker()
        self._active_wid = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)

    def start(self):
        self._timer.start(self.POLL_MS)
        self._poll()

    def stop(self):
        self._timer.stop()

    def request_windows(self, callback):
        rows = []
        out = _run(['wmctrl', '-lx'])
        if out is not None:
            for line in out.splitlines():
                parts = line.split(None, 3)
                if len(parts) < 4:
                    continue
                wm_class = parts[2]
                cls = wm_class.rsplit('.', 1)[-1]
                if cls:
                    rows.append((cls, parts[3]))
        QTimer.singleShot(0, lambda: callback(rows))

    def _poll(self):
        out = _run(['xdotool', 'getactivewindow'])
        wid = out.strip() if out is not None else None
        if not wid:
            return
        if wid != self._active_wid:
            self._active_wid = wid
            self.focus.update(None, False, wid)   # any switch re-arms
        out = _run(['xdotool', 'getwindowclassname', wid])
        self.active_class = out.strip() or None if out is not None else None
        name = _run(['xdotool', 'getwindowname', wid])
        if name is not None:
            self.active_caption = name.strip()


# ── mapping rules ──────────────────────────────────────────────────────────

class MappingRule:
    """
    ONE trigger of a habit's auto-detect mapping — a habit may hold
    several (see AutoDetectController), and ANY of them matching the
    active window runs the timer. The window CLASS is the base match;
    optional title-substring refinements sharpen it so the same app
    can drive different habits:

      title_matches     ONLY windows whose caption contains one of these
                        trigger the habit ("Writing" only for the one
                        VSCode window whose title names the writing
                        project)
      title_exceptions  windows whose caption contains one of these
                        never trigger it ("Programming" for every code
                        window EXCEPT that writing project)

    Patterns are case-insensitive substrings of the window caption —
    simple, predictable, and exactly discriminating enough for "which
    project is this editor window open on".
    """

    def __init__(self, window_class, title_matches=None, title_exceptions=None):
        self.window_class = (window_class or '').strip()
        self.title_matches = [str(p).strip() for p in (title_matches or [])
                              if str(p).strip()]
        self.title_exceptions = [str(p).strip() for p in (title_exceptions or [])
                                 if str(p).strip()]

    def matches(self, window_class, caption):
        """True when the active window (class, caption) fires this rule."""
        if not self.window_class:
            return False
        if (window_class or '').casefold() != self.window_class.casefold():
            return False
        cap = (caption or '').casefold()
        if any(p.casefold() in cap for p in self.title_exceptions):
            return False
        if self.title_matches and not any(
                p.casefold() in cap for p in self.title_matches):
            return False
        return True

    def describe(self):
        """Human summary for menus and flash labels."""
        text = self.window_class or '(no window)'
        if self.title_matches:
            text += ' titled "{}"'.format('" or "'.join(self.title_matches))
        if self.title_exceptions:
            text += ' (except "{}")'.format(
                '", "'.join(self.title_exceptions))
        return text

    def to_json(self):
        data = {'class': self.window_class}
        if self.title_matches:
            data['title_matches'] = list(self.title_matches)
        if self.title_exceptions:
            data['title_exceptions'] = list(self.title_exceptions)
        return data

    @classmethod
    def from_json(cls, raw):
        """Reads both the legacy plain-string form and the rule dict."""
        if isinstance(raw, str):
            return cls(raw)
        if isinstance(raw, dict):
            return cls(raw.get('class') or raw.get('window_class') or '',
                       raw.get('title_matches'), raw.get('title_exceptions'))
        return cls('')

    def __str__(self):
        return self.describe()


def rules_from_json(raw):
    """
    A habit's trigger list from the config file — reads every form the
    file has ever held:

      "code"                      legacy: a bare window class
      {"class": "code", ...}      one rule dict
      [{"class": "code", ...}]    current: several triggers

    Rules without a window class are dropped; an empty list means the
    habit has no triggers at all.
    """
    items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    rules = []
    for item in items:
        rule = MappingRule.from_json(item)
        if rule.window_class:
            rules.append(rule)
    return rules


def rules_to_json(rules):
    """The config form of a habit's trigger list — always a JSON list."""
    return [rule.to_json() for rule in (rules or [])
            if isinstance(rule, MappingRule)]


# ── controller: mappings, persistence, the start/stop state machine ───────

class AutoDetectController(QObject):
    """
    Owns every habit's trigger list — a non-empty list of MappingRule
    (window class + optional title refinements) per habit — and decides
    every second whether each mapped habit's timer should run. ANY of a
    habit's rules matching the active window counts as "focused", so
    one habit can follow the same work across several programs:

      run  ⇔  target window is the ACTIVE window (not minimized)
               AND a KEYSTROKE landed INSIDE it after it became
               active — mouse movement, releases, CLICKS of any kind
               (buttons never qualify: the second click of a
               double-click maximize or a submit click that re-focuses
               the mapped window land legitimately after activation),
               and the input that merely RAISED the window (alt-tab,
               taskbar click, cycling its icon) never start the
               timer — and keeps running while input continues within
               `idle_seconds`.

    Timers the controller started itself it also stops itself; timers
    the user started manually are never auto-stopped. A manual stop
    only suppresses auto-start briefly — until the window it happened
    in loses focus (ANY real window switch counts, even to another
    window of the same app/class) or MANUAL_STOP_SUPPRESS_S passes;
    the square's A chip is the lasting opt-out.
    """

    TICK_MS = 1000

    def __init__(self, is_running, on_start, on_stop, on_info,
                 habits_provider=None):
        """
        Callbacks (all called on the Qt main thread):
          is_running(habit) -> bool     is a timer running for habit?
          on_start(habit)                start it now (auto)
          on_stop(habit)                 stop it now (auto)
          on_info(message)               transient status text
          habits_provider() -> set       habit names that have squares
        """
        super().__init__()
        self._is_running = is_running
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_info = on_info
        self._habits = habits_provider or (lambda: set())
        self._mappings = {}          # habit -> [MappingRule, ...] (non-empty)
        self._idle_seconds = IDLE_SECONDS_DEFAULT
        self._countdown_seconds = COUNTDOWN_SECONDS_DEFAULT
        self._auto_started = set()   # habits whose timer WE started
        self._auto_stopped_at = {}   # habit → when WE requested the stop
        # manual stop → (stop_time, focus.changed_at then): lifted by a
        # REAL window switch (any activation — even another window of
        # the same class), by leaving the mapped windows entirely, or
        # by MANUAL_STOP_SUPPRESS_S elapsing (a fresh press then
        # re-starts it)
        self._suppress = {}
        # habits whose mapping is PAUSED via the square's A chip: auto
        # neither starts nor stops their timer (a running one — even one
        # WE started — simply becomes manual and keeps running)
        self._auto_disabled = set()
        # running MANUAL timers to adopt as ours the moment their mapped
        # window is (or next becomes) focused — arming auto on a manual
        # timer must not stop it before the user even enters the window
        self._adopt_pending = set()
        self._backend = None
        self._input = InputActivityMonitor()
        self._tick_timer = QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._last_alive_log = 0.0     # diagnostics: _tick liveness
        self._load_config()

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self):
        self._input.start()
        self._backend = self._make_backend()
        if self._backend is not None:
            self._backend.start()
        if self._mappings and not self._input.available:
            self._on_info('auto-detect: no input devices — '
                          'idle stop disabled')
        self._tick_timer.start(self.TICK_MS)
        _diag_log('controller started: {} mappings, backend={}, '
                  'input available={}'.format(
                      len(self._mappings),
                      type(self._backend).__name__
                      if self._backend is not None else None,
                      self._input.available))

    def stop(self):
        self._tick_timer.stop()
        self._input.stop()
        if self._backend is not None:
            self._backend.stop()
            self._backend = None

    def _make_backend(self):
        if HAVE_QTDBUS:
            bus = QDBusConnection.sessionBus()
            if bus.isConnected() and _service_registered(bus, 'org.kde.KWin'):
                try:
                    return _KWinBackend(self)
                except Exception:
                    pass
        if _run(['wmctrl', '-m']) is not None and \
                _run(['xdotool', 'version']) is not None:
            return _X11Backend(self)
        return None

    # ── mappings / persistence ───────────────────────────────────────────

    def mapping_for(self, habit):
        """
        The habit's triggers — a non-empty list of MappingRule, ANY of
        which matching the active window runs the timer — or None when
        the habit has none.
        """
        return self._mappings.get(habit)

    def auto_enabled(self, habit):
        """
        True when the habit has a mapping AND its A-chip toggle is
        armed (auto starts and stops its timer). False when paused;
        unmapped habits have no toggle state at all.
        """
        return habit in self._mappings and habit not in self._auto_disabled

    def set_auto_enabled(self, habit, enabled):
        """
        The square's A chip: pause/arm auto for one habit WITHOUT
        touching its mapping.

        Pausing: a timer auto started keeps running — it simply becomes
        manual, so leaving the window no longer stops it.
        Arming: a running MANUAL timer is adopted as ours the moment
        its window is (or next becomes) focused, so auto stops it
        again when the user leaves — switching a manual session over
        to auto must not kill it before the user even enters the
        program.
        """
        if habit not in self._mappings:
            return
        if enabled:
            self._auto_disabled.discard(habit)
            self._suppress.pop(habit, None)
            if self._is_running(habit):
                self._adopt_pending.add(habit)
        else:
            self._auto_disabled.add(habit)
            self._auto_started.discard(habit)
            self._adopt_pending.discard(habit)
            self._suppress.pop(habit, None)
        self._save_config()

    def adopt_restored(self, running_habits):
        """
        After a widget restart, _load_state() restores running timers the
        controller has never heard of: they sit in neither _auto_started
        (so idle/blur never stops them) nor the resume branch (which
        demands the timer NOT be running). Re-own every restored timer
        whose habit is mapped and not A-chip-paused: the next tick then
        stops it exactly as if auto had started it — no focus demanded,
        because the window being unfocused NOW is itself the stop
        condition. Habits paused via the A chip stay manual.
        """
        for habit in running_habits:
            if (habit in self._mappings
                    and habit not in self._auto_disabled
                    and self._is_running(habit)):
                self._auto_started.add(habit)
                self._auto_stopped_at.pop(habit, None)

    def mapped_classes(self, habit):
        """
        Casefolded window classes of the habit's triggers — the quick
        picker ticks every entry the habit already reacts to.
        """
        return {rule.window_class.casefold()
                for rule in self._mappings.get(habit) or []
                if rule.window_class}

    def matched_rule(self, habit):
        """
        The habit's rule that matches the active window RIGHT NOW — the
        trigger that started (or keeps running) its timer — or None.
        """
        return self._active_match(self._mappings.get(habit) or [])

    def active_window(self):
        """(class, caption) of the window currently active — rule tester."""
        if self._backend is None:
            return ('', '')
        return ((self._backend.active_class or ''),
                getattr(self._backend, 'active_caption', '') or '')

    def idle_seconds(self):
        """Idle threshold before a mapped habit's countdown starts."""
        return self._idle_seconds

    def countdown_seconds(self):
        """Visible countdown length before an auto-stop finalizes."""
        return self._countdown_seconds

    def set_idle_seconds(self, seconds):
        if isinstance(seconds, (int, float)) and seconds > 0:
            self._idle_seconds = int(seconds)
            self._save_config()

    def set_countdown_seconds(self, seconds):
        if isinstance(seconds, (int, float)) and seconds > 0:
            self._countdown_seconds = int(seconds)
            self._save_config()

    def set_mapping(self, habit, window_class):
        self.set_rule(habit, MappingRule(window_class))

    def set_rule(self, habit, rule):
        """
        Replaces ALL of the habit's triggers with this single rule (the
        quick picker's path for a habit that has none yet); invalid
        input changes nothing.
        """
        if not isinstance(rule, MappingRule) or not rule.window_class:
            return
        self.set_rules(habit, [rule])

    def set_rules(self, habit, rules):
        """
        Installs the habit's full trigger list — every rule that has a
        window class, in order. A habit left without a single valid
        rule is simply unmapped.
        """
        valid = [rule for rule in (rules or [])
                 if isinstance(rule, MappingRule) and rule.window_class]
        if not valid:
            self.clear_mapping(habit)
            return
        self._mappings[habit] = valid
        self._suppress.pop(habit, None)
        self._auto_disabled.discard(habit)   # a fresh mapping starts armed
        self._save_config()

    def clear_mapping(self, habit):
        if self._mappings.pop(habit, None) is not None:
            # a timer we auto-started keeps running, but becomes manual
            self._auto_started.discard(habit)
            self._auto_disabled.discard(habit)
            self._adopt_pending.discard(habit)
            self._save_config()

    def _load_config(self):
        try:
            with open(CONFIG_FILE) as f:
                data = json.load(f)
            # every historical form loads: "class" string, single rule
            # dict, or the current list of rule dicts
            loaded = {}
            for habit, raw in (data.get('mappings') or {}).items():
                rules = rules_from_json(raw)
                if rules:
                    loaded[str(habit)] = rules
            self._mappings = loaded
            idle = data.get('idle_seconds')
            if isinstance(idle, (int, float)) and idle > 0:
                self._idle_seconds = int(idle)
            countdown = data.get('countdown_seconds')
            if isinstance(countdown, (int, float)) and countdown > 0:
                self._countdown_seconds = int(countdown)
            paused = data.get('auto_disabled')
            if isinstance(paused, list):
                # only habits that still have a mapping stay paused
                self._auto_disabled = {str(h) for h in paused
                                       if str(h) in self._mappings}
        except (OSError, ValueError):
            pass

    def _save_config(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_FILE + '.tmp', 'w') as f:
                json.dump({'idle_seconds': self._idle_seconds,
                           'countdown_seconds': self._countdown_seconds,
                           'auto_disabled': sorted(self._auto_disabled),
                           'mappings': {h: rules_to_json(rules)
                                        for h, rules in self._mappings.items()}},
                      f, indent=1)
            os.replace(CONFIG_FILE + '.tmp', CONFIG_FILE)
        except OSError:
            pass

    # ── window enumeration for the picker ────────────────────────────────

    def request_windows(self, callback):
        """
        callback([(class, count, sample_caption), ...]) — open window
        types, deduplicated, noise filtered, alphabetically sorted.
        """
        def with_rows(rows):
            callback(self._dedup(rows))
        if self._backend is None:
            callback([])
        else:
            self._backend.request_windows(with_rows)

    def request_raw_windows(self, callback):
        """
        callback([(class, caption), ...]) — every open window INDIVIDUALLY
        (noise filtered, not deduplicated): the rule editor's "pick this
        very window" list, where the caption is what names the project.
        """
        def with_rows(rows):
            callback([(c, t) for c, t in rows
                      if c and c.casefold() not in NOISE_CLASSES
                      and not t.startswith(OWN_CAPTION_PREFIX)])
        if self._backend is None:
            callback([])
        else:
            self._backend.request_windows(with_rows)

    @staticmethod
    def _dedup(rows):
        merged = {}                   # casefolded class -> [n, display, sample]
        for cls, caption in rows:
            if (not cls or cls.casefold() in NOISE_CLASSES
                    or caption.startswith(OWN_CAPTION_PREFIX)):
                continue
            key = cls.casefold()
            entry = merged.setdefault(key, [0, cls, ''])
            entry[0] += 1
            if not entry[2] and caption:
                entry[2] = caption
        return sorted((disp, n, sample)
                      for n, disp, sample in merged.values())

    # ── interaction with the widget ──────────────────────────────────────

    def note_manual_toggle(self, habit, started):
        """
        The user clicked the square. A manual STOP of a mapped habit
        suppresses auto-start for a moment — otherwise typing on would
        instantly re-start what was cancelled. The suppress lifts as
        soon as the window the stop happened in loses focus (any real
        window switch, even to another window of the SAME class —
        switching projects inside the same editor must re-arm auto),
        or after MANUAL_STOP_SUPPRESS_S.
        """
        if not started:
            self._auto_started.discard(habit)
            self._adopt_pending.discard(habit)
            if habit in self._mappings:
                # (when the stop happened, focus identity then) —
                # _tick lifts the suppress on a focus change newer
                # than that, or once it has simply aged out
                self._suppress[habit] = (
                    time.monotonic(),
                    self._backend.focus.changed_at
                    if self._backend is not None else 0.0)
                # input at stop time must not count as the keystroke
                # that re-qualifies the window (same rule as our own
                # auto-stops); clicks can't anyway — keys only
                self._auto_stopped_at[habit] = time.monotonic()

    # ── the state machine ────────────────────────────────────────────────

    def _active_match(self, rules):
        """
        The first of `rules` that matches the active window right now
        (focused and not minimized), or None. The one place that turns
        a window into "this habit is being worked on", shared by the
        tick loop and the start flash's trigger label.
        """
        if self._backend is None:
            return None
        cls = (self._backend.active_class or '').casefold()
        if not cls or self._backend.active_minimized:
            return None
        caption = getattr(self._backend, 'active_caption', '') or ''
        for rule in rules:
            if rule.matches(cls, caption):
                return rule
        return None

    def _tick(self):
        now = time.monotonic()
        if now - self._last_alive_log >= 300.0:
            # periodic liveness snapshot: "triggers stopped working
            # after hours" becomes diagnosable from the log alone — a
            # stale cls means the KWin watcher died, a growing idle
            # means the input monitor went blind, a missing line means
            # _tick itself stopped firing
            self._last_alive_log = now
            _diag_log('tick-alive: cls={} idle={:.0f}s key_age={:.0f}s '
                      'devs={} mappings={}'.format(
                          self._backend.active_class
                          if self._backend is not None else None,
                          self._input.idle_seconds(),
                          now - self._input.last_key,
                          self._input.device_count,
                          len(self._mappings)))
        if not self._mappings or self._backend is None:
            return
        user_active = (self._input.idle_seconds() <= self._idle_seconds
                       if self._input.available else True)
        # a KEYBOARD press must land INSIDE the focused window, AFTER
        # it became active: mouse movement, button releases, CLICKS
        # (buttons never reach last_key) and the keystroke that merely
        # raised the window (alt-tab) never satisfy this. last_key
        # carries the keystroke's KERNEL timestamp, so the raising
        # keystroke — stamped by the kernel before KWin could react —
        # always compares older than changed_at (stamped only once the
        # activation reached us); no thread-scheduling race can flip
        # that order
        interacted = (
            self._input.last_key > self._backend.focus.changed_at
            if self._input.available else True)
        known = self._habits()
        for habit, rules in list(self._mappings.items()):
            if habit not in known or habit in self._auto_disabled:
                continue
            # ANY of the habit's triggers matching the focused window
            # counts: switching straight from one trigger window to
            # another (terminal → editor project) keeps the same
            # session running, only a window no rule covers stops it
            focused = self._active_match(rules) is not None
            if habit in self._suppress:
                stop_at, focus_at = self._suppress[habit]
                if (not focused
                        # a REAL window switch followed the manual
                        # stop — even to another window of the SAME
                        # class (same app, another project): that
                        # window lost focus once, so auto re-arms
                        or self._backend.focus.changed_at > focus_at
                        # or the stop simply aged out: a keystroke
                        # after it means the user is working in the
                        # window again and the session should be back
                        or time.monotonic() - stop_at
                        >= MANUAL_STOP_SUPPRESS_S):
                    self._suppress.pop(habit, None)
            if habit in self._adopt_pending:
                # arming auto on a running manual timer: adopt it as
                # ours once its window is focused — no press demanded,
                # the user asked for the takeover explicitly. A timer
                # that ended meanwhile leaves nothing to adopt.
                if not self._is_running(habit):
                    self._adopt_pending.discard(habit)
                elif focused:
                    self._adopt_pending.discard(habit)
                    self._auto_started.add(habit)
                    self._auto_stopped_at.pop(habit, None)
            if habit in self._auto_started:
                if not focused or not user_active:
                    self._auto_started.discard(habit)
                    self._auto_stopped_at[habit] = time.monotonic()
                    self._on_stop(habit)
            else:
                # resuming after OUR idle stop demands a keystroke
                # AFTER that stop: mere mouse movement (or clicking)
                # refreshes `user_active` and must NOT swallow the
                # visible countdown before the user can click it
                resumed = (self._input.last_key >
                           self._auto_stopped_at.get(habit, 0.0)
                           if self._input.available else True)
                if (focused and user_active and interacted and resumed
                        and habit not in self._suppress
                        and not self._is_running(habit)):
                    self._auto_started.add(habit)
                    self._auto_stopped_at.pop(habit, None)
                    self._on_start(habit)


# ── picker popup ───────────────────────────────────────────────────────────

def open_window_picker(controller, habit_name, on_chosen, pos=None):
    """
    Lists the currently open window types (deduplicated) in a popup
    menu at the cursor; picking one calls on_chosen(window_class).
    Enumeration is async (KWin answers over DBus), so the menu opens
    a moment after the click — the event loop must be free for that.
    """
    def deliver(windows):
        menu = QMenu()
        menu.setToolTipsVisible(True)
        head = menu.addAction('Auto-detect for {}'.format(habit_name))
        head.setEnabled(False)
        menu.addSeparator()
        current = controller.mapped_classes(habit_name)
        if not windows:
            na = menu.addAction('(no windows could be listed)')
            na.setEnabled(False)
        else:
            for cls, count, sample in windows:
                label = cls + (' — {} windows'.format(count)
                               if count > 1 else '')
                if cls.casefold() in current:
                    label = '✓ ' + label
                act = menu.addAction(label)
                if sample:
                    act.setToolTip(sample[:100])
                act.triggered.connect(
                    lambda _=False, c=cls: on_chosen(c))
        menu.addSeparator()
        menu.addAction('Cancel')
        menu.exec_(pos if pos is not None else QCursor.pos())

    controller.request_windows(deliver)


# ── small helpers ──────────────────────────────────────────────────────────

def _fill_js(template):
    return (template
            .replace('@S@', DBUS_SERVICE)
            .replace('@P@', DBUS_PATH)
            .replace('@I@', DBUS_IFACE)
            .replace('@H@', str(WATCH_HEARTBEAT_MS)))


def _run(cmd):
    """subprocess.run that returns stdout, or None on any failure."""
    try:
        r = subprocess.run(cmd, check=False, capture_output=True, timeout=5)
        return r.stdout.decode('utf-8', 'replace') if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _service_registered(bus, name):
    msg = QDBusMessage.createMethodCall(
        'org.freedesktop.DBus', '/', 'org.freedesktop.DBus', 'NameHasOwner')
    msg.setArguments([name])
    reply = bus.call(msg, 2000)
    args = reply.arguments()
    return bool(args and args[0])
