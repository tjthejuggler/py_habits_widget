# ADR: Angle-aware running-square orbit (pc_bubble_widget ring layout)

Date: 2026-08-25
Status: Accepted

## Context
The PC bubble widget's center circle grows from 64 px to 80 px (BUBBLE_D_MULTI) once 2+ timers run. Running habit squares are larger (SQUARE_D_RUN 67 px) axis-aligned widgets placed on a ring at fixed per-square angles (radians(90 − i·360/n)). Users reported the grown circle covering the running squares. A first fix (radius = rim + 4 + half-side) only guaranteed clearance at the square's near EDGE midpoint, i.e. at cardinal ring angles; at diagonal angles the square's near CORNER faces the circle and reaches half-side·(√2 − 1) ≈ 14 px closer, leaving ~10 px of overlap under the grown rim.

## Decision
`run_radius(n_timers, angle)` computes, per square and per timer count, the ring radius at which the square's NEAREST point to the circle center sits exactly RUN_SLIVER (4 px) beyond the actual rim (core_bubble_d(n)/2):

- Corner regime (both direction cosines clear the half-side): solve (R·u − h)² + (R·v − h)² = gap² → R = h·(u+v) + √(gap² − h²(2 − (u+v)²)).
- Edge regime (weaker axis projects inside the body): R = (gap + h)/u.
- Regime selected by whether the corner solution's weaker-axis extent exceeds h; the two regimes meet continuously (empty "neither" band).
- Default angle π/4 is the worst case, used by window_side() for window headroom (the window cannot resize at runtime on Wayland).

`_target_radius` uses this per-square radius at rest, and max(spread_r + RUN_GAP, run_radius) when hovered so a running square never tucks back under the rim. Idle/indicator squares keep the original TUCK_R/REST_R behaviour (black-hole tuck behind the circle is intentional for them).

## Consequences
- Constant 4.00 px rim-to-square clearance at every ring angle and both circle sizes (verified numerically 0–90° in 15° steps; smoke test: "with 2+ timers every running square clears the grown rim").
- The ring is no longer a perfect circle for running squares: diagonal squares orbit wider (91.4 px vs 77.5 px cardinal, 2+ timers) — every square individually "just clears" the circle.
- Window grows to the 45° worst case (270 px for small habit counts; dominated by the spread ring for n ≥ 6 habits).
- Geometry lives in pc_bubble_widget.py: run_radius(), window_side(), _target_radius(); constants RUN_SLIVER, RUN_GAP.