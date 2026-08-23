# ADR: PC-widget history corrections + title-rule auto-detect triggers

**Date:** 2026-08-23
**Status:** accepted

## Context
Two requirements for the PC bubble widget: (1) a right-click "Today's
history" view where every event sent to the Android app today is
editable/deletable with linked start/end/duration; (2) auto-detect
triggers that discriminate between windows of the SAME application
(e.g. a writing-related VSCode project must not fire the Programming
timer, and must be the only trigger for a Writing habit).

## Decisions

1. **Local history log, not the bridge, is the source of truth for
   "today".** The bridge prunes events once the phone acks them, so
   `pc_widget_history.py` appends every queued event at stop time to
   `~/.config/pc_bubble_widget/history.json` (14-day prune). Entries
   whose bridge write failed get a local id + `status: failed` and are
   never corrected (the phone never saw them).

2. **Corrections are new event kinds, not mutations.** Edits/deletes
   queue `session_edit` / `session_delete` events carrying `ref_id`
   (original bridge event id) + `orig` (the exact payload the phone
   applied). The phone undoes `orig` then, for edits, applies the
   corrected values — two separate atomic writes so midnight-crossing
   edits undo on the old date and apply on the new.

3. **Capability gate via `event_kinds`.** The bridge degrades unknown
   kinds to `tap` (double-count hazard), so the phone advertises
   `event_kinds: [...]` in the config it pushes; the widget only
   queues corrections when the list contains `session_edit`. Old
   phones therefore keep the widget in local-only edit mode.

4. **Signed clamped slot adjustment.** `HabitsRepository
   .incrementHabitSlotsForDate` filters negative increments, so a new
   `adjustHabitSlotsForDate` applies signed deltas clamped at zero and
   drops keys that land on zero. Sessions always undo; max-one-capped
   taps undo only when the timestamp they wrote proves they were
   applied. Conditional-link feeds are NOT retro-adjusted (the feed
   amount depended on the source count at original apply time).

5. **MappingRule = class + title substrings.** `title_matches`
   (only-when) and `title_exceptions` (except-when) are
   case-insensitive caption substrings — discriminating enough for
   "which project is this editor window on" while staying predictable.
   KWin watch script v2 adds a `captionChanged` hook; the X11 backend
   polls `xdotool getwindowname`; `_tick` re-arms (clears `_suppress`)
   whenever the full rule stops matching, caption included. Config
   stays backward-compatible: legacy plain-string mappings load as
   class-only rules.

## Consequences
- Bridge (`bridge_server.py` in the tail repo) whitelists the two new
  kinds and passes `ref_id`/`orig` through.
- Phone (`PcEventQueue.kt`) parses `PcHabitEvent.orig/refId` and gains
  `applyCorrection`; `HabitViewModel.pushPcWidgetConfig` and the
  processor's own push advertise `event_kinds`.
- New PC dialogs: `pc_history_dialog.py` (linked editor) and
  `pc_auto_detect_dialog.py` (rule editor with raw-window picker and
  live rule tester).
- Smoke test sections [1b] and [8] cover both features end-to-end
  against the FakeBridge.
