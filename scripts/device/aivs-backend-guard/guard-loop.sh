#!/system/bin/sh
# Root daemon: probe lx04-onebot host /api/orb and toggle persist.mi.aivs.ip.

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
GUARD_MODE="${MODE_SUPPRESSED}"

persist_enabled="$(getprop "${GUARD_ENABLED_PROP}" 2>/dev/null | tr -d '\r')"
if [ "${persist_enabled}" != "1" ]; then
  log_line "guard disabled (prop ${GUARD_ENABLED_PROP}!=1); exiting"
  exit 0
fi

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

  current_aivs="$(read_aivs_ip)"
  mode_changed=0
  target_aivs=""

  if [ "${probe_ok}" -eq 0 ] && [ "${CONSEC_FAIL}" -ge "${FAIL_THRESHOLD}" ] && [ "${GUARD_MODE}" = "${MODE_SUPPRESSED}" ]; then
    GUARD_MODE="${MODE_NATIVE}"
    target_aivs=""
    mode_changed=1
    CONSEC_FAIL=0
    CONSEC_OK=0
  elif [ "${probe_ok}" -eq 1 ] && [ "${CONSEC_OK}" -ge "${OK_THRESHOLD}" ] && [ "${GUARD_MODE}" = "${MODE_NATIVE}" ]; then
    GUARD_MODE="${MODE_SUPPRESSED}"
    target_aivs="${LOOPBACK}"
    mode_changed=1
    CONSEC_FAIL=0
    CONSEC_OK=0
  fi

  if [ "${mode_changed}" -eq 1 ]; then
    prev="${current_aivs}"
    set_aivs_ip "${target_aivs}"
    after="$(read_aivs_ip)"
    if [ "${target_aivs}" != "${after}" ]; then
      log_line "setprop verify mismatch want=[${target_aivs}] got=[${after}]"
    elif [ "${prev}" != "${after}" ]; then
      log_line "mode=${GUARD_MODE} aivs ${prev:-<empty>} -> ${after:-<empty>}; restart MicoLauncher"
      restart_micolauncher
    else
      log_line "mode=${GUARD_MODE} aivs unchanged; skip MicoLauncher restart"
    fi
    {
      echo "GUARD_MODE=${GUARD_MODE}"
      echo "CONSEC_FAIL=${CONSEC_FAIL}"
      echo "CONSEC_OK=${CONSEC_OK}"
      echo "LAST_CHANGE=$(date '+%s' 2>/dev/null || echo 0)"
    } >"${GUARD_STATE}" 2>/dev/null
  fi

  sleep "${PROBE_INTERVAL_SEC}" 2>/dev/null || sleep 12
done