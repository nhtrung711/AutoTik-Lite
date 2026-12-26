#!/bin/sh
# Optional userspace Tailscale side-process for unprivileged containers (UID 10001).
# Disabled by default: when AUTOTIK_TS_ENABLED is not enabled, exec CMD directly
# with 0 extra RAM overhead and no change to existing production behavior.
set -eu

if [ "$#" -eq 0 ]; then
    set -- python main.py
fi

ts_enabled="$(printf '%s' "${AUTOTIK_TS_ENABLED:-}" | tr '[:upper:]' '[:lower:]')"
case "$ts_enabled" in
    1|true|yes|on) ;;
    *)
        exec "$@"
        ;;
esac

# Never allow offline test runs to touch Tailscale state or network.
for arg in "$@"; do
    if [ "$arg" = "--test" ]; then
        exec "$@"
    fi
done

if ! command -v tailscaled >/dev/null 2>&1 || ! command -v tailscale >/dev/null 2>&1; then
    echo "[Tailscale] Thiếu binary tailscale/tailscaled trong image" >&2
    exit 1
fi

exit_node="$(printf '%s' "${AUTOTIK_TS_EXIT_NODE:-}" | tr -d '\r\n ')"
if [ -z "$exit_node" ]; then
    echo "[Tailscale] Chưa đặt AUTOTIK_TS_EXIT_NODE" >&2
    exit 1
fi

http_port="${AUTOTIK_TS_HTTP_PORT:-1056}"
socks_port="${AUTOTIK_TS_SOCKS_PORT:-1055}"
for port in "$http_port" "$socks_port"; do
    case "$port" in
        ''|*[!0-9]*)
            echo "[Tailscale] Cổng loopback không hợp lệ" >&2
            exit 1
            ;;
    esac
    if [ "$port" -lt 1024 ] || [ "$port" -gt 65535 ]; then
        echo "[Tailscale] Cổng loopback phải trong khoảng 1024-65535" >&2
        exit 1
    fi
done
if [ "$http_port" = "$socks_port" ]; then
    echo "[Tailscale] AUTOTIK_TS_HTTP_PORT và AUTOTIK_TS_SOCKS_PORT phải khác nhau" >&2
    exit 1
fi

state_dir="/app/data/tailscale"
socket_path="/tmp/tailscaled.sock"
mkdir -p "$state_dir"
chmod 700 "$state_dir" 2>/dev/null || true

# Redirect daemon logs so Tailscale IPs, peer lists and LAN metadata never leak to stdout.
tailscaled \
    --tun=userspace-networking \
    --statedir="$state_dir" \
    --socket="$socket_path" \
    --outbound-http-proxy-listen="127.0.0.1:${http_port}" \
    --socks5-server="127.0.0.1:${socks_port}" \
    >/dev/null 2>&1 &
ts_pid=$!

waited=0
while [ ! -S "$socket_path" ] && [ "$waited" -lt 40 ]; do
    if ! kill -0 "$ts_pid" 2>/dev/null; then
        echo "[Tailscale] tailscaled dừng sớm khi khởi tạo" >&2
        break
    fi
    sleep 0.5
    waited=$((waited + 1))
done

host_raw="${AUTOTIK_TS_HOSTNAME:-${SERVICE_NAME:-autotik-lite}}"
ts_host="$(printf '%s' "$host_raw" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9-]/-/g; s/^-*//; s/-*$//' | cut -c1-48)"
if [ -z "$ts_host" ]; then
    ts_host="autotik-lite"
fi

ts_tags="$(printf '%s' "${AUTOTIK_TS_TAGS:-}" | tr -d '\r\n ')"
key_file=""
cleanup_key() {
    if [ -n "$key_file" ] && [ -f "$key_file" ]; then
        rm -f "$key_file"
    fi
}
trap cleanup_key EXIT INT TERM

stop_tailscaled() {
    if kill -0 "$ts_pid" 2>/dev/null; then
        kill "$ts_pid" 2>/dev/null || true
        wait "$ts_pid" 2>/dev/null || true
    fi
}

