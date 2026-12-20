#!/system/bin/sh
GUARD_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "${GUARD_DIR}/lib/common.sh"

if [ -f "${GUARD_PID}" ]; then
  pid="$(cat "${GUARD_PID}" 2>/dev/null)"
  if [ -n "${pid}" ]; then
    kill "${pid}" 2>/dev/null
    sleep 1
    kill -9 "${pid}" 2>/dev/null
  fi
  rm -f "${GUARD_PID}" 2>/dev/null
fi

toybox pkill -f "${GUARD_LOOP}" 2>/dev/null
toybox pkill -f "aivs-backend-guard/guard-loop" 2>/dev/null
log_line "stop: guard-loop terminated"
exit 0