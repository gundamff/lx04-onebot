#!/system/bin/sh
GUARD_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "${GUARD_DIR}/lib/common.sh"

mkdir -p "${GUARD_ROOT}" 2>/dev/null

if [ -f "${GUARD_PID}" ]; then
  old="$(cat "${GUARD_PID}" 2>/dev/null)"
  if [ -n "${old}" ] && kill -0 "${old}" 2>/dev/null; then
    log_line "start: already running pid=${old}"
    exit 0
  fi
fi

if toybox pgrep -f "${GUARD_LOOP}" >/dev/null 2>&1; then
  log_line "start: guard-loop already running"
  exit 0
fi

chmod 0755 "${GUARD_LOOP}" "${GUARD_DIR}/lib/common.sh" 2>/dev/null

if command -v setsid >/dev/null 2>&1; then
  setsid "${GUARD_LOOP}" </dev/null >>"${GUARD_LOG}" 2>&1 &
else
  nohup "${GUARD_LOOP}" </dev/null >>"${GUARD_LOG}" 2>&1 &
fi
log_line "start: launched guard-loop"
exit 0