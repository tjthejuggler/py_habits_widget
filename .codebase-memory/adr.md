# ADR: PC bubble widget offline backlog — timer data is never lost

Date: 2026-08-24
Status: accepted

## Context
The PC bubble widget uploads habit-timer events in two hops: widget → local Tail Bridge (FastAPI, 127.0.0.1:8001) → phone (long-poll + watchdog drain, acked events pruned by the bridge). Two offline scenarios:
1. Phone off-network, bridge up — already safe: the bridge persists un-acked events in ~/.config/tail_bridge/ and the phone drains them on reconnection.
2. Bridge unreachable (crashed/not started/PC reboot) — was a data-loss hole: append_event() returned None, the event landed in ~/.config/pc_bubble_widget/history.json with status "failed" and was never re-sent.

## Decision
Add a durable widget-side backlog for scenario 2:
- pc_widget_history.failed_entries() lists unsent entries (oldest day first); mark_sent(entry_id, event_id) flips one to "sent", swapping the local id for the bridge-assigned id (corrections reference it), dropping the stale correction marker and stamping replayed_at.
- _prune() never drops unsent entries: old day buckets keep only their "failed" entries, so the backlog outlives KEEP_DAYS (14 d) for any downtime length.
- BubbleWidget arms _replay_pending on a failed bridge write (and at startup from leftover history). _poll_acks() — which already probes the bridge every 1–30 s — flushes the backlog via _replay_failed_events() only on a poll where the bridge answered, so sends are never attempted against a dead bridge (no UI-thread timeout stacking). Replayed events then flow through the normal pending-badge → phone-ack path.
- Replay semantics: entries re-send with their CURRENT values — edits made in the history dialog while offline are folded into the replayed event (no correction needed; the phone never saw the original), deletions simply never replay.

## Consequences
- Timer data is never lost: it uploads whenever the bridge (and then the phone) returns.
- At-least-once delivery per event; the phone's apply path treats events as additive (taps/sessions), and corrections remain gated on the phone advertising event_kinds.
- Failed correction events (session_edit/session_delete queued while the bridge is down) are still NOT backlogged — the dialog flags them to the user; local entry values remain authoritative for a future manual re-edit. Documented as a known boundary.
- Smoke-test section [7b] covers: stop-while-down → failed entry → offline edit → bridge restart → replay carries edited values → id swap → badge → ack; prune-keeps-unsent; mark_sent guards. Fixture note: [1b]'s deliberate failed entry must be removed so widget construction starts with an empty backlog (startup replay otherwise queues an extra event and perturbs ack-flash layout checks).
