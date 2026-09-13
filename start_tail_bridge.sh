#!/bin/bash
# start_tail_bridge.sh — ensure the Tail Bridge (port 8001) is up.
#
# The bridge is normally managed by tail-supervisor.service; this script is
# for manual/foreground use and for checking why the widget can't reach it.
#
# Usage:
#   ./start_tail_bridge.sh            # start if not running, wait, verify
#   ./start_tail_bridge.sh --status   # just report bridge + supervisor state
#
# Widget side (pc_widget_sync.py) talks to http://127.0.0.1:8001 and needs
# the ANDROID_PROXY_KEY from the bridge's .env — both handled by the
# canonical launch paths below.

BRIDGE_DIR="/home/twain/AndroidStudioProjects/tail/tail_bridge"
SUPERVISOR_SERVICE="tail-supervisor.service"
HEALTH_URL="http://127.0.0.1:8001/health"
LOG_FILE="/tmp/tail-bridge.log"

bridge_up() {
    curl -s -m 3 -o /dev/null -w '%{http_code}' "$HEALTH_URL" 2>/dev/null | grep -q 200
}

status() {
    echo "── Bridge health ($HEALTH_URL)"
    if bridge_up; then
        echo "   ✓ UP: $(curl -s -m 3 "$HEALTH_URL" | head -c 200)"
    else
        echo "   ✗ DOWN"
    fi
    echo "── Supervisor"
    systemctl --user is-active "$SUPERVISOR_SERVICE" >/dev/null 2>&1 \
        && echo "   ✓ $SUPERVISOR_SERVICE active" \
        || echo "   ✗ $SUPERVISOR_SERVICE inactive"
    echo "── Listeners on 8001 (expect 127.0.0.1; tailscale-IP sockets belong to tailscaled)"
    ss -tln | grep ':8001 ' || echo "   (none)"
}

if [ "$1" = "--status" ]; then
    status
    exit 0
fi

if bridge_up; then
    echo "Tail bridge already running."
    status
    exit 0
fi

# Preferred path: bring up the supervisor (it also manages garmin-proxy,
# movie-watcher and the periodic fetchers).
if ! systemctl --user is-active "$SUPERVISOR_SERVICE" >/dev/null 2>&1; then
    echo "Starting $SUPERVISOR_SERVICE…"
    systemctl --user start "$SUPERVISOR_SERVICE"
    # give the supervisor's staggered daemon starts a moment
    for _ in $(seq 1 10); do
        bridge_up && break
        sleep 2
    done
fi

# Fallback: supervisor active but bridge still down → start a standalone
# uvicorn on loopback (matches tail_services.toml; harmless duplicate only
# if the supervisor's copy is mid-restart).
if ! bridge_up; then
    echo "Supervisor did not bring the bridge up — launching standalone uvicorn…"
    cd "$BRIDGE_DIR" || exit 1
    set -a; . ./.env; set +a
    nohup ./venv/bin/uvicorn bridge_server:app --host 127.0.0.1 --port 8001 \
        >>"$LOG_FILE" 2>&1 &
    echo "  pid=$! log=$LOG_FILE"
    for _ in $(seq 1 10); do
        bridge_up && break
        sleep 2
    done
fi

if bridge_up; then
    echo "✓ Tail bridge is up."
    status
else
    echo "✗ Tail bridge still not responding — inspect:"
    echo "    journalctl --user -u $SUPERVISOR_SERVICE -n 50"
    echo "    tail -50 /home/twain/AndroidStudioProjects/tail/supervisor.log"
    echo "    tailscale serve status   # tailscaled owns tailscale-IP:8001"
    status
    exit 1
fi
