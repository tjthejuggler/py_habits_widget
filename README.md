# py_habits_widget

A PyQt5 desktop widget for the **Tail Habit Tracker**, mirroring the Android app's `HabitGridScreen` layout.

> **2026-12-24 — Square colours come from the Tail Bridge, not Syncthing.**
> The bubble painted each square from the Syncthing-synced
> `~/habitsdb/habitsdb.txt`. When Syncthing on the phone stopped (it did
> not come back after a reboot on 2026-12-22), PC sessions still reached
> the phone and were acked, but the squares stayed red for days. The phone
> now pushes what the squares need over the bridge itself:
> `POST /api/v1/pc_widget/today` carries today's raw values of the widget
> habits and their `minutes:` / `secondary_value*` slots (sent right after
> the bubble service applies PC events, and every 5 min otherwise), and
> the config push carries the last inputs the PC used to dig out of
> Syncthing backups (`minutes_fallback`, `secondary_fallback`,
> `disabled`). The widget polls the snapshot with the config poll (20 s)
> and a few seconds after an ack; `HabitStats` overlays it onto today's
> values when it is for today and not older than the habitsdb copy.
> `habitsdb.txt` now only supplies history (week/month averages) and
> habits the phone has not pushed. Requires the updated Tail app on the
> phone and bridge_server.py restarted; an older phone app leaves the
> Syncthing behaviour in place.

> **2026-09-13 — Tail bridge crash-loop fixed (widget was fine).** The tail
> bubble widget went dark because nothing was listening on `127.0.0.1:8001`:
> `tailscale serve` makes root `tailscaled` bind ports 8000/8001 on the
> Tailscale IPs (forwarding tailnet traffic to loopback), so uvicorn's
> `--host 0.0.0.0` failed with EADDRINUSE and both `tail-bridge` and
> `garmin-proxy` crash-looped under the supervisor. Fix: bind loopback-only
> (`127.0.0.1`) in `tail_services.toml`, `bridge_server.__main__` and the
> systemd templates. Also disabled the duplicate legacy
> `tail-bridge.service` user unit (the supervisor already runs the same
> daemon — two managers fighting over port 8001). New
> `start_tail_bridge.sh` starts/verifies the bridge for manual use.

> **2026-08-31 — AI icon sync from the phone.** The grid widget now pulls the
> phone's AI-generated habit icons automatically via adb (`ai_icon_sync.py`).
> On startup (and every 30 minutes) it copies `files/ai_icons/*.png` out of the
> app's internal storage (`adb exec-out run-as com.example.tail cat ...`) into
> `icons/ai_icons/`, extracts the habit→icon assignments from the phone's
> DataStore (`ai_<id>|||<Habit Name>` entries) and merges them into
> `~/.config/py_habits_widget/settings.json` → `habit_icons`. Requires the
> phone connected via adb and a debuggable build. Override the device with
> `PY_WIDGET_ADB_SERIAL`, disable with `PY_WIDGET_AI_ICON_SYNC=0`. The bubble
> widget (`pc_bubble_widget.py`) is untouched.

## Layout

```
┌──────────────────────────────────────────────────────────┐
│  ◀  Today / date  ▶       [📊] [✏] [ℹ] [🔒] [⚙]       │  ← Top bar
├──────────────────────────────────────────────────────────┤
│  [general]  [screen2]  [screen3]                    │  ← Screen tabs
├─────────────────────────────────────────────────────┤
│                                                     │
│   8-column × 10-row grid of HabitButton cells       │  ← Main grid
│                                                     │
├─────────────────────────────────────────────────────┤
│  Info panel  /  Edit control bar  (conditional)     │  ← Bottom panel
└─────────────────────────────────────────────────────┘
```

## Running

```bash
source py_habits_widget/bin/activate
python py_widget.py
# or use the launch script:
bash start_py_widget.sh
```

## Key Files

| File | Purpose |
|------|---------|
| `py_widget.py` | Main app entry point, window assembly |
| `habit_button.py` | Individual habit cell widget (dynamic sizing) |
| `habit_view_model.py` | State management / ViewModel |
| `habit_models.py` | Data models (`Habit`, `HabitScreen`, `AppSettings`) |
| `habits_repository.py` | Reads/writes the habits SQLite database |
| `settings_repository.py` | Persists app settings to `~/.config/py_habits_widget/settings.json` |
| `habit_colors.py` | Color and icon mapping per habit |
| `habit_calculator.py` | Streak and stat calculations |
| `info_panel.py` | Bottom info panel (info mode) |
| `edit_control_bar.py` | Bottom edit control bar (edit mode) |
| `graphs_panel.py` | Bottom graphs panel (graph mode) |
| `dialogs.py` | All modal dialogs |

## Persistent Files

| Path | Contents |
|------|---------|
| `~/.config/py_habits_widget/settings.json` | Habit screens, icons, input modes, etc. |
| `~/.config/py_habits_widget/window_geometry.json` | Saved window size and position |

## Dynamic Resizing

*(Added 2026-03-29)*

The window is fully resizable. All grid cells, icons, and text scale proportionally as the window is resized:

- **`HabitButton`** and **`PlaceholderCell`** accept a `cell_size` parameter instead of using a fixed constant.
- Font size, icon size, corner radius, and text margins all scale relative to the cell size.
- `HabitGridWidget.resizeEvent` debounces resize events (80 ms) and recomputes `cell_size` from the window width using:
  ```
  cell_size = (window_width - 2×margin - 7×spacing) / 8
  ```
- Minimum cell size is **40 px** to keep the widget usable when shrunk.

## Window Geometry Persistence

*(Added 2026-03-29)*

Window size and position are saved to `~/.config/py_habits_widget/window_geometry.json` on close and restored on next launch. The position is clamped to the available screen area so the window is never off-screen.

## Read-Only Mode

*(Added 2026-04-01)*

A **read-only toggle** (🔒/🔓) in the top bar prevents the widget from writing to `~/habitsdb/habitsdb.txt`. This is useful when the file is synced from a phone via Syncthing and the desktop should only display data, not modify it.

- **🔒 (red, active)** — Read-only ON: no writes to `habitsdb.txt`. `ensure_days_exist()` still fills missing days in memory for display, but never saves to disk. `increment_habit()` and `set_habit_count()` are no-ops.
- **🔓 (default)** — Read-only OFF: normal read/write behavior (original behavior).

The setting is persisted in `~/.config/py_habits_widget/settings.json` as `read_only_mode` and remembered across restarts.

## PC Floating Bubble Widget

*(Added 2026-08-18; switched to Tail Bridge transport same day)*

`pc_bubble_widget.py` is a small frameless always-on-top circle with the tail
icon, draggable anywhere on screen, with one habit square per habit toggled
**"PC widget"** in the phone app's edit mode. Clicking a square starts that
habit's timer; clicking again stops it and queues an event (duration + the
real start time) for the phone. Lives in the system tray — no taskbar entry;
tray click or menu recalls the bubble next to the tray.

- **Run:** `./start_pc_bubble.sh` (uses the project venv)
- **Transport:** the local **Tail Bridge** (`http://127.0.0.1:8001`) — the
  same FastAPI server that serves the Garmin proxy data and the movie cache.
  Zero setup: the auth token is auto-resolved from the environment or the
  bridge's `.env` file, and the phone derives the bridge URL from its Garmin
  settings, exactly like the movie-bridge feature. Endpoints:
  - `GET/POST /api/v1/pc_widget/config` (phone → PC) — habit squares to show
  - `POST /api/v1/pc_widget/event` (PC → phone) — queue one event
    (the bridge assigns the ID — it is the single writer of its state)
  - `GET /api/v1/pc_widget/events` (PC) — events not yet acked
  - `POST /api/v1/pc_widget/acks` (phone → PC) — acks; the bridge prunes
