#!/bin/bash
set -euo pipefail

SCREEN="${XVFB_SCREEN:-1280x900x24}"
PROFILE_DIR="${PROFILE_DIR:-/profile}"
CDP_PORT="${CDP_PORT:-9222}"
NOVNC_PORT="${NOVNC_PORT:-6080}"
VNC_PORT="${VNC_PORT:-5900}"

mkdir -p "$PROFILE_DIR"

# Hold an exclusive lock on the profile dir for our whole lifetime. flock is
# released by the kernel the instant the container dies, so anything left in
# the profile (Chromium SingletonLock) belongs to a dead process and can be
# safely removed without racing the previous container.
exec 9<"$PROFILE_DIR"
if ! flock -w 60 9; then
  echo "profile $PROFILE_DIR is locked by another running container" >&2
  exit 1
fi
rm -f "$PROFILE_DIR"/SingletonLock "$PROFILE_DIR"/SingletonCookie "$PROFILE_DIR"/SingletonSocket

# Xvfb picks a free display itself (-displayfd) and is the only X process in
# the container, so its lock files can't race. /tmp is wiped on every fresh
# container start but survives `docker compose restart`; clear leftovers so a
# killed Xvfb never blocks the next start. Xvfb runs as uid 1000, never root.
rm -rf /tmp/.X11-unix /tmp/.X*-lock
display_file=$(mktemp)
# -noreset: if Chromium dies, keep the X server (and VNC viewers) alive.
Xvfb -displayfd 1 -screen 0 "$SCREEN" -nolisten tcp -ac -noreset >"$display_file" &
XVFB_PID=$!
for _ in $(seq 50); do
  [[ -s "$display_file" ]] && break
  sleep 0.2
done
DISPLAY_NUM=$(head -1 "$display_file")
rm -f "$display_file"
export DISPLAY=":$DISPLAY_NUM"
echo "Xvfb ready on $DISPLAY (pid $XVFB_PID)"

# VNC auth: noVNC prompts for this password. VNC passwords are limited to 8 chars.
VNC_AUTH=(-nopw)
if [[ -n "${VNC_PASSWORD:-}" ]]; then
  mkdir -p "$HOME/.vnc"
  x11vnc -storepasswd "$VNC_PASSWORD" "$HOME/.vnc/passwd" >/dev/null 2>&1
  chmod 600 "$HOME/.vnc/passwd"
  VNC_AUTH=(-rfbauth "$HOME/.vnc/passwd")
fi

x11vnc -display "$DISPLAY" -forever -shared -rfbport "$VNC_PORT" \
  -noxdamage -nolookup "${VNC_AUTH[@]}" &
X11VNC_PID=$!

websockify --web=/usr/share/novnc "$NOVNC_PORT" "127.0.0.1:$VNC_PORT" &
WS_PID=$!

# Chromium 155 ignores --remote-debugging-address and always binds the
# DevTools socket to 127.0.0.1, so expose it on the container network via
# socat. Chrome derives webSocketDebuggerUrl from the Host header, so clients
# connecting to 172.30.0.10:9222 receive a ws://172.30.0.10:9222/... URL.
CHROME_CDP_PORT=$((CDP_PORT + 1))
socat TCP-LISTEN:"$CDP_PORT",fork,reuseaddr TCP:127.0.0.1:"$CHROME_CDP_PORT" &
SOCAT_PID=$!

# Fresh profile (no cookies yet): open Gemini so the user can sign in via noVNC.
START_URL=about:blank
[[ -e "$PROFILE_DIR/Default/Cookies" ]] || START_URL=https://gemini.google.com

# Chromium stays attached to the shared profile; Playwright attaches over CDP.
chromium \
  --user-data-dir="$PROFILE_DIR" \
  --remote-debugging-port="$CHROME_CDP_PORT" \
  --no-sandbox \
  --no-first-run \
  --no-default-browser-check \
  --password-store=basic \
  --disable-dev-shm-usage \
  --disable-gpu \
  --window-size=1280,900 \
  --start-maximized \
  "$START_URL" &
CHROME_PID=$!

cleanup() {
  kill "$CHROME_PID" "$SOCAT_PID" "$WS_PID" "$X11VNC_PID" "$XVFB_PID" 2>/dev/null || true
}
trap cleanup EXIT TERM INT

# If any component dies, restart the container (restart: unless-stopped);
# the profile lock is released when this shell exits.
if ! wait -n "$CHROME_PID" "$SOCAT_PID" "$WS_PID" "$X11VNC_PID" "$XVFB_PID"; then
  echo "browser component exited with error; restarting container" >&2
  exit 1
fi
