# ADR: Core-level A/# chips and enlarged running geometry

Date: 2026-08-24 (follow-up to the A-chip ADR)
Status: Accepted

## Context
With per-habit A chips added, running squares (60 px body) and the 56 px center circle became cluttered. The core already had all-timers ✕/← chips; the same aggregation was needed for auto toggles and countdown dismissal.

## Decision
- Geometry: RUN_GROW 1.30 → 1.45 (running body 60 → 67 px), BUBBLE_D 56 → 64, CORE_PAD 14 → 18 (CORE_D 100). All layout math (REST_R, TUCK_R, spread radius, window size) derives from these constants, so a constant bump scales the whole ring coherently.
- `BubbleCore.badge_rects()` returns a dict: `x`/`back` (2+ timers, unchanged), `auto` + `auto_on` (2+ running timers are auto-mapped; green only while ALL armed), `count` (2+ pending auto-stop countdowns; red countdown styling with a `#` glyph, upper-left rim). The container's mousePressEvent dispatches all four chips through one (key, action) table.
- Core A click → `PcBubbleApp.toggle_auto_all()`: flips every running mapped habit to the opposite of "all armed"; pausing also cancels their pending countdowns. Core # click → `BubbleWidget.cancel_all_pending_stops()`: dismisses every countdown, sessions keep running. Core repaints are wired into request/cancel pending-stop and refresh_auto_states.

## Consequences
- One-click bulk control mirrors the ✕ (discard all) / ← (backdate all) precedent; per-habit chips remain the granular path.
- badge_rects' tuple→dict change is internal (two call sites, both updated; smoke test updated accordingly).
- Smoke-test sections [2b]/[3b] cover chip visibility conditions, routing, and the bulk actions.