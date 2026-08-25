# ADR: Auto-detect press gating uses kernel evdev timestamps, not read-time

**Date:** 2026-08-25
**Status:** Accepted (supersedes the read-time stamping introduced in a817606f)

## Context
The auto-detect state machine (`AutoDetectController._tick`) only auto-starts a
habit timer when a real key/button press landed INSIDE the mapped window AFTER
it became active: `interacted = last_press > focus.changed_at`. Two independent
delivery paths feed that comparison:

- `InputActivityMonitor._loop` (daemon thread): reads /dev/input/event*.
- `_FocusTracker.changed_at` (Qt main thread): stamped when KWin's activation
  DBus signal (windowActivated → force re-arm) is processed.

Both timestamps used to be `time.monotonic()` taken *when each thread got
around to processing its event*. The press that RAISES the mapped window
(taskbar click, alt-tab Tab keydown, title-bar click) travels BOTH paths at
once, so which stamp landed first was a pure GIL/scheduler race. Whenever the
Qt thread processed the activation first, the raising press compared as
"newer than the focus change" → `interacted` passed → the timer auto-started
on the next 1-second tick from merely toggling to the window (and mouse
movement kept `user_active` true, so "window just open" also felt triggering).

## Decision
Stamp `last_press` (and `last_activity`) with the **kernel event timestamp**
from the evdev `timeval` (first two fields of `input_event`). `_buffer_has_press()`
was replaced by `_buffer_times()` returning `(last_event_ts, last_press_ts)`.

**Critical detail discovered by live measurement on this machine:** evdev
timestamps are NOT natively CLOCK_MONOTONIC — the kernel stamps input events
with CLOCK_REALTIME (wall clock) by default (verified: 1566/1566 live events
had timestamps ahead of `time.monotonic()`). Comparing wall-clock presses
against monotonic `changed_at` would make `interacted` always true. Therefore
`InputActivityMonitor._scan_devices` switches every opened fd to
CLOCK_MONOTONIC via `EVIOCSCLOCKID` (`0x400445a0` = `_IOW('E', 0xa0, int)`
per this system's linux/input.h — note the nr is 0xa0 here, older references
say 0x64). As a safety net, `_loop` performs a one-time clock-domain check
(first parseable timestamp must be within 5 s of `time.monotonic()`); if the
domain doesn't match (ioctl unsupported), it falls back to the old read-time
stamping rather than comparing across clocks.

Why kernel timestamps make the rule race-free by construction: the kernel
stamps the raising press *before* KWin's libinput can read it, and
`focus.changed_at` is stamped only after KWin processed the activation and
DBus relayed it to us, so `press_ts <= changed_at` always holds for the
raising press. A genuine press inside the window (≥ human reaction time
later) still satisfies `press_ts > changed_at`.

## Consequences
- Alt-tab / taskbar / title-bar toggling to a mapped window can never
  auto-start its timer; only typing or clicking inside it can.
- The same guarantee strengthens `resumed` (post-idle-stop restart) and the
  manual-stop suppress (`_auto_stopped_at`), which compare against
  `last_press`.
- Known limitation (unchanged): evdev is global — a press on a non-window
  surface (panel, krunner) while the mapped window stays focused still counts.
  Wayland security prevents per-window input attribution without compositor
  support.
- Smoke test encodes the race: kernel-ts extraction checks, the "taskbar
  click / alt-tab raise does NOT auto-start" check uses a raising press
  stamped 20 ms before the activation, and a wall-clock-domain device
  triggers the read-time fallback.
