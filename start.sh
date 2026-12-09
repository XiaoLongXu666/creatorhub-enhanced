#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"

# Background launches may not inherit the user's existing desktop display.
# Only use this user's local X session after checking that it is accessible.
if [ -z "${DISPLAY:-}" ] && command -v loginctl >/dev/null 2>&1 \
    && command -v xdpyinfo >/dev/null 2>&1 \
    && command -v timeout >/dev/null 2>&1; then
    creatorhub_uid="$(id -u)"
    for creatorhub_session in $(loginctl list-sessions --no-legend --no-pager 2>/dev/null \
        | awk -v uid="$creatorhub_uid" '$2 == uid {print $1}'); do
        creatorhub_display="$(loginctl show-session "$creatorhub_session" \
            --property=Display --value 2>/dev/null)" || continue
        case "$creatorhub_display" in
            :[0-9]*) ;;
            *) continue ;;
        esac
        if DISPLAY="$creatorhub_display" timeout 3 xdpyinfo >/dev/null 2>&1; then
            export DISPLAY="$creatorhub_display"
            printf '[CreatorHub] 已连接图形桌面 %s，账号登录窗口将在此桌面打开。\n' "$DISPLAY"
            break
        fi
    done
fi

# Keep this checkout's browser and optional Node.js runtime isolated.
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$PWD/.venv/browsers}"
if [ -x ".venv/node/bin/node" ]; then
    export PATH="$PWD/.venv/node/bin:$PATH"
    export npm_config_cache="${npm_config_cache:-$PWD/.venv/cache/npm}"
fi

# Prefer the project environment even when an older Conda base is active.
if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python creatorhub.py "$@"
fi

if command -v python3 >/dev/null 2>&1; then
    exec python3 creatorhub.py "$@"
fi

if command -v python >/dev/null 2>&1; then
    exec python creatorhub.py "$@"
fi

echo "[CreatorHub] 需要先安装 Python 3.10+。" >&2
exit 1
