#!/usr/bin/env bash
# One-command setup of Govorilka on an Oracle Cloud Always Free VM (Ubuntu).
# Run as root after cloning the repo:
#   sudo bash free-server/oracle-setup.sh
# It installs python3 deps, asks for the Cloudflare KV token (hidden input,
# stored only on this VM at /root/.cloudflared/api-token), registers the
# watchdog as a systemd service and starts it.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 curl openssh-client util-linux

install -d -m 700 /root/.cloudflared
if [ ! -s /root/.cloudflared/api-token ]; then
  echo "Вставь Cloudflare API token (Cloudflare: My Profile -> API Tokens,"
  echo "доступ Account -> Workers KV Storage -> Edit). Ввод скрытый:"
  read -rsp "CF token: " CF_TOKEN
  echo
  printf '%s' "$CF_TOKEN" > /root/.cloudflared/api-token
  chmod 600 /root/.cloudflared/api-token
  unset CF_TOKEN
fi

# The watchdog starts the messenger on 8779 (localhost) and tunnels it to
# the stable workers.dev link via Cloudflare KV. No inbound ports needed.
cat > /etc/systemd/system/govorilka-watchdog.service <<UNIT
[Unit]
Description=Govorilka watchdog (server + tunnels)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/bash $REPO_DIR/free-server/watchdog.sh
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now govorilka-watchdog
sleep 8
systemctl --no-pager --lines=15 status govorilka-watchdog || true
echo
echo "Готово. Проверка с любого устройства:"
echo "  https://boltalka-tunnel.kegor9440.workers.dev/__tunnel/ping"
echo "Журнал сторожа: tail -f /tmp/opencode/govorilka-watchdog.log"
