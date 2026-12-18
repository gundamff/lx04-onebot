#!/usr/bin/env bash
# Example: call the standup reminder every 2 hours via cron.
# Install yourself (this file is NOT auto-installed):
#   crontab -e
#   0 */2 * * * /path/to/lx04-onebot/scripts/standup_reminder.example.sh
#
# Requires: host lx04-onebot running on :8875 and [proactive] speak_base_url_hint set.

set -euo pipefail
HOST="${LX04_HOST:-http://127.0.0.1:8875}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 "$ROOT/scripts/proactive_announce.py" reminder --host "$HOST"
