#!/usr/bin/env bash
set -u

WIREPROXY_BIN="/home/haikal/.local/bin/wireproxy"
WIREPROXY_CONF="/home/haikal/.config/warp-proxy/wireproxy.conf"
PROBE_URL="https://www.cloudflare.com/cdn-cgi/trace"
PROXY_ADDR="http://127.0.0.1:18080"

WP_PID=""

start_wireproxy() {
    "$WIREPROXY_BIN" -c "$WIREPROXY_CONF" &
    WP_PID=$!
    echo "[WATCHDOG] Started wireproxy (pid=$WP_PID) at $(date '+%Y-%m-%d %H:%M:%S %Z')"
}

stop_wireproxy() {
    if [ -n "$WP_PID" ] && kill -0 "$WP_PID" 2>/dev/null; then
        kill "$WP_PID" 2>/dev/null || true
        for _ in 1 2 3 4 5; do
            if ! kill -0 "$WP_PID" 2>/dev/null; then
                break
            fi
            sleep 0.5
        done
        if kill -0 "$WP_PID" 2>/dev/null; then
            kill -9 "$WP_PID" 2>/dev/null || true
        fi
        wait "$WP_PID" 2>/dev/null || true
    fi
    WP_PID=""
}

cleanup() {
    trap - INT TERM EXIT
    stop_wireproxy
    exit 0
}

trap cleanup INT TERM EXIT

start_wireproxy
sleep 8
fail_count=0

while true; do
    if [ -z "$WP_PID" ] || ! kill -0 "$WP_PID" 2>/dev/null; then
        echo "[WATCHDOG] wireproxy exited; restarting... at $(date '+%Y-%m-%d %H:%M:%S %Z')"
        wait "$WP_PID" 2>/dev/null || true
        start_wireproxy
        fail_count=0
        sleep 8
        continue
    fi

    if env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
        curl -sf --max-time 6 -x "$PROXY_ADDR" "$PROBE_URL" | grep -Eq "warp=(on|plus)"; then
        fail_count=0
    else
        fail_count=$((fail_count + 1))
        if [ "$fail_count" -ge 2 ]; then
            echo "[WATCHDOG] wireproxy tunnel unhealthy (2 consecutive failures); restarting to rebind UDP socket... at $(date '+%Y-%m-%d %H:%M:%S %Z')"
            stop_wireproxy
            sleep 1
            start_wireproxy
            fail_count=0
            sleep 8
            continue
        fi
    fi

    sleep 20
done
