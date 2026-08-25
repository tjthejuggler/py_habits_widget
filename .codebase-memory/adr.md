# ADR: Auto-detect manual-stop suppress semantics

**Date:** 2026-08-25
**Status:** Accepted

## Context
Every manual stop of a mapped habit arms a suppress in `AutoDetectController` so the still-focused window cannot instantly re-start what the user cancelled. The lift condition was class-level ("mapping no longer matches the active window"), which meant switching between windows of the SAME app (VSCode → VSCode, another project) never lifted it — auto-detect stayed dead until a different application was focused. This was reported as "auto timer doesn't work, no pattern".

## Decision
`_suppress` became `habit → (stop_time, focus.changed_at_at_stop)`. It lifts when ANY of:
1. the mapping stops matching the active window (old rule, kept as fallback),
2. a REAL window switch follows the stop — `focus.changed_at` moves past the captured value; same-class switches count, caption-only renames still do not (v3 caption-race semantics preserved),
3. `MANUAL_STOP_SUPPRESS_S` (5 s) elapses.

Additionally `note_manual_toggle` now stamps `_auto_stopped_at`, so a press must land after the stop for a restart (the stop click itself never re-qualifies the window) — mirroring the existing auto-stop `resumed` rule.

The square's A chip (pause, persisted in auto_detect.json) remains the ONLY lasting opt-out; a manual stop is a temporary suppress by design.

## Consequences
- Stop mid-typing → timer stays off for ~5 s or until a window switch; continued work in the mapped window then re-starts it (intended: active use of the mapped window = track it).
- Regression tests live in smoke-test section [8] ("manual stop holds…", "same-class window switch… re-arms", "suppress ages out…").