- **Delivery:** at-least-once + acks = effectively-once. Events queued while
  the phone is offline deliver on its next poll (the phone polls the bridge
  every 45 s while its bubble service runs). Orange dot on a square =
  queued; green flash = phone confirmed. If the bridge is down the widget
  keeps its squares and badges and shows a write-failure flash.
- **Tooltips** (custom, per-widget — 2026-08-19): each habit square shows its
  *own* hover message — habit name, its count for today ("today: 23 min" /
  "today: 3 pts" — unit follows the habit's minutes-primary setting), and —
  while a dot is showing — what it's reporting ("waiting for the phone to
  sync" / "phone confirmed ✓"). Hovering the **center bubble only** shows the
  summary: today's total points plus the 7-day and 30-day daily averages.
  These are *not* Qt built-in tooltips: Qt's receiver tracking goes stale when
  squares glide under a stationary cursor (the container's text kept winning,
  so one message appeared for the whole widget). Instead the bubble's own
  Enter/Leave tracking drives a custom `BubbleToolTip` window (600 ms hover
  delay, hidden on leave/click/drag/menu). Numbers come from
  `pc_widget_stats.py`, which reads the Syncthing-synced
  `~/habitsdb/habitsdb.txt` (mtime-cached, so it re-reads only when the
  phone's copy syncs over).
- **Session semantics** mirror the phone's bubble timer: ≥1 min → +1 session
  AND +minutes on the habit's secondary value; <1 min → simple +1 tap.
  Timestamps are recorded at the event's own start time on the phone.
- **State** (bubble position + running timers) persists across restarts in
  `~/.config/pc_bubble_widget/state.json`.
- **Single instance** guard via a local socket (`pc-bubble-widget-singleton`).
- `pc_widget_sync.py` is the Qt-free HTTP IO module (stdlib urllib only,
  never raises on transport errors) — smoke-testable standalone with
  `pc_widget_smoke_test.py` (spins up an in-process fake bridge + offscreen
  Qt widget and checks the full config → tap → ack → prune round-trip).
- **KDE/Wayland notes** (fixed 2026-08-18): Qt/Wayland ignores absolute
  `move()` and doesn't implement `WindowStaysOnTopHint`, so —
  - dragging uses compositor-driven moves (`QWindow.startSystemMove()`);
    manual offset dragging remains the X11 fallback.
  - keep-above is enforced by a tiny KWin script the widget auto-loads via
    DBus at startup (`~/.config/pc_bubble_widget/keep_above_v4.js`, matches the
    window titles "Tail PC Widget" / "Tail PC Widget Flash" /
    "Tail PC Widget Tip" / "Tail PC Widget Edit"). It re-applies to windows
    added later in the session; silently no-ops on non-KDE.
  - "Recall bubble to tray" starts an interactive compositor move on
    Wayland (clients cannot position themselves) — one drag flings it back.

## PC Bubble Widget — Proximity Ring & Backdating

*(Added 2026-08-19)*

- **Ring layout:** idle squares tuck in deep **behind** the bubble while the
  mouse is away; **running timers always stay out at rest radius** (a 4 px
  sliver of a gap to the bubble) so they remain prominent. When the cursor
  moves over the widget the whole ring spreads out (radius sized so every
  square gets a non-overlapping clickable slot) and glides back when it
  leaves. Spread detection is Wayland-safe: Enter/Leave events on the
  container + squares drive it (120 ms debounce for container↔square
  transitions, and a pin keeps the ring out while a context menu is open).
  On X11 a 40 ms cursor poll additionally spreads the ring a square-width
  *before* the pointer enters the window — Wayland clients cannot query the
  global cursor (`QCursor.pos()` freezes outside our windows, which is why
  pure polling "only worked once"). Easing runs at ~60 Hz on a
  self-stopping QTimer.
- **Black-hole collapse** *(2026-08-19)*: the center circle is now its own
  child widget (`BubbleCore`) stacked **above** the squares, so tucked
  squares collapse *behind* it — and as they tuck, the side nearest the
  center is squeezed and faded strip-by-strip (a pinch warp rendered with
  `SmoothPixmapTransform`, applied to the whole square body — rounded rect,
  icon, dots — so the icons warp too). Strips stay axis-aligned, so the
  content never rotates — only the squeeze direction follows the ring. The
  squeeze/fade follows the animated ring radius, so the morph plays on every
  collapse/expand. `BubbleCore` is `WA_TransparentForMouseEvents`: clicks,
  drags and hover over the middle keep flowing to the container exactly as
  before.
- **Android-matched habit colours** *(2026-08-19)*: each square's
  background (and border rings) mirrors the phone app's habit-button style
  for that habit's **effective points** today — the exact `getHabitStyle`
  ladder of `ui/HabitColors.kt`: 0-5 solid muted backgrounds (red → orange
  → green → blue → pink → yellow), 6 glass, 7-12 glass + single vivid
  border cycling Red→Yellow, 13-48 glass + double vivid border (outer |
  black | inner, capped at 49). Mirrored Qt-free in `pc_widget_stats.py`
  (`habit_style`); effective points mirror the phone's
  `effectivePointsForDate` (see the next bullet).
- **Bigger tail icon** *(2026-08-19)*: the tail image in the center circle
  now spans the circle's inner diameter (its edge touches the inner edge of
  the circle) instead of floating smaller inside.
- **Effective points, not raw counts** *(2026-08-19)*: square colours and
  the tooltip's today/week/month numbers are now the points the phone
  itself shows — `HabitViewModel.effectivePointsForDate` mirrored in
  `pc_widget_stats.py`: minutes-primary habits score their
  `minutes:<habit>` slot through the divider (session count standing in on
  zero-minute days), other habits score raw/divider, inverted-binary
  habits score 1 when not done, `noPointsHabits`/`disabledHabits` score
  nothing, and auxiliary `minutes:`/`secondary_value*:` slots are never
  summed as habits (raw minutes had inflated the totals ~10×). Per-habit
  config comes from the bridge config's `divider` field (consumed as soon
  as the phone sends it), a user overrides file
  (`~/.config/pc_bubble_widget/point_overrides.json`), or the newest
  parseable tail backup's settings block (`~/habitsdb/Auto_backups/`
  daily, `Manual_backups/` — mid-sync files are skipped), defaulting to
  divider 30 for minutes-primary habits.
- **Wayland hover recovery + tooltips at the cursor** *(2026-08-19)*:
  after a compositor drag (`startSystemMove`) Qt can miss Leave events,
  which used to wedge the ring spread on forever; drags now reset the
  hover state, mouse tracking lets plain motion over the widget re-arm
  hover when no Enter ever fires, and a presence watchdog drops hover when
  the cursor reading has been frozen for 3 s outside the window. Tooltips
  switched from our own top-level window (whose `move()` KWin ignores —
  it kept appearing at the spawn point) to `QToolTip` popups, which the
  platform anchors right at the cursor; each square still gets its own
  message via our enter/leave targeting.
- **Dragging:** left-drag anywhere on the widget moves it — from the bubble
  directly, or from any square. Squares disambiguate click vs drag: under
  8 px of movement = a click (toggles the timer on release), 8 px or more =
  the whole widget follows the pointer (compositor-driven move on Wayland).
  This matters because the tucked idle squares cover the bubble at rest.
- **Right-click a habit square** → per-habit menu (every action carries an
  icon) with a repeatable **"Started 1 min earlier"** action: each click
  pulls the running timer's start another minute into the past (the label
  shows the resulting start clock time, and the menu stays open for repeated
  clicks). The backdated start is what gets synced to the phone, and it
  persists across restarts.
- **Tray-only presence:** the KWin startup script now also sets
  `skipTaskbar` on the widget's windows (KDE/Wayland), and the app plus its
  windows carry the tail icon, so any DE that insists on a taskbar entry at
  least shows the right icon.
- Running timers are restored as "running" squares after a restart
  (previously the persisted timer kept counting but its square painted as
  idle).

## PC Bubble Widget — Window Auto-Detect Timers

*(Added 2026-08-20)*

