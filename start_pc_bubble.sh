#!/bin/bash
# Starts the PC floating bubble widget (Tail habits) with the project venv.
#
# QT_QPA_PLATFORM=xcb: the Ubuntu upgrade switched the session to Wayland
# (Plasma 6), where the widget's X11 mechanics are dead — no manual
# move()-based dragging, X11BypassWindowManagerHint (always-on-top,
# click-anywhere overlay) ignored, and no global cursor polling. XWayland
# (DISPLAY is set) restores the full X11 behaviour; auto-detect keeps
# using the platform-independent KWin DBus backend either way.
export QT_QPA_PLATFORM=xcb
cd /home/twain/Projects/py_habits_widget
exec ./py_habits_widget/bin/python /home/twain/Projects/py_habits_widget/pc_bubble_widget.py
