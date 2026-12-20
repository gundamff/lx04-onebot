#!/system/bin/sh
# Root daemon: probe lx04-onebot host /api/orb and reconcile aivs + native wake UI ops.

GUARD_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "${GUARD_DIR}/lib/common.sh"

umask 022
mkdir -p "${GUARD_ROOT}" 2>/dev/null

echo $$ >"${GUARD_PID}" 2>/dev/null
log_line "guard-loop started pid=$$"

MODE_SUPPRESSED="suppressed"
MODE_NATIVE="native_cloud"
CONSEC_FAIL=0
CONSEC_OK=0

persist_enabled="$(getprop "${GUARD_ENABLED_PROP}" 2>/dev/null | tr -d '\r')"
if [ "${persist_enabled}" != "1" ]; then
  log_line "guard disabled (prop ${GUARD_ENABLED_PROP}!=1); exiting"
  exit 0
fi

GUARD_MODE="${MODE_SUPPRESSED}"
if [ -f "${GUARD_STATE}" ]; then
  _gm="$(grep '^GUARD_MODE=' "${GUARD_STATE}" 2>/dev/null | head -n 1 | cut -d= -f2- | tr -d '\r')"
  _cf="$(grep '^CONSEC_FAIL=' "${GUARD_STATE}" 2>/dev/null | head -n 1 | cut -d= -f2- | tr -d '\r')"
  _co="$(grep '^CONSEC_OK=' "${GUARD_STATE}" 2>/dev/null | head -n 1 | cut -d= -f2- | tr -d '\r')"
  [ -n "${_gm}" ] && GUARD_MODE="${_gm}"
  [ -n "${_cf}" ] && CONSEC_FAIL="${_cf}"
  [ -n "${_co}" ] && CONSEC_OK="${_co}"
else
  GUARD_MODE="$(guard_mode_from_aivs "$(read_aivs_ip)")"
fi

log_line "boot mode=${GUARD_MODE} aivs=$(read_aivs_ip) CONSEC_FAIL=${CONSEC_FAIL} CONSEC_OK=${CONSEC_OK}"

while true; do
  load_kv_file "${GUARD_CONF}" || true
  PROBE_INTERVAL_SEC="${PROBE_INTERVAL_SEC:-12}"
  FAIL_THRESHOLD="${FAIL_THRESHOLD:-3}"
  OK_THRESHOLD="${OK_THRESHOLD:-2}"
  MICO_RESTART_SLEEP_SEC="${MICO_RESTART_SLEEP_SEC:-2}"

  parse_host_origin || {
    log_line "invalid HOST_ORIGIN in ${GUARD_CONF}; sleep ${PROBE_INTERVAL_SEC}"
    sleep "${PROBE_INTERVAL_SEC}" 2>/dev/null || sleep 12
    continue
  }

  if ! network_ready; then
    log_line "network not ready; hold counters"
    CONSEC_FAIL=0
    sleep "${PROBE_INTERVAL_SEC}" 2>/dev/null || sleep 12
    continue
  fi

  if probe_host_orb "${HOST_ORIGIN}" "${PROBE_HOST}" "${PROBE_HDR}" "${PROBE_PORT}" 5; then
    CONSEC_OK=$((CONSEC_OK + 1))
    CONSEC_FAIL=0
    probe_ok=1
  else
    CONSEC_FAIL=$((CONSEC_FAIL + 1))
    CONSEC_OK=0
    probe_ok=0
  fi

  mode_changed=0
  if [ "${probe_ok}" -eq 0 ] && [ "${CONSEC_FAIL}" -ge "${FAIL_THRESHOLD}" ] && [ "${GUARD_MODE}" = "${MODE_SUPPRESSED}" ]; then
    GUARD_MODE="${MODE_NATIVE}"
    mode_changed=1
    CONSEC_FAIL=0
    CONSEC_OK=0
    log_line "probe hysteresis -> mode=${GUARD_MODE} (host unreachable)"
  elif [ "${probe_ok}" -eq 1 ] && [ "${CONSEC_OK}" -ge "${OK_THRESHOLD}" ] && [ "${GUARD_MODE}" = "${MODE_NATIVE}" ]; then
    GUARD_MODE="${MODE_SUPPRESSED}"
    mode_changed=1
    CONSEC_FAIL=0
    CONSEC_OK=0
    log_line "probe hysteresis -> mode=${GUARD_MODE} (host reachable)"
  fi

  if [ "${mode_changed}" -eq 1 ]; then
    {
      echo "GUARD_MODE=${GUARD_MODE}"
      echo "CONSEC_FAIL=${CONSEC_FAIL}"
      echo "CONSEC_OK=${CONSEC_OK}"
      echo "LAST_CHANGE=$(date '+%s' 2>/dev/null || echo 0)"
    } >"${GUARD_STATE}" 2>/dev/null
  fi

  reconcile_guard_targets "${GUARD_MODE}"

  sleep "${PROBE_INTERVAL_SEC}" 2>/dev/null || sleep 12
done