Right-click a habit square → **"🎯 Auto-detect window…"** pops up every
open window type (deduplicated by app class — four VSCode windows list as
one `code` entry, hover shows a sample title). Pick one and that habit's
timer runs itself whenever you actually use that app:

- **Auto-start** only when you actually interact with the paired window:
  it must be the active (focused, not minimized) window AND a real key
  or button press must land INSIDE it after it became active. Merely
  bringing it to the front — alt-tab, taskbar click, clicking the icon
  to cycle its windows, maximize — never starts the timer: mouse
  movement, button releases and the press that raised the window don't
  count; your first real click/keystroke in it does.
- **Auto-stop (debounced)** when you switch away or minimize the window,
  or after 15 s of no keyboard/mouse input at all — but the timer keeps
  running through a three-minute **grace period** first. Get back to the
  window within those three minutes and the SAME session simply continues (same
  start, one increment on the phone). Only when the grace period lapses is the
  session finalized — retroactively stamped as finished at the moment
  the window activity actually stopped, so brief window switches can't
  chop one session into a clutter of tiny ones. Manual stops bypass the
  grace and apply immediately.
- **Manual always wins**: clicking the square stops the timer and
  suppresses auto-start until you leave that window once (so it can't
  fight you); timers you started by hand are never auto-stopped.
- Nothing is hardcoded — any habit ↔ any window class, several habits
  can be paired at once, and pairs persist in
  `~/.config/pc_bubble_widget/auto_detect.json` (idle timeout lives
  there too, `idle_seconds`).

How it works on this KDE/Wayland machine (`auto_detect.py`):

- A resident KWin script (loaded over DBus like the keep-above one)
  pushes active-window/minimize events to a `org.pyhabits.AutoDetect`
  DBus service the widget registers; a one-shot KWin script answers the
  window listing. On plain X11 it falls back to `wmctrl -lx` +
  `xdotool` polling instead.
- "Typing or clicking" is detected by passively reading the evdev
  devices (`/dev/input/event*`, filtered to key-capable ones) in a
  daemon thread — the reason the user must be in the `input` group.
  Without that permission the idle-stop rule is disabled and focus
  alone drives the timer (a flash warns once).
- Desktop plumbing (plasmashell, xwaylandvideobridge, …) and the
  widget's own windows are filtered out of the picker.
- Both backends timestamp every active-window change by window
  IDENTITY (`_FocusTracker`: class + caption on KWin, window id on
  X11), so cycling between same-class windows still re-arms the rule.
  Auto-start requires a key/button PRESS strictly after that moment —
  the evdev stream is parsed so movement, releases and autorepeat
  never satisfy it.
- Grace-period stops live entirely in the widget layer (`auto_detect.py`
  is untouched): a timer in its grace minute reports as "not running"
  to the controller, so re-focusing the window re-fires auto-start and
  cancels the pending stop. Pending stops persist in `state.json` — an
  expired one finalizes retroactively right after a restart, and
  quitting the widget flushes any pending grace stops so no session is
  lost.

## PC Bubble Widget — Fast Sync, Visible Indicators, White Icons

*(Added 2026-08-20)*

- **Near-instant phone sync** *(2026-08-20)*: stopping a timer used to
  wait on two stacked delays — the phone's bubble service polled the
  bridge every 45 s, and the widget only noticed acks every 30 s. The
  bridge now has a long-poll endpoint
  (`GET /api/v1/pc_widget/events/wait?timeout=N`) that holds the
  request open until an event is queued, the phone's bubble service
  uses it in a wait→drain→repeat loop (falling back to the 45 s poll
  on bridges without it), and the widget polls acks every 2 s while
  anything is queued (30 s when idle). Net effect: a stopped timer
  lands on the phone and clears its orange dot in ~1–3 s.
- **Instant ack pickup on the PC** *(2026-08-20)*: the fast ack poll
  above only armed *after* the next idle tick — up to 30 s after the
  timer stopped — so the orange "waiting for the phone to sync" dot
  lingered long after the phone had actually confirmed (the long-poll
  delivers its ack ~1 s after the stop). `stop_timer()` now arms the
  fast poll (`ACK_POLL_FAST_MS`, 1 s) the moment the event is queued,
  and `_poll_acks()` re-arms with `start()` instead of `setInterval()`
  so each interval's countdown begins immediately rather than riding
  the remains of the previous schedule. The dot now clears ~1–2 s
  after the phone acks, instead of up to ~30 s later. (Phone-side: the
  Tail app's 2-minute widget-watchdog heartbeat now also drains the
  queue on every fire, so events land within ~2 min even when neither
  the bubble service nor the app is running — ~9 min worst case in
  deep Doze. FCM push remains the only true instant-everywhere option,
  and would need a Firebase project set up.)
- **Indicator squares never collapse** *(2026-08-20)*: any square with
  something to say — a running timer, an orange queued-events dot, or
  the green just-acked flash — now stays out at rest radius instead of
  tucking behind the bubble; only fully idle squares still collapse.
- **White habit icons** *(2026-08-20)*: square icons are recoloured to
  solid white (alpha mask kept), matching the Android app's look.

## PC Bubble Widget — Reliable Hover Tooltips, Correct Minutes

*(Added 2026-08-20)*

- **Hover always targets the right square** *(2026-08-20)*: hovering a
  habit square often showed the center bubble's summary instead. Two
  Qt event races were to blame: the container's Enter can be delivered
  *after* the square's (stealing the tooltip target), and a square
  gliding under a *stationary* cursor while the ring spreads never
  receives an Enter at all. The tooltip target is now resolved
  geometrically at display time (`_square_at_cursor`): whichever
  square's rect contains the cursor wins; positions inside the center
  circle belong to the bubble (tucked squares hide behind it), and the
  old enter/leave tracking only fills in when no square is under the
  cursor.
- **Minutes-primary tooltips show real minutes** *(2026-08-20)*: the
  per-square "today" line printed the habit's raw slot count — the
  session *tally* — labelled as minutes ("3 min" when the phone showed
  22 minutes across 3 sessions). Minutes-primary habits now headline
  the `minutes:<habit>` slot via `HabitStats.habit_minutes_today()`,
  with the session count as detail: "today: 24 min (4 sessions)".
  Count-based habits keep their "today: N pts" line.

## PC Bubble Widget — Stop-and-Edit Popup Redesign

*(Added 2026-08-25)*