if [ -S "$socket_path" ]; then
    if [ -n "${AUTOTIK_TS_AUTHKEY:-}" ]; then
        # Pass auth key via 0600 temp file (stripping whitespace/newlines) so it never appears in cmdlines.
        key_file="$(mktemp /tmp/ts-key.XXXXXX)"
        chmod 600 "$key_file"
        printf '%s' "$AUTOTIK_TS_AUTHKEY" | tr -d '\r\n ' >"$key_file"
    fi

    # Never call `set --` here so the original CMD "$@" stays intact for exec.
    ts_ok=0
    if [ -n "$key_file" ] && [ -n "$ts_tags" ]; then
        tailscale --socket="$socket_path" up --hostname="$ts_host" --exit-node="$exit_node" \
            --exit-node-allow-lan-access=false --accept-routes=false --timeout=20s \
            --advertise-tags="$ts_tags" --auth-key="file:${key_file}" >/dev/null 2>&1 && ts_ok=1
    elif [ -n "$key_file" ]; then
        tailscale --socket="$socket_path" up --hostname="$ts_host" --exit-node="$exit_node" \
            --exit-node-allow-lan-access=false --accept-routes=false --timeout=20s \
            --auth-key="file:${key_file}" >/dev/null 2>&1 && ts_ok=1
    elif [ -n "$ts_tags" ]; then
        tailscale --socket="$socket_path" up --hostname="$ts_host" --exit-node="$exit_node" \
            --exit-node-allow-lan-access=false --accept-routes=false --timeout=20s \
            --advertise-tags="$ts_tags" >/dev/null 2>&1 && ts_ok=1
    else
        tailscale --socket="$socket_path" up --hostname="$ts_host" --exit-node="$exit_node" \
            --exit-node-allow-lan-access=false --accept-routes=false --timeout=20s \
            >/dev/null 2>&1 && ts_ok=1
    fi

    cleanup_key

    ts_state="fail"
    if [ "$ts_ok" -eq 1 ]; then
        # Verify node is actually logged in with an exit node bound; never allow Logged out direct egress.
        ts_state="$(tailscale --socket="$socket_path" status --json 2>/dev/null | python -c '
import json, sys
try:
    st = json.load(sys.stdin)
except Exception:
    print("fail")
    raise SystemExit(0)
if st.get("BackendState") != "Running" or not st.get("ExitNodeStatus"):
    print("fail")
elif st["ExitNodeStatus"].get("Online"):
    print("online")
else:
    print("offline")
' 2>/dev/null || echo "fail")"
    fi

    case "$ts_state" in
        online)
            echo "[Tailscale] Đã bật userspace exit node (ẩn địa chỉ · chặn LAN)"
            ;;
        offline)
            echo "[Tailscale] Đã đăng nhập và gắn exit node · Chờ PC trực tuyến (fail-closed)"
            ;;
        *)
            stop_tailscaled
            echo "[Tailscale] Chưa đăng nhập hoặc chưa gắn exit node · Đã tắt proxy nội bộ để fail-closed (không rò IP trực tiếp)"
            ;;
    esac
else
    stop_tailscaled
    echo "[Tailscale] Không tạo được socket điều khiển · Đã tắt proxy nội bộ để fail-closed"
fi

# Apply ONLY to Playwright Chromium via AUTOTIK_PROXY_URL. Do NOT set HTTP_PROXY/HTTPS_PROXY,
# so Redis, Discord, Telegram and Heartbeat remain direct on Northflank.
if [ -z "${AUTOTIK_PROXY_URL:-}" ]; then
    export AUTOTIK_PROXY_URL="http://127.0.0.1:${http_port}"
fi
export AUTOTIK_PROXY_BYPASS=""

# Reset trap before exec so python replaces PID 1 and handles SIGTERM itself.
trap - EXIT INT TERM
exec "$@"
