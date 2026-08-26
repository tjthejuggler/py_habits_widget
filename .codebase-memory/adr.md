# ADR: Wayland core click-vs-drag — never fire armed actions at press time

**Date:** 2026-08-26 (follow-up: circle menu tail bridge dashboard)
**Status:** Accepted

## Context
Dragging the bubble with the center circle grown (multiple timers
running) stopped every timer — a Wayland-only regression.
`_arm_core_action` called `startSystemMove()` at press and then fired
the armed action immediately, on the theory that the compositor's move
grab eats the release event so waiting for it was impossible. The
press-time fire meant stop-all ran before any drag could be
recognised; on X11 the manual-drag path already discriminated
correctly, which is why the bug looked intermittent.

## Decision
- A press on the core (or its all-timers chips) only ARMS the action
  (`_pending_core_action` + `_core_press`); nothing fires and no
  system move is started at press.
- `mouseMoveEvent` converts an armed press into a widget drag once the
  pointer crosses `DRAG_THRESHOLD`: cancel the action, then
  `begin_widget_drag()` — which calls `startSystemMove()` FROM the
  move event. That is legal on Wayland (the still-held button provides
  the serial); the squares already rely on this pattern.
- `mouseReleaseEvent` fires the action only if the press never became
  a drag. On Wayland the release still arrives because no compositor
  grab exists until the threshold is crossed.

## Consequences
- Click-vs-drag now behaves identically on Wayland and X11, and the
  first DRAG_THRESHOLD px of a core press do not move the widget
  (same tradeoff the squares always had).
- Rule for any future armed press action: never fire at press time to
  "work around" a grab; delay the grab instead and let move events
  discriminate.
- Smoke test `[5c]` fakes the compositor-move path
  (`_begin_system_move = lambda: True`) and pins: press does not stop
  timers, drag cancels, drag never stops, quick click still stops all
  (206 checks passing).