- The ✎-chip / "Stop and edit times…" popup was a plain OS-styled modal
  dialog that spawned **behind** the always-on-top bubble (it stacked as a
  normal managed window under the bubble's `X11BypassWindowManagerHint`)
  and had to be dragged out before it could be used. It is now a
  bubble-native popup:
  - **Parks below the widget** — `StopEditDialog.position_below()` centers
    it directly under the bubble's frame with a small gap, flipping above
    when the screen ends first and clamping to the screen either way. The
    ring stays pinned spread while the popup is open (same as context
    menus), so the running square stays visible beside it.
  - **Never sinks behind the bubble** — it shares the bubble's window
    flags (`FramelessWindowHint | WindowStaysOnTopHint |
    X11BypassWindowManagerHint`), and its `showEvent` raises it above the
    other override-redirect window. On KDE/Wayland the keep-above KWin
    script (now `keep_above_v4.js`) also matches its "Tail PC Widget
    Edit" title.
  - **Bubble aesthetic** — frameless + translucent with a hand-painted
    rounded panel (the widget's dark glass `BG_COLOR` and running-green
    `BORDER_RUN` rim), dark styled fields/buttons/labels via QSS
    (`STOP_EDIT_QSS`), title "✎ Stop timer — <habit>" with a dim
    "running mm:ss" subtitle, and ✓ Stop timer / Keep running buttons.
  - **▲/▼ minute steppers** — each time field carries a fat up/down pair
    (the tiny native spin arrows are hidden); one click nudges the time
    ±1 minute (rolling over the hour), holding auto-repeats to ramp. The
    fields stay fully editable by typing, and the end still can never
    precede the start — it bumps along automatically.
  - **Time-only fields** *(2026-08-25)* — the popup shows `HH:mm` only, no
    dates: the timer is always for today (a session crossing midnight
    simply keeps rolling into tomorrow under the hood).
  - Smoke-tested in `pc_widget_smoke_test.py` §[4b]: flags, translucency,
    below-widget centered placement, on-screen containment, ±1-minute
    steps, start-past-end bumping, manual typing, cancel-keeps-running.

## PC Bubble Widget — Stop-and-Edit + Menu Icons

*(Added 2026-08-20)*

- **"Stop and edit times…"** *(2026-08-20)*: new right-click action on a
  habit square (enabled only while its timer runs). It opens a small modal
  dialog pre-filled with the session's real start time and "now" as the
  end, both editable (`QDateTimeEdit` with calendar popups; the end can
  never be dragged before the start — it bumps along automatically).
  **OK** stops the timer and queues the event with the corrected times
  (minutes are recomputed from them, so a fixed start or end fixes the
  synced duration too); **Cancel** changes nothing and the timer keeps
  running. Implemented as a `start` override on
  `BubbleWidget.stop_timer()`, mirroring the existing `end` override the
  auto-detect grace finalization uses.
- **Icons on every right-click menu item** *(2026-08-20)*: the square menu
  (header = the habit's own icon, backdate = seek-back arrows, stop-and-
  edit = pencil, cancel = trashcan, auto-detect = magnifier/binoculars,
  stop-auto-detect = ✕) and the bubble menu (home / arrow-down / power)
  now show icons. Each prefers the system icon theme (Breeze on KDE) and
  falls back to the bundled `icons/transparentglasshd/` set, so nothing
  goes icon-less on themeless setups. The old emoji prefixes were dropped
  in favour of the real icons.
- **"Cancel timer (discard)"** *(2026-08-20)*: right-click action that
  throws a running session away **entirely** — `BubbleWidget.cancel_timer()`
  pops the timer without queueing anything on the bridge, so no event is
  recorded and nothing is ever sent to the phone; the square simply goes
  back to idle (a transient "timer discarded" flash confirms it). A pending
  auto-detect grace stop is dropped too, and the manual-cancel is noted to
  the auto-detect controller (same rule as a manual stop) so a still-
  focused mapped window can't instantly re-start what was discarded.

## PC Bubble Widget — Auto-Detect Self-Healing

*(Added 2026-08-20)*

- **Auto-detect no longer dies after days of uptime** *(2026-08-20)*:
  the evdev input monitor opened `/dev/input` exactly once at startup,
  but keyboards and mice are re-enumerated with NEW event nodes on
  every bluetooth reconnect, dock replug and suspend/resume cycle.
  After a few days the widget was blind to the keyboard actually in
  use — `idle_seconds()` grew without bound, `user_active` was
  permanently false, and auto-start never fired (focusing VSCode no
  longer started "Programming sessions"; anything auto-running was
  auto-stopped instead). Diagnosed live: the 5-day-old process held
  fds only for `event1–20`, while the keyboard in use was `event27`.
  The monitor thread now rescans `/dev/input` every 30 s (and every
  second while it holds no devices at all), adopts new nodes, drops
  vanished ones, and rebuilds its fd set instead of exiting when a
  device disappears underneath it.
- **KWin watcher script is now self-healing** *(2026-08-20)*: a KWin
  restart (crash, Plasma update, `--replace`) silently unloads the
  auto-detect watcher script, and a loaded script can also be stopped
  without being unloaded — either way active-window events stopped
  forever while `isScriptLoaded` still said `true`. A
  `QDBusServiceWatcher` now reinstalls the script the moment
  `org.kde.KWin` reappears on the session bus, and a 60 s watchdog
  polls `isScriptLoaded` and reinstalls the script if it went
  missing. Reinstalling re-pushes the current active window, so the
  backend state re-syncs itself.
- Smoke tests: section **[9]** drives the real monitor thread with a
  pipe-backed fake evdev device and proves activity tracking survives
  a device being replaced under it (the exact long-uptime failure).

*(Added 2026-08-21)*

- **Visible idle countdown replaces the invisible 3-minute grace**
  *(2026-08-21)*: when a mapped window loses focus or input stops for
  `idle_seconds` (now default 5 s, configurable), the habit square
  shows a black box with a red border counting down from
  `countdown_seconds` (default 30 s, configurable). Activity again
  before zero → the same session continues untouched. At zero the
  session is finalized retroactively with `idle + countdown` seconds
  (35 s by default) subtracted from its end — the idle gap and the
  countdown itself never happened. Both durations live in
  `~/.config/pc_bubble_widget/auto_detect.json` and are editable in
  the new settings screen.
- **✕ cancel button on running squares** *(2026-08-21)*: top-right
  small square with a red ✕ — same as the right-click "Cancel timer
  (discard)". The sync dot moves left of it while a timer runs.
- **Running squares are 30% larger** *(2026-08-21)*: 46 → 60 px while
  their timer runs (room for the ✕ and the countdown box); the ring
  spread radius, window size and proximity zone account for the
  larger squares.
- **Center-circle left-click stops every running timer** *(2026-08-21)*:
  with ≥1 timer active, clicking the middle bubble stops and queues
  them all exactly as if each square had been clicked (mapped habits
  get the manual-stop auto-restart suppression); with none running it
  still starts a widget drag.
- **Settings screen** *(2026-08-21)*: the bubble's right-click menu
  gains "Settings…" — a habit picker listing the phone's FULL habit
  catalog (`all_habits`, pushed alongside the widget config) where
  checking a habit queues a `toggle_pc_widget_habit` event on the
  bridge; the phone's event poller applies it to its "PC widget"
  toggles (idempotent — the event carries the ABSOLUTE desired
  state) and pushes the updated config back, so the square appears or
  disappears on the widget's next config poll. The dialog also edits
  the idle threshold and countdown duration, and live-refreshes from
  the phone while open.
- Smoke tests: section **[2b]** rewritten for the countdown (arm /
  cancel / expiry with the 35 s deduction / manual stop mid-countdown
  / state.json persistence incl. deadline + deduct).
- **Settings list: alphabetical + searchable + selected chips**
  *(2026-08-21)*: the settings habit picker sorts case-insensitively,
  a search box at the top filters the list live (checked state
  survives filtering), and a "Selected for the PC widget" row below
  the list shows every checked habit as a green highlight tag that
  updates on every check/uncheck.
- **Corner chips + core chips polish** *(2026-08-21)*: the ✕ and
  countdown overlays on running squares are now rounded chips
  (matching the square's corner radius), slightly bigger, and offset
  to stick out past the body's corners — the running widget grows a
  6 px transparent margin (`SQUARE_D_RUN_W`) to make room. New ← chip
  at the bottom-left = the right-click "start a minute earlier"
  (backdate 1 min). Running squares also sit 10 px further from the
  center circle (`RUN_GAP`), and the habit icons render much larger
  (slim margins, scaled per body size and cached). With 2+ timers
  running the center circle grows its own ✕ / ← chips on its rim
  that act on ALL running timers at once (discard-all via
  `cancel_all_timers`, backdate-all via `backdate_all_timers`;
  hit-tested by the container since the core is mouse-transparent).
  Smoke tests: new section **[3b]** covers the chips, and the suite
  now deletes its temp state file up front so a crashed run can't
  leak running timers into the next one.
- **✎ edit chip on running squares** *(2026-08-21)*: bottom-right
  corner chip (pencil, same rounded style as ✕ / ←) that stops the
  timer and opens the edit-times dialog — identical to the
  right-click "Stop and edit" menu entry. Wired through a
  `stop_and_edit` stub on the bubble that the app host replaces,
  like the other menu hooks.

## PC Bubble Widget — Today's History + Title-Rule Triggers

- **Today's history editor** *(2026-08-23)*: the bubble's right-click
  menu gains "Today's history…" — every event the widget queued to the
  phone today, newest first. The bridge prunes events once the phone
  acks them, so `pc_widget_history.py` appends every queued event to a
  local log (`~/.config/pc_bubble_widget/history.json`, 14-day prune)
  at stop time; entries whose bridge write failed are flagged
  `[not sent]`. Each entry is editable (`pc_history_dialog.py`) with a
  linked start / end / duration editor: moving the start slides the
  end (duration preserved), changing the end recomputes the duration,
  and changing the duration moves the end. Edits and deletes update
  the local log AND queue a correction event on the bridge:
  - `session_delete` — undo the original entirely
  - `session_edit` — undo the original, then apply the corrected
    start/end/minutes (two atomic writes, so an edit that moves a
    session across midnight undoes on the old date and applies on the
    new one)

  Corrections carry `ref_id` (the original bridge event id) plus the
  full `orig` payload. The bridge whitelists the new kinds and passes
  both through; the phone's `PcEventQueueProcessor.applyCorrection`
  undoes the original via a new signed, clamp-at-zero
  `HabitsRepository.adjustHabitSlotsForDate` (sessions always undo;
  max-one-capped taps only undo when the timestamp proves they were
  actually applied), removes the original timestamp, then re-applies
  the corrected session. **Capability gate**: the phone advertises
  `event_kinds` in the widget config it pushes; until the updated app
  pushes it, the widget keeps edits local-only (an old phone would
  misread corrections as taps and double-count). Conditional-link
  feeds are not retro-adjusted.
- **Title-rule triggers** *(2026-08-23)*: auto-detect mappings grow
  from a bare window class to a full `MappingRule` — class plus
  optional `title_matches` ("only when the caption contains…") and
  `title_exceptions` ("except when it contains…"), case-insensitive
  substrings. This lets ONE application drive different habits: the
  writing VSCode project (matched by its window title) can be the sole
  trigger for a Writing habit while being an explicit exception on the
  Programming habit's `code` rule. The KWin watch script is now v2
  (`captionChanged` hook) and the X11 backend polls
  `xdotool getwindowname`, so title switches re-evaluate rules live;
  leaving a rule (caption included) re-arms the auto-start. The square
  menu's new "Edit trigger (titles, exceptions)…"
  (`pc_auto_detect_dialog.py`) edits the class, both pattern lists
  (double-click a pattern to trim a full title down to the project
  name), picks any open window individually (class + caption, with
  "use its title as an only-when / except-when pattern" modes), and
  tests the rule against the currently active window. The config
  format is backward-compatible: legacy `"habit": "class"` strings
  load as class-only rules.
- Smoke tests: new section **[1b]** (history log ordering, failed
  writes, the `event_kinds` gate, edit/delete orig payloads,
  correction queueing) and six new checks in **[8]** (except-when /
  only-when matching, legacy + dict persistence round-trip).

## PC Bubble Widget — Python 3.14 Venv Rebuild (2026-08-24)

- An Ubuntu upgrade removed the Python 3.12/3.13 interpreters the
  project venv (`./py_habits_widget`) was built against; its
  `bin/python` symlink silently resolved to `/usr/bin/python3.14`,
  which could not see the old `lib/python3.1x/site-packages`, so
  `start_pc_bubble.sh` died with `ModuleNotFoundError: No module named
  'PyQt5'`.
- Fix: rebuilt the venv with `python3.14 -m venv` and reinstalled the
  full package set. Versions were recovered from the old venv's
  dist-info directories into a new tracked
  [`requirements.txt`](requirements.txt) (bounded ranges instead of
  strict pins so pip can pick cp314-compatible builds — e.g. numpy
  2.2.6/pandas 2.2.3 have no 3.14 wheels).
- The broken venv is kept at `./py_habits_widget_old_venv_backup`
  (git-ignored); delete it once everything looks good.
- Verified: all imports OK (Qt 5.15.14), the full
  `pc_widget_smoke_test.py` suite passes, and `pc_bubble_widget.py`
  runs. To rebuild after a future Ubuntu/Python upgrade:
  `python3.X -m venv py_habits_widget && ./py_habits_widget/bin/pip install -r requirements.txt`.

## PC Bubble Widget — Wayland → XWayland (xcb) Fix (2026-08-24)

- The same Ubuntu upgrade also switched the session from X11 to
  **Wayland (Plasma 6.6)**. The bubble opened but was dead in the
  water: not draggable, not clickable, auto-detect timers useless —
  the widget's core mechanics are X11-only (`Qt.X11BypassWindowManagerHint`
  for the click-anywhere always-on-top overlay, manual `move()`-based
  dragging, global `QCursor.pos()` polling for the hover spread).
- Fix: `start_pc_bubble.sh` now exports **`QT_QPA_PLATFORM=xcb`**, so
  the widget runs under XWayland and gets full X11 behaviour back
  (drag, clicks, overlay stacking, cursor polling, saved positions).
- `BubbleWidget.begin_widget_drag()` only tries the compositor
  `startSystemMove()` path on Wayland now: on xcb Qt posts
  `_NET_WM_MOVERESIZE`, which no WM honors for bypass-WM windows —
  Qt reports success, so the drag would silently die. On xcb the
  proven manual offset drag runs instead.
- Auto-detect is unaffected by the platform switch: its KWin backend
  talks to KWin over DBus (verified live on Plasma 6.6 — active
  window events arrive instantly) and its idle monitor reads evdev.
- Git hygiene: the venv had been committed before `/py_habits_widget`
  landed in `.gitignore`, so the 3.14 rebuild put ~46k files into the
  git queue. Untracked it (`git rm -r --cached`), added `__pycache__/`
  to `.gitignore`, and committed `requirements.txt` as the rebuild
  recipe. Queue went from 46,588 pending files to a handful.

## PC Bubble Widget — Offline Backlog: Timer Data Is Never Lost (2026-08-24)

- Two offline scenarios, two different answers. **Phone off-network,
  bridge up**: already safe — the bridge persists un-acked events in
  `~/.config/tail_bridge/` and the phone drains that queue (long-poll
  + 2-min watchdog) once back on the LAN. **Bridge unreachable**
  (crashed / not started / PC rebooted while the widget runs): was a
  real data-loss hole — `append_event()` returned `None`, the event
  landed in `history.json` with status `"failed"` and, per the old
  docstring, "never sent".
- Fix: a durable widget-side backlog. Failed entries stay in
  `~/.config/pc_bubble_widget/history.json`; `_poll_acks()` — which
  already probes the bridge every 1–30 s — flushes them through
  `_replay_failed_events()` on the first poll where the bridge answers
  again (so sends are never attempted against a dead bridge, and no
  UI-thread timeout stacking). The startup `_poll_acks()` call flushes
  backlogs left over from a previous session the same way.
- Replay semantics: entries re-send with their **current** values, so
  edits made in the "Today's history" dialog while offline are folded
  into the replayed event (no correction needed — the phone never saw
  the original), and deleted entries simply never replay. On success
  `mark_sent()` swaps the local id for the bridge-assigned one (later
  corrections reference it), drops the stale `correction` marker and
  stamps `replayed_at`. The orange per-habit dot shows the replayed
  events as pending until the phone acks them — the normal flow.
- Retention guarantee: `_prune()` no longer drops day buckets that
  still contain unsent entries — the backlog outlives `KEEP_DAYS` (14
  d) for however long the bridge is down. Only delivered entries age
  out.
- Covered by smoke-test section `[7b] offline backlog replay`
  (`pc_widget_smoke_test.py`): stop-while-down → failed entry → edit
  offline → bridge restart → replay carries edited values → id swap →
  badge → ack; plus prune-keeps-unsent and `mark_sent` guard checks.

## PC Bubble Widget — Auto-Detect v3 Caption Race + Clickable Countdown (2026-08-24)

Two fixes:

- **Auto-detect "works sometimes" (caption race).** The KWin watcher
  (v2) pushed an event every time the active window's CAPTION changed —
  added so title rules re-evaluate when a window renames itself. But
  `_on_active()` fed every push into `_FocusTracker`, bumping
  `changed_at` — the timestamp the "a real press must land INSIDE the
  window after it became active" rule compares against. Editors rename
  their window constantly (dirty ● marker, tab switches, AI edits,
  terminal task badges), and every rename silently invalidated the
  user's latest keypress → auto-start deferred indefinitely on busy
  windows. v3 tags every push with a REASON (`activated` / `active` /
  `minimized` / `caption`): caption-only pushes refresh the title the
  rules match against but never re-arm the press requirement;
  `activated` always re-arms (new window took focus — the anti-
  alt-tab-raise guarantee is intact). `WATCH_V` bumped to 3 so KWin
  reloads the script; stale v1/v2 scripts are unloaded on install.
  Regression-covered in smoke-test section `[8]`.
- **Countdown chip click ended the timer.** The idle-countdown chip is
  painted onto the square but had no hit-test in `mousePressEvent()`,
  so clicking it fell through to the center-click path — timer stopped
  and the session synced to the phone. The chip now carries
  `_countdown_rect` (like the ✕ / ← / ✎ chips); clicking it calls
  `cancel_pending_stop()` — the countdown box disappears and the
  session keeps running ("I'm still on it — more time"). The session
  becomes user-owned: auto-detect will not re-stop it later.

### Follow-up (same day): mouse movement no longer swallows the countdown

With the caption race fixed, a latent flaw surfaced: `user_active` ("not
idle") is refreshed by ANY evdev input — including pure mouse movement —
so merely moving the cursor (e.g. toward the bubble to click the
countdown) re-fired `on_start` and cancelled the pending countdown
before it could be clicked. `_tick()` now stamps
`_auto_stopped_at[habit]` when the controller requests a stop, and the
start branch additionally requires a real press AFTER that stamp
(`resumed`). Auto-start/resume therefore only ever fires on an actual
key or button press in the mapped window — never on hover or movement.
Covered by the "idle-countdown survival" checks in smoke-test `[8]`.

## PC Bubble Widget — A Chip: Per-Habit Auto Pause/Arm Toggle (2026-08-24)

Habits with an auto-detect mapping now carry an **A chip on the
middle-right of their square** (green `A` = armed, grey struck-through
`A` = paused) that toggles auto for that habit without touching the
mapping itself. While the timer runs it is the same size as the ✕ / ← /
✎ ornament chips, shares their x position (sticking out past the right
edge), and sits vertically centered between the ✕ (top-right) and ✎
(bottom-right); idle squares keep it just inside the body:

- **Pause** (A → grey): auto neither starts nor stops the timer. A
  session auto-detect started keeps running when its window loses
  focus — it simply becomes manual; a pending idle-countdown is
  cancelled too. Use case: keep the timer going although you're
  leaving the program that triggers it.
- **Arm** (A → green): auto works as before, plus a running MANUAL
  session is adopted the moment its mapped window is (or next
  becomes) focused — so it will be auto-stopped on the way out. Use
  case: start a timer by hand, then switch it over to auto as you
  move into its program. Adoption is deferred until the window is
  actually focused so arming away from the window never kills the
  session prematurely.

Implementation: `AutoDetectController` gains an `_auto_disabled` set
(persisted as `auto_disabled` in `auto_detect.json`, re-validated
against live mappings on load) and an `_adopt_pending` set the 1 Hz
`_tick()` drains on focus; `HabitSquare` paints/hit-tests the chip
(`set_auto_state()`, `_auto_rect`), `BubbleWidget` exposes
`toggle_auto()` / `refresh_auto_states()` seams, and `PcBubbleApp`
wires them to `toggle_auto_detect()` / `auto_state_for()` with flash
feedback. The chip shows on idle and running squares alike, the
square tooltip reports the state, and `rebuild_squares()` re-pushes
states after config changes. Covered by smoke-test sections `[2b]`
(chip render + click routing) and `[8c]` (pause/arm/adopt/persist).

### Follow-up (same day): bigger running squares + core A / # chips

The squares and the center circle were getting cluttered with chips:

- **Bigger targets.** Running squares now grow 45% (`RUN_GROW` 1.30 →
  1.45, body 60 → 67 px) and the center circle grew to 64 px
  (`BUBBLE_D` 56 → 64, `CORE_PAD` 14 → 18 → `CORE_D` 100) — all ring
  radii and the window size derive from these constants, so everything
  scales together.
- **Core A chip.** While 2+ timers run AND 2+ of them belong to
  auto-mapped habits, the circle carries an A chip on its middle-right
  rim (green while ALL of those habits are armed, grey otherwise). One
  click flips the whole set: all armed → pause all (pending countdowns
  included), otherwise arm all — the all-timers twin of the squares' A
  chips (`PcBubbleApp.toggle_auto_all`).
- **Core # chip.** While 2+ idle countdowns pend, the circle carries a
  `#` chip upper-left in the countdown chips' red styling — one click
  dismisses every pending auto-stop countdown at once and all those
  sessions keep running (`BubbleWidget.cancel_all_pending_stops`).
- `BubbleCore.badge_rects()` now returns a dict
  (`x`/`back`/`auto`/`auto_on`/`count`); the container hit-tests all
  four chips in one dispatch. Covered by the new core-chip checks in
  smoke-test `[2b]`/`[3b]`.

### Follow-up (same day): the circle grows while it carries the all-timers chips

With 2+ timers running, the ✕ / ← / A / # chips crowded the middle of
the circle's face. The center circle now **grows to 80 px**
(`BUBBLE_D_MULTI`; new helper `core_bubble_d(n_timers)` returns it
while 2+ timers run, else the usual `BUBBLE_D` 64) and the chips sit
on the **enlarged rim** — `badge_rects()` derives their 45° offset
from the active diameter, so they land ~34 px from center instead of
~27 px. `CORE_D` is now derived from `BUBBLE_D_MULTI` (100 → 116) so
the bigger circle and its chips stay inside the (mouse-transparent,
otherwise invisible) core widget; the tail icon is pre-scaled once per
size (`tail_pm` / `tail_pm_multi`).

Hit-tests follow the same diameter: the container's stop-all click
test (`mousePressEvent`) and the tooltip square-at test
(`_square_at_cursor`) both use `core_bubble_d(len(timers)) / 2`, so
clicks on the grown circle still stop every timer and tucked squares
stay hidden behind it. Ring radii (`REST_R` / `TUCK_R`) still derive
from the base 64 px circle — running squares already sit `RUN_GAP`
clear of the enlarged rim, and tucked ones are meant to hide behind
it. Full smoke test passes unchanged.

## PC Bubble Widget — Circle Drag-vs-Click + Auto-Detect Re-Arm (2026-08-25)

Two fixes:

- **Dragging by the middle circle no longer stops every timer.** The
  circle (and its ✕ / ← / A / # chips) fired their action on
  *press*, so click-and-drag to move the widget first discarded all
  timers. Presses on the circle/chips now arm a pending action
  (`BubbleWidget._arm_core_action`) and only fire on release if the
  pointer never wandered past `DRAG_THRESHOLD` — the same
  click-vs-drag rule the squares have always used. On Wayland the
  compositor's move grab eats the release, so there the action still
  fires on press (unchanged historical behaviour); on xcb/XWayland
  (the normal setup) the drag cancels the pending stop-all and just
  moves the widget. Covered by smoke-test `[5b]`.
- **Auto-detect re-arms after a manual stop.** Root cause of "I
  stopped the timer, kept working / clicked around other VSCode
  windows and auto never came back": every manual stop arms a
  suppress (`note_manual_toggle`), and `_tick` only lifted it when
  the active window's **class** stopped matching the mapping — but
  switching between windows of the *same* app (VSCode → VSCode,
  another project) keeps the class, so the suppress never lifted.
  `_suppress` is now a dict of `habit → (stop_time,
  focus.changed_at)` and lifts when (a) the mapping stops matching,
  (b) **any real window switch** follows the stop (a focus-identity
  change — same-class switches count, caption renames still don't),
  or (c) `MANUAL_STOP_SUPPRESS_S` (5 s) elapses, with the additional
  guard that a press must land *after* the stop (the stop click
  itself no longer re-qualifies the window — same rule auto-stops
  already had). Net effect: typing on in the same window right after
  a stop still doesn't instantly undo it, but switching projects —
  or working on a few seconds later — brings the auto timer back.
  The A chip remains the lasting opt-out. Covered by four new checks
  in smoke-test `[8]`.

## PC Bubble Widget — Auto-Detect False Start on Window Toggle Fixed (2026-08-25)

Auto-detect kept starting timers from *merely toggling to* a mapped
window (alt-tab, taskbar click) or with the window just open — no
typing/clicking inside it. Root cause: the "press landed INSIDE the
window" rule compares `InputActivityMonitor.last_press` against
`_FocusTracker.changed_at`, and both timestamps were taken as
`time.monotonic()` *when each thread processed its event*. The press
that raises a window and the window's KWin activation signal travel
two independent paths (the evdev daemon thread vs DBus → the Qt main
thread), so which stamp landed first was a pure GIL/scheduler race —
and whenever the DBus side won, the raising press itself counted as
"interaction inside the window" and the next 1-second `_tick`
auto-started the timer. Fix: presses are now stamped with the
**kernel event timestamp** from the evdev `timeval`
(`_buffer_has_press` became `_buffer_times`). Live measurement then
showed a second trap: evdev stamps events with **CLOCK_REALTIME**
(wall clock) by default — 1566/1566 captured events compared "in the
future" against `time.monotonic()` — so every opened device fd is
switched to CLOCK_MONOTONIC via `EVIOCSCLOCKID` (`0x400445a0`,
`_IOW('E', 0xa0, int)` per this system's `linux/input.h`), with a
one-time clock-domain sanity check in `_loop` that falls back to
read-time stamping if the ioctl is ever unsupported. With both pieces
in place the kernel stamps the raising press strictly before the
window manager can even see it, while `changed_at` is only set once
the activation has reached us over DBus — so the raising press always
compares older, *by construction*, no matter which thread runs first.
A genuine press inside the window (a human reaction time later) still
passes. Smoke-test `[8]` encodes the race (raising press stamped
20 ms before the activation) plus kernel-timestamp extraction checks,
and `[9]` covers the wall-clock fallback; decision recorded as an ADR
in the code graph.

## PC Bubble Widget — Running Squares Clear the Grown Circle; Core Chips Pushed Out (2026-08-25)

Two ring-geometry tweaks in `pc_bubble_widget.py`:

1. **Running squares now sit a sliver off the circle's rim.** The
   center circle grows to `BUBBLE_D_MULTI` (80 px) once 2+ timers run,
   but running squares kept the old `REST_R + RUN_GAP` radius (69) —
   their near edge landed at 35.5 px from the center, i.e. 4.5 px
   *under* the grown rim: the circle visibly overlapped them. The new
   `run_radius(n_timers)` helper derives the running radius from the
   *actual* circle size (`core_bubble_d(n)/2 + RUN_SLIVER(4) +
   SQUARE_D_RUN/2`), so the rim nearly touches the square's near edge
   with a constant 4 px sliver — 69.5 with one timer, 77.5 with 2+.
   The 60 Hz easing in `_anim_step` consults `_target_radius` live, so
   squares glide out/in automatically as the 2nd timer starts and the
   circle grows. The transparent window is sized by the new
   `window_side(spread_r)` helper (worst case: spread ring + running
   nudge vs. a running square orbiting the fully-grown circle — the
   window cannot resize at runtime on Wayland), 224 → 242 px for small
   habit counts.
2. **The circle's all-timers chips (✕ / A / ← / #) moved radially
   outward.** `badge_rects()` placed them 4 px inside the rim
   (`k = (d/2 - 4)·0.7071` = 25); they now sit pushed past it
   (`k = (d/2 + 4)·0.7071` = 31): ✕ up+right, A right, ← down+left,
   # up+left — each shifted 6 px along its outward direction, chip
   centers straddling the enlarged rim. Painting and hit-testing share
   `badge_rects()`, so both stay in sync.

Smoke-test section `[3]` updated to the new formulas (running radius
`run_radius(1)`, window `window_side(spread_r)`); all checks pass.

### Follow-up (same day): idle A chip rides the rim, slightly transparent

On a square whose timer is NOT running, the A (auto-detect) chip used
to sit 2 px inside the body's right edge at full opacity. It now parks
flush on the body's outer rim (`d - BADGE_D`, hanging over the border
the way it sticks out past the edge while running) and is painted at
`AUTO_IDLE_ALPHA` (0.7) — the chip visually recedes until its timer
starts, then snaps to full opacity in its running spot. Hit rect
follows the paint rect as always; smoke test tightened to pin the
flush position.

### Follow-up (same day): diagonal squares still hid under the circle — angle-aware orbit

The first cut guaranteed the 4 px sliver only at a square's near EDGE
(cardinal ring angles). But squares are axis-aligned widgets: at
diagonal angles it's the square's near CORNER that faces the circle,
and a corner reaches h·(√2 − 1) ≈ 14 px closer at the same ring radius
— with 2+ timers those squares still sat ~10 px under the grown rim.
`run_radius(n_timers, angle)` now solves, per square and per timer
count, for the radius whose NEAREST point (corner or edge, whichever
faces out at that angle) sits exactly `RUN_SLIVER` beyond the rim:
corner regime `(R·u − h)² + (R·v − h)² = gap²`, edge regime
`R = (gap + h)/u`, selected by whether the corner formula's weaker
axis clears the body (the two regimes meet continuously). Result: a
constant 4.00 px clearance at every angle — cardinal squares keep the
77.5 px orbit, 45° squares widen to 91.4 px with the grown circle
(83.4 px single-timer). Hovering can no longer tuck a running square
back under the rim either (`max(spread + RUN_GAP, run_radius)`), and
`window_side` grows to the 45° worst case (270 px for small habit
counts). Verified numerically at 0–90° in 15° steps and encoded in
the smoke test (`with 2+ timers every running square clears the grown
rim`); decision recorded as an ADR in the code graph.

## PC Bubble Widget — Auto-Detect Triggers on Typing Only (2026-08-26)

Auto-detect was still too sensitive after the kernel-timestamp fix:
clicking on or maximizing windows started timers, and even submitting
the edit-time dialog (with a mapped window like VSCode open behind
it) instantly re-started the just-edited habit. Root cause: the
"press inside the window" rule accepted ANY `EV_KEY` down event — and
mice/touchpads emit `EV_KEY` for button clicks too. The kernel-stamp
ordering can only disqualify the *raising* press; a click that lands
legitimately AFTER activation (the second click of a double-click
maximize, a submit click that closes a dialog and re-focuses the
mapped window behind it) is indistinguishable from "working in the
window" by any timestamp rule. Decision: **typing is now the only
auto-start trigger.** `_buffer_times` only counts presses whose evdev
code is `< 0x100` — the `KEY_*` keyboard range; `BTN_*` codes (mouse
buttons `0x110+`, touch `0x14a+`, stylus, gamepad) never qualify —
and `InputActivityMonitor.last_press` was renamed to `last_key` to
make the semantics explicit. Clicks and mouse movement were demoted
to plain *activity*: they still refresh the idle clock (a running
auto timer is no longer stopped while the mouse works — previously
mouse movement already did this via `last_activity`), but they can
never START or RESUME one; resuming after an idle auto-stop likewise
demands a fresh keystroke. Degraded mode (no `input` group → no
evdev) is unchanged: focus alone drives the timer. Smoke-test `[8]`
gained `evdev: mouse BUTTON click is not a trigger (typing only)`
(BTN_LEFT + BTN_TOUCH) and the click-start check became
`typing inside the window auto-starts`; decision recorded as an ADR
in the code graph.

### Follow-up (same day): triggers went blind after hours — heartbeat watchdog + diagnostics

Report: auto-detect worked right after launch but stopped triggering
once the widget had been sitting unused for a while. Live inspection
of a running instance (evdev fds, `auto-detect-input` thread, DBus
service, `isScriptLoaded`) showed everything healthy *after* a
restart, so the failure is a slow silent death with two structural
suspects, both now addressed:

- **The KWin watchdog couldn't see a stopped-but-loaded script.**
  `isScriptLoaded` returns true for a script KWin has *stopped*
  (script-engine crash, scripting-console stop, Plasma cleanup), and
  from then on no active-window push ever arrives — auto-detect goes
  blind on the window side while every check looks green. The v5
  watcher script now pings a `heartbeat` push every 30 s; `_on_active`
  treats `heartbeat` like `caption` (refreshes state, never re-arms
  the press rule) and stamps `last_push_at`; once a heartbeat has
  been seen, the watchdog reinstalls the script on a push silence
  > 2 intervals. Getting the timer to work took a live probe of the
  script engine: `QTimer` exists but is exposed PROPERTY-style —
  `setInterval()` is undefined, and the v4 script that called it
  threw and was DISCARDED by KWin (hooks gone, `isScriptLoaded`
  false, only the load-time push ever arriving). v5 assigns
  `hb.interval = 30000` directly and wraps the timer setup in
  try/catch so a timer-less engine degrades to event pushes;
  verified live: script stays loaded and heartbeats arrive every
  30 s.
- **The evdev thread could die (or leak fds) without a trace.**
  `_scan_devices` leaked its probe fd when the first ioctl failed
  (rescans run every 30 s for the process's whole life), and an
  unexpected exception in `_loop` would kill the thread silently.
  The probe now closes on failure, and the whole loop is wrapped so
  a crash is logged before re-raising.

New best-effort diagnostics in `~/.config/pc_bubble_widget/
auto_detect.log` (capped at 256 KB): watcher installs, watchdog
reinstalls (with the reason), input-device churn (`+eventN
-eventM`), input-thread exit/crash, controller start, and a
5-minute `tick-alive` snapshot (active class, idle, key age, device
count) — any future "stopped working" report is now readable from
the log alone. Smoke test `[8]` gained heartbeat-semantics and
watchdog stale/fresh checks (199 checks, all passing); decision
recorded as an ADR in the code graph.

## PC Bubble Widget — Circle Menu: Tail Bridge Dashboard (2026-08-26)

Right-clicking the circle now has a **Tail bridge dashboard…** entry
(between *Today's history…* and *Settings…*) that opens
`http://localhost:8001/` in the system browser. The URL lives in
`TAIL_DASHBOARD_URL` and the opener is a module-level seam
(`open_tail_dashboard`) so the smoke test can intercept it — section
`[10]` asserts the URL, the spawn, and the fallback without actually
launching a browser (202 checks, all passing).

### Follow-up (same day): Wayland drags of the grown circle stopped every timer

Dragging the bubble when the center circle is grown (multiple timers)
stopped all timers — the regression was Wayland-only:
`_arm_core_action` used to call `startSystemMove()` at press and then
fire the armed action *immediately* (the compositor's move grab eats
the release, so waiting for it was thought impossible). That
press-time shortcut meant the stop-all ran before any drag could be
recognised. Now the press only arms the action; the system move is
started from `mouseMoveEvent` once the pointer crosses
`DRAG_THRESHOLD` (calling `startSystemMove()` from a move event is
legal — the still-held button provides the serial, the same trick the
squares use). A press that never wanders past the threshold still
fires on release, so quick clicks behave exactly as before. Smoke test
`[5c]` fakes the compositor-move path and pins all four behaviours
(206 checks, all passing).

The first cut used `QDesktopServices.openUrl` — and silently did
nothing on this machine. Root cause, traced live: the default browser
is a custom Firefox build (`/opt/firefox132`, registered via a
`userapp-Firefox-*.desktop` handler) whose **X11 startup dies with
"cannot open display"** when spawned from terminal-launched processes.
Every step of the plain chain reports success (`openUrl` → True,
`xdg-open` → exit 0) while no browser appears. With
`MOZ_ENABLE_WAYLAND=1` in the child environment firefox hands the URL
to the already-running instance instead — so the opener now spawns
`xdg-open` with that flag injected (harmless for non-Mozilla handlers)
and keeps `QDesktopServices` as the fallback when `xdg-open` is
missing. NB: the same stale-handler quirk silently breaks link-opening
for *any* app on this system that goes through `xdg-open` without the
flag.

## PC Bubble Widget — Multiple Auto-Detect Triggers per Habit (2026-12-21)

A habit is no longer limited to ONE window association. Its mapping is
now a **list of triggers** — each trigger is a full `MappingRule` (window
class + its own `title_matches` / `title_exceptions`) — and the timer
runs while you type in a window that matches **any** of them. One habit
can follow the same work from a terminal into an editor project without
the session being chopped: switching straight from one trigger's window
to another's keeps the same session running, exactly like staying inside
a single window did; only a window no trigger covers auto-stops it.
Every other rule is unchanged and applies per habit as before (press
inside the window, idle stop, manual-stop suppress, A chip).

- **Model** (`auto_detect.py`): `_mappings` is `{habit: [MappingRule, …]}`.
  `mapping_for()` returns the non-empty list (or `None`), `set_rules()`
  installs a whole list, `set_rule()` keeps the quick picker's "first
  trigger" path, and `matched_rule(habit)` names the trigger matching
  the active window — the `▶ auto (…)` flash now shows the trigger that
  actually fired instead of the whole mapping. One helper,
  `_active_match(rules)`, is the single place that turns a window into
  "this habit is being worked on" for both the tick loop and the flash.
- **Config is upgraded in place, no migration step**: `rules_from_json()`
  reads every form the file has ever held — a legacy bare `"class"`
  string, a single rule dict, or the current list of rule dicts — and
  the file is rewritten in list form on the next save.
- **Editor** (`pc_auto_detect_dialog.py`): the trigger list is a stack
  of self-contained groups ("Trigger 1", "Trigger 2", …), each with its
  own window class, "Pick window…", "Remove trigger" and side-by-side
  only-when / except-when pattern lists, inside a scroll area so many
  triggers stay on screen. "Add trigger…" goes straight to the window
  picker (and falls back to a blank trigger to type into when no
  desktop backend can list windows). The summary is live for every edit
  (pattern add/edit/remove, class edit, trigger add/remove — the old
  editor only followed the class field), "Test" names the trigger that
  matches the active window, an untouched blank slot is skipped on OK,
  a trigger with patterns but no class blocks the save, and OK with no
  triggers left clears the mapping.
- Square menu: the trigger summary is now one disabled bullet per
  trigger under "Auto-detect triggers (any one):", and "Edit trigger…"
  became "Edit triggers…". `open_window_picker` ticks every class the
  habit already reacts to (`mapped_classes()`).
- Smoke tests: new section **[8a]** (multi-trigger start/continue/stop
  across a konsole + editor pair, per-trigger exceptions, `matched_rule`,
  list persistence round-trip, the legacy-string/rule-dict/list upgrade
  path) and extended **[8b]** (multi-trigger editor: listing, live
  summary, test, blank-slot skip, class-less block, renumbering, the
  no-backend fallback, empty-save clears). 237 checks, all passing.
  Also fixed a pre-existing hermeticity bug in **[8c]**: the controller
  loads the *real* config at construction, so a real `auto_disabled`
  list leaked into the "paused habits persist" assertion and failed on
  any machine with a paused habit — the test now resets it alongside its
  `_mappings` override.
