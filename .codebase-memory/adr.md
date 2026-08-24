# ADR: Auto-resume requires a press after the auto-stop (resumed gate)

**Date:** 2026-08-24 (follow-up to the v3 caption-race ADR)
**Status:** Accepted

## Context
After fixing the caption race, the user reported the visible idle-countdown vanished on mere mouse movement before it could be clicked. Cause: `user_active` in `AutoDetectController._tick` is refreshed by ANY evdev input (movement included), and with `interacted` no longer being reset by caption churn, the start branch re-fired `on_start` → `cancel_pending_stop` on hover alone — both while the countdown was pending and right after it expired.

## Decision
`_tick()` stamps `_auto_stopped_at[habit] = time.monotonic()` whenever the controller requests a stop, and the start branch requires `resumed`: `last_press > _auto_stopped_at.get(habit, 0)` (always True in degraded no-input mode). The stamp is popped on successful restart. Combined with `interacted` (press after the last focus change), auto-start/resume now fires only on an actual key/button press in the mapped window — never on hover or movement. Movement still keeps a RUNNING timer alive (idle-stop rule unchanged).

## Consequences
- The countdown survives cursor movement; it is dismissed only by a real press in the mapped window (session continues) or by clicking the chip (session continues, user-owned) or expiry (session finalized retroactively).
- After countdown expiry, a new session starts only on the next real press, not on movement.
- Smoke-test section [8] covers: idle stop fires → movement does not restart → press resumes → leaving still stops.
