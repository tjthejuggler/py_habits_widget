# ADR: Auto-detect blindness watchdog — KWin script heartbeat + diagnostics

**Date:** 2026-08-26 (follow-up to typing-only ADR)
**Status:** Accepted (revised same day: v4 → v5 after live KWin engine probing)

## Context
After the typing-only change, user reported auto-detect works at launch but stops
triggering once the widget sits unused for a while. Live inspection of a running
instance (evdev fds open, `auto-detect-input` thread alive, DBus service registered,
`isScriptLoaded` true) showed everything healthy post-restart — the failure is a slow
silent death. Two structural gaps found:

1. `_watchdog_tick` only polled `isScriptLoaded`, but KWin keeps a STOPPED script
   "loaded" (script-engine crash, console stop, Plasma cleanup). A stopped script
   sends no active-window pushes ever again → auto-detect blind on the window side
   with all health checks green.
2. `_scan_devices` leaked its probe fd when the first ioctl failed (rescans run
   every 30 s for the process lifetime), and an unexpected exception in the evdev
   `_loop` would kill the input thread with no trace.

## Critical discovery (why v4 failed)
The v4 watcher called `hb.setInterval(30000)` — but the KWin (Plasma 6) script
engine exposes QTimer PROPERTY-STYLE: `setInterval()` does not exist as a method.
Calling it throws inside the script, and KWin then DISCARDS the entire script:
all hooks vanish and `isScriptLoaded` returns false after a successful load.
Verified empirically with dbus-monitor + probe scripts: `new QTimer()` works,
`hb.interval = N` property assignment works, `hb.start()` works; only the
setter-method form throws.

## Decision
- Watcher script is **v5**: a 30 s QTimer heartbeat push (reason 'heartbeat',
  placed LAST in the JS) created via property assignment:
  `var hb = new QTimer(); hb.interval = @H@; hb.timeout.connect(...); hb.start();`
  wrapped in try/catch so a missing QTimer degrades to event pushes only.
- `_on_active` treats 'heartbeat' like 'caption' (refreshes tracked state, never
  re-arms the press rule) and stamps `last_push_at` on ANY push; only a heartbeat
  flips `_heartbeat_seen`.
- Watchdog reinstalls the script when pushes go silent > 2 intervals after a
  heartbeat has been seen (isScriptLoaded check retained for the unloaded case —
  which is also how a v4-style load-time throw manifests). Reinstall resets
  `_heartbeat_seen` so proof must be re-established (no loops).
- `_scan_devices` closes the probe fd on ioctl failure; `_loop` wrapped in
  try/except/finally that logs crashes and thread exit.
- New `_diag_log` appends to `~/.config/pc_bubble_widget/auto_detect.log`
  (256 KB cap): watcher installs, watchdog reinstalls with reason, device churn
  (+eventN -eventM), thread exit/crash, controller start, and a 5-min `tick-alive`
  snapshot (cls, idle, key_age, devs, mappings).

## Consequences
- A stopped-but-loaded KWin script now self-heals within ~60–120 s; a discarded
  script (v4-style throw) is caught by the isScriptLoaded branch within ~30 s.
- Any future "triggers stopped working" report is diagnosable from the log alone.
- Heartbeat pushes refresh `active_class`/`active_caption` truthfully but can
  never start/stop timers (no focus re-arm).
- **Rule for all future KWin scripts:** never call Qt setter methods
  (`setInterval`, `setSingleShot`, …) — assign properties instead, and wrap
  optional engine features in try/catch so one bad call cannot discard the
  whole script. Verified live: v5 stays loaded and heartbeats arrive every 30 s.