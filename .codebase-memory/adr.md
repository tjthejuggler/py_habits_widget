# ADR: PC bubble widget runs under XWayland (xcb), not native Wayland

**Date:** 2026-08-24
**Status:** Accepted

## Context
The Ubuntu upgrade moved this machine to a Wayland session (Plasma 6.6, XDG_SESSION_TYPE=wayland). The PC bubble widget (`pc_bubble_widget.py`) is architected around X11-only mechanics:
- `Qt.X11BypassWindowManagerHint` → click-anywhere always-on-top overlay (ignored on Wayland)
- manual `QWidget.move()` dragging (impossible on Wayland; clients cannot position their own windows)
- global `QCursor.pos()` polling for the hover-spread proximity effect (frozen outside our windows on Wayland)

After the upgrade the widget rendered but was not draggable, not clickable, and auto-detect was unusable in practice.

## Decision
1. `start_pc_bubble.sh` exports `QT_QPA_PLATFORM=xcb` so the widget runs under XWayland, restoring all X11 semantics (drag, input, overlay stacking, cursor polling, persisted positions).
2. `BubbleWidget.begin_widget_drag()` tries the compositor `startSystemMove()` ONLY when `QApplication.platformName() != 'xcb'`. On xcb, Qt posts `_NET_WM_MOVERESIZE`, which no WM honors for bypass-WM (override-redirect) windows while still reporting success — the drag would silently die. On xcb the manual offset drag is used instead (the long-proven path).
3. Auto-detect stays platform-independent: `_KWinBackend` talks to KWin over DBus (verified live on Plasma 6.6: active-window events arrive instantly) and the idle monitor reads evdev directly. Backend choice in `AutoDetectController._make_backend()` does NOT depend on the Qt platform.

## Consequences
- The Wayland-native workarounds added earlier (startSystemMove path, KWin keep-above script, hover self-heal) remain as inert fallbacks if xcb is ever unavailable; they are skipped/no-ops under xcb.
- If a future distro removes XWayland, the widget needs a real Wayland port (layer-shell protocol via a Qt layer-shell platform plugin is the candidate).
- Related ops decision: the `py_habits_widget` venv was untracked from git (it had been committed before being gitignored, causing ~46k-file queues on every rebuild); `requirements.txt` is the rebuild recipe.