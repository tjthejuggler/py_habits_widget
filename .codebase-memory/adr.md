# ADR-2026-09-13: Tail services bind loopback-only behind tailscale serve; single manager for the bridge

## Context
The PC tail bubble widget (pc_bubble_widget.py + pc_widget_sync.py) talks to http://127.0.0.1:8001 (FastAPI tail_bridge). On 2026-09-13 the widget showed no data because the bridge was dead: tail-bridge.service had crash-looped 150+ times with "[Errno 98] address already in use" on 0.0.0.0:8001, and garmin-proxy crash-looped identically on 0.0.0.0:8000.

Investigation showed the port squatters were bound exactly to the Tailscale IPs (100.79.198.62 and fd7a:115c:a1e0::/48) on ports 8000 and 8001 — invisible to user-level lsof because they belong to root tailscaled. `tailscale serve` was configured to expose 8000/8001 to the tailnet, proxying to 127.0.0.1. Any uvicorn binding 0.0.0.0 therefore collides with tailscaled's sockets on the Tailscale IPs.

A second, independent conflict existed: two managers raced for port 8001 — the legacy tail-bridge.service user unit AND tail-supervisor.service (tail_services.toml), each launching its own uvicorn.

## Decision
1. All local uvicorn daemons behind tailscale serve bind 127.0.0.1 (loopback) only — tailscaled forwards tailnet traffic to loopback anyway, so 0.0.0.0 buys nothing and only causes EADDRINUSE. Applied in tail_services.toml, bridge_server.__main__, and both systemd unit templates.
2. tail-supervisor.service is the single manager of tail-bridge; the legacy tail-bridge.service unit is disabled (systemctl --user disable --now) and kept only as a documented fallback.
3. New start_tail_bridge.sh in py_habits_widget provides manual start/status with health verification via the unauthenticated /health endpoint.

## Consequences
- The bubble widget's default PC_WIDGET_BRIDGE_URL (http://127.0.0.1:8001) works with zero configuration.
- Phone traffic over Tailscale continues to work via tailscale serve (unchanged).
- If tailscale serve is ever removed for a port, re-add --host 0.0.0.0 to expose it on the LAN.
- Exactly one process may bind 8001: do not re-enable tail-bridge.service while the supervisor manages it.