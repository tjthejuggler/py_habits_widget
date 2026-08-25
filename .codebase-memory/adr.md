# ADR: StopEditDialog as a bubble-native popup (2026-08-25, refined same day)

## Context
The ✎-chip / "Stop and edit times…" popup was a plain modal QDialog. Because BubbleWidget is an override-redirect always-on-top window (FramelessWindowHint | WindowStaysOnTopHint | X11BypassWindowManagerHint), any normal managed dialog stacks BEHIND it — the popup appeared under the widget and had to be dragged away before use.

## Decision
StopEditDialog (pc_bubble_widget.py) becomes a bubble-native popup:
1. It shares the bubble's exact window-flag set (incl. X11BypassWindowManagerHint). Override-redirect windows stack by raise order, and its showEvent raise_()s it above the bubble — it can never sink behind the widget. App-modality still blocks input to the bubble.
2. position_below(anchor) centers it directly under the anchor's frameGeometry with an 8 px gap, flips above when the screen ends first, clamps to the screen otherwise. Caller (PcBubbleApp.stop_and_edit) pins the ring spread while it is open, like context menus.
3. Aesthetic: frameless + WA_TranslucentBackground with a hand-painted rounded panel (BG_COLOR fill, 2 px BORDER_RUN rim) and dark QSS (STOP_EDIT_QSS) for fields/buttons/labels — same palette as the widget, no OS chrome.
4. Fields are TIME-ONLY ('HH:mm', no calendar popup): the timer is always for today; a session crossing midnight simply rolls into tomorrow under the hood. Each QDateTimeEdit hides its native spin arrows and gains ▲/▼ stepper pairs (auto-repeat: 350 ms delay / 70 ms interval) that step ±60 s per click and roll over the hour; the fields remain fully keyboard-editable. End-before-start invariant preserved via minimumDateTime coupling.
5. Wayland fallback: window title "Tail PC Widget Edit" is matched by keep_above_v4.js (KWin script auto-loaded via DBus) for sessions where the widget runs without QT_QPA_PLATFORM=xcb.

## Consequences
- The dialog is invisible to the WM (no decoration/taskbar entry) — intentional; Enter/Escape still work via QDialogButtonBox defaults, steppers have autoDefault=False so Enter stays on ✓ Stop.
- Smoke test §[4b] locks in flags, translucency, below-widget placement, on-screen containment, time-only format, ±1-min stepping, hour rollover, start-past-end bumping, manual typing, and cancel-keeps-running.
