# ADR: Bubble widget input region shaped to the visible UI (click-through margins)

Date: 2026-08-26
Status: accepted

## Context
The PC bubble widget (pc_bubble_widget.BubbleWidget) is a frameless translucent
always-on-top window sized for the WORST-CASE spread ring (~220 px square,
window_side(REST_R)) because Wayland forbids runtime resizes. Only the ~64 px
center circle (80 px while 2+ timers run), its rim chips and the habit squares
are painted. Without a mask the whole square is the native input region, so
clicks on the large transparent margins around the visible bubble were swallowed
by the widget (starting a drag / opening the menu) instead of reaching the
windows behind it.

## Decision
Shape the window's input region to exactly the visible UI via QWidget.setMask()
(X11: XShape input region; Wayland: wl_surface input region):

- BubbleWidget._update_input_mask() builds a QRegion = ellipse of
  core_bubble_d(len(timers)) + 4 px (2 px border pen + antialias edge) at the
  window center, united with the core's badge_rects() (x/back/auto/count chips,
  translated by core.pos()) and every square's geometry().
- setMask() only fires when the region changed (cached in self._input_mask) —
  squares glide at ~60 Hz while the ring spreads and the mask tracks them.
- Refresh hooks: _anim_step (every animation frame + final settle frame, which
  also covers start_timer/stop_timer/cancel_timer via _kick_anim),
  rebuild_squares (new squares / window side), _apply_layout_now (snap layout),
  _on_tick 1 Hz (rim chips appear/vanish without any layout change).

## Consequences
- Clicks outside the painted pixels fall through to the windows behind.
- X11 approach-spread is unaffected (_check_proximity polls the GLOBAL cursor
  via QCursor.pos(), which ignores the input mask).
- On Wayland the ring now spreads only once the pointer touches a visible
  pixel (Enter/Leave are the only trigger there) — inherent to the request.
- Child squares keep receiving events because their full rects are inside the
  mask; the mask also clips painting, but it only ever covers painted areas.
- PyQt5 note: use QRegion.united(), not unite() (removed in this PyQt5 build).
