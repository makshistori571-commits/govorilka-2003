#!/usr/bin/env bash
# Govorilka watchdog v2: keeps the server AND two tunnels alive, so the
# public link survives single failures without human help.
#
#   https://boltalka-tunnel.kegor9440.workers.dev   (never changes)
#
# How: every 10 s it checks the messenger locally, both tunnel processes,
# and whether the primary tunnel origin really answers. Dead things are
# restarted; fresh tunnel hostnames are published to KV keys
# "boltalka-origin" (Pinggy, primary) and "boltalka-origin2" (localhost.run,
# backup). The Worker falls through to the backup when the primary dies,
# so one dead tunnel no longer takes the site down.
#
# Run:    setsid -f bash cloudflare/govorilka_watchdog.sh
# Stop:   pkill -f '[g]ovorilka_watchdog.sh'
# Env:    GOVORILKA_PORT=8770   (internal messenger port, default 8779 —
#         8770 turned out to be occupied in this Android environment)
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${GOVORILKA_PORT:-8779}"
LOCAL="http://127.0.0.1:$PORT/"
ACCOUNT="82f771210867163f026b83dfc14e07c6"
KV_NS="59f41eb151cc4006a9863a55cb009bd0"
TOKEN_FILE="${CF_TOKEN_FILE:-/root/.cloudflared/api-token}"
STATE="/tmp/opencode"
LOG="$STATE/govorilka-watchdog.log"
SSH_LOG="$STATE/govorilka-watchdog-ssh.log"
SSH2_LOG="$STATE/govorilka-watchdog-ssh2.log"
LOCK="$STATE/govorilka-watchdog.lock"

mkdir -p "$STATE"
exec 9>"$LOCK"
if command -v flock >/dev/null 2>&1; then
  flock -n 9 || exit 0
fi

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"; }
alive() { curl -fsS -o /dev/null --max-time 6 "$LOCAL" 2>/dev/null; }
ssh_alive() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }

start_server() {
  # Drop any stale messenger first so the port is free (our own cmdline
  # does not match this pattern).
  pkill -f 'messenger_server\.py' 2>/dev/null || true
  sleep 1
  (cd "$ROOT/messenger" && setsid -f env MESSENGER_PORT="$PORT" \
    python3 -u messenger_server.py >>"$STATE/messenger.log" 2>&1)
  for _ in $(seq 1 15); do
    alive && return 0
    sleep 1
  done
  return 1
}

publish() { # publish <url> <kv-key>
  local token code
  token="$(cat "$TOKEN_FILE" 2>/dev/null)" || return 1
  [ -n "$token" ] || return 1
  code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 -X PUT \
    "https://api.cloudflare.com/client/v4/accounts/$ACCOUNT/storage/kv/namespaces/$KV_NS/values/$2" \
    -H "Authorization: Bearer $token" --data-binary "$1" 2>/dev/null)"
  [ "$code" = "200" ]
}

clean_log() { sed 's/\x1b\[[0-9;]*m//g' "$1" 2>/dev/null; }
tunnel_url() {
  clean_log "$SSH_LOG" \
    | grep -aoE 'https://[a-z0-9.-]+\.(free\.pinggy\.net|run\.pinggy-free\.link)' \
    | tail -1
}
tunnel2_url() {
  clean_log "$SSH2_LOG" \
    | grep -aoE 'https://[a-z0-9-]+\.app\.lhr\.life' \
    | tail -1
}

start_tunnel() { # primary: Pinggy on port 443
  : >"$SSH_LOG"
  ssh -T -p 443 \
    -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null \
    -o ServerAliveInterval=20 \
    -o ServerAliveCountMax=3 \
    -o TCPKeepAlive=yes \
    -o ConnectTimeout=20 \
    -o ExitOnForwardFailure=yes \
    -R 0:"127.0.0.1:$PORT" \
    a.pinggy.io >>"$SSH_LOG" 2>&1 &
  SSH_PID=$!
  URL=""
  for _ in $(seq 1 40); do
    URL="$(tunnel_url)"
    [ -n "$URL" ] && break
    ssh_alive "$SSH_PID" || break
    sleep 1
  done
  if [ -n "$URL" ] && publish "$URL" boltalka-origin; then
    log "primary tunnel up: $URL"
    return 0
  fi
  log "primary tunnel failed to start"
  return 1
}

