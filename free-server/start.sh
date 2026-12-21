#!/usr/bin/env bash
# Run Govorilka on any cheap/free VPS with only Python 3.10+ (no dependencies).
#   bash free-server/start.sh
# Optional: MESSENGER_PORT=9000 bash free-server/start.sh
set -euo pipefail
cd "$(dirname "$0")/../messenger"
exec python3 -u messenger_server.py