start_tunnel2() { # backup: localhost.run
  : >"$SSH2_LOG"
  ssh -T \
    -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null \
    -o ServerAliveInterval=20 \
    -o ServerAliveCountMax=3 \
    -o TCPKeepAlive=yes \
    -o ConnectTimeout=20 \
    -o ExitOnForwardFailure=yes \
    -R 80:"127.0.0.1:$PORT" \
    nokey@localhost.run >>"$SSH2_LOG" 2>&1 &
  SSH2_PID=$!
  URL2=""
  for _ in $(seq 1 40); do
    URL2="$(tunnel2_url)"
    [ -n "$URL2" ] && break
    ssh_alive "$SSH2_PID" || break
    sleep 1
  done
  if [ -n "$URL2" ] && publish "$URL2" boltalka-origin2; then
    log "backup tunnel up: $URL2"
    return 0
  fi
  log "backup tunnel failed to start"
  return 1
}

# Republish if the provider rotated the hostname under a live SSH session.
republish_if_rotated() {
  local fresh
  fresh="$(tunnel_url)"
  if [ -n "$fresh" ] && [ "$fresh" != "$URL" ]; then
    URL="$fresh"
    if publish "$URL" boltalka-origin; then log "primary hostname rotated, republished: $URL"; fi
  fi
  fresh="$(tunnel2_url)"
  if [ -n "$fresh" ] && [ "$fresh" != "$URL2" ]; then
    URL2="$fresh"
    if publish "$URL2" boltalka-origin2; then log "backup hostname rotated, republished: $URL2"; fi
  fi
}

log "watchdog v2 started (messenger port $PORT)"
SSH_PID=""
SSH2_PID=""
URL=""
URL2=""
fails=0
trap '
  [ -n "$SSH_PID" ] && kill "$SSH_PID" 2>/dev/null
  [ -n "$SSH2_PID" ] && kill "$SSH2_PID" 2>/dev/null
  log "watchdog stopped"; exit 0' INT TERM

while true; do
  if ! alive; then
    log "server is down — restarting it"
    if start_server; then log "server is up again"; else log "server still down"; fi
  fi

  if ! ssh_alive "$SSH_PID"; then
    log "primary tunnel is down — restarting it"
    start_tunnel || true
    fails=0
  else
    republish_if_rotated
    body_file="$(mktemp)"
    code="$(curl -sS -o "$body_file" -w '%{http_code}' --max-time 12 "$URL/" 2>/dev/null || true)"
    code="${code:0:3}"
    [ -n "$code" ] || code="000"
    if [ "$code" = "200" ]; then
      fails=0
    elif grep -q 'No tunnel here' "$body_file" 2>/dev/null; then
      log "primary tunnel hostname is dead — restarting it now"
      kill "$SSH_PID" 2>/dev/null; wait "$SSH_PID" 2>/dev/null; SSH_PID=""
      start_tunnel || true
      fails=0
    else
      fails=$((fails + 1))
      log "primary origin check failed ($fails/2, http $code)"
      if [ "$fails" -ge 2 ]; then
        log "primary tunnel answers dead — restarting it"
        kill "$SSH_PID" 2>/dev/null; wait "$SSH_PID" 2>/dev/null; SSH_PID=""
        start_tunnel || true
        fails=0
      fi
    fi
    rm -f "$body_file"
  fi

  if ! ssh_alive "$SSH2_PID"; then
    log "backup tunnel is down — restarting it"
    start_tunnel2 || true
  fi

  sleep 10
done
