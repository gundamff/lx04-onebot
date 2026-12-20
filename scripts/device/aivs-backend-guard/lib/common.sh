#!/system/bin/sh
# Shared paths and helpers for LX04 aivs backend guard (root / adb shell).

GUARD_ROOT="/data/local/lx04-onebot/aivs-backend-guard"
GUARD_CONF="${GUARD_ROOT}/config.env"
GUARD_STATE="${GUARD_ROOT}/state.env"
GUARD_LOG="${GUARD_ROOT}/guard.log"
GUARD_PID="${GUARD_ROOT}/guard.pid"
GUARD_LOOP="${GUARD_ROOT}/guard-loop.sh"
GUARD_ENABLED_PROP="persist.lx04.onebot.aivs_guard.enabled"
AIVS_KEY="persist.mi.aivs.ip"
LOOPBACK="127.0.0.1"
MICO_PKG="com.xiaomi.micolauncher"
MICO_ACT="${MICO_PKG}/.Launcher"
APPOPS_GET_CMD="/system/bin/cmd appops get"
APPOPS_SET_CMD="/system/bin/cmd appops set"

log_line() {
  ts="$(date '+%Y-%m-%dT%H:%M:%S%z' 2>/dev/null || date)"
  echo "${ts} $*" >>"${GUARD_LOG}" 2>/dev/null
}

load_kv_file() {
  # shellcheck disable=SC2039
  file="$1"
  [ -f "${file}" ] || return 1
  while IFS= read -r line || [ -n "${line}" ]; do
    line="$(printf '%s' "${line}" | tr -d '\r')"
    case "${line}" in
      ''|'#'*) continue ;;
      *=*) export "${line}" ;;
    esac
  done <"${file}"
}

network_ready() {
  ip="$(getprop dhcp.wlan0.ipaddress 2>/dev/null | tr -d '\r')"
  [ -n "${ip}" ] && return 0
  ip -4 route show table main 2>/dev/null | grep -q 'default ' && return 0
  ip -4 route show table main 2>/dev/null | grep -q 'dev wlan0' && return 0
  ip -4 addr show wlan0 2>/dev/null | grep -q 'inet ' && return 0
  return 1
}

read_aivs_ip() {
  getprop "${AIVS_KEY}" 2>/dev/null | tr -d '\r'
}

set_aivs_ip() {
  val="$1"
  /system/bin/setprop "${AIVS_KEY}" "${val}"
}

restart_micolauncher() {
  sleep_sec="${MICO_RESTART_SLEEP_SEC:-2}"
  /system/bin/am force-stop "${MICO_PKG}" 2>/dev/null
  sleep "${sleep_sec}" 2>/dev/null || sleep 2
  /system/bin/am start -n "${MICO_ACT}" 2>/dev/null
}

http_body_from_response() {
  # LX04 has no awk binary; toybox sed strips headers through the first blank line.
  printf '%s' "$1" | sed 's/\r$//' | sed '1,/^$/d'
}

probe_host_orb() {
  origin="$1"
  connect_host="$2"
  host_hdr="$3"
  port="$4"
  timeout_s="${5:-5}"
  if [ -z "${origin}" ] || [ -z "${connect_host}" ] || [ -z "${host_hdr}" ] || [ -z "${port}" ]; then
    return 1
  fi
  if command -v wget >/dev/null 2>&1; then
    body="$(wget -q -T "${timeout_s}" -O - "${origin}/api/orb" 2>/dev/null | tr -d '\r')"
    echo "${body}" | grep -q '"orb_state"' && return 0
    return 1
  fi
  raw="$(printf 'GET /api/orb HTTP/1.1\r\nHost: %s\r\nConnection: close\r\nAccept: application/json\r\n\r\n' "${host_hdr}" \
    | /system/bin/timeout "${timeout_s}" toybox nc "${connect_host}" "${port}" 2>/dev/null)"
  body="$(http_body_from_response "${raw}")"
  if [ -z "${body}" ]; then
    body="${raw}"
  fi
  echo "${body}" | tr -d '\r' | grep -q '"orb_state"' && return 0
  return 1
}

guard_mode_from_aivs() {
  cur="$(printf '%s' "$1" | tr -d '\r')"
  if [ "${cur}" = "${LOOPBACK}" ]; then
    echo "suppressed"
  else
    echo "native_cloud"
  fi
}

normalize_appop_mode() {
  # LX04: unset appops often print "No operations."; strip noise for comparisons.
  raw="$(printf '%s' "$1" | tr -d '\r\n' | sed 's/[[:space:]]*$//')"
  case "${raw}" in
    ''|'No operations.'|'No operations') echo "default" ;;
    *) echo "${raw}" ;;
  esac
}

read_mico_appop() {
  op="$1"
  out="$(${APPOPS_GET_CMD} "${MICO_PKG}" "${op}" 2>/dev/null | tr -d '\r')"
  normalize_appop_mode "${out}"
}

set_mico_appop() {
  op="$1"
  mode="$2"
  if ${APPOPS_SET_CMD} "${MICO_PKG}" "${op}" "${mode}" 2>/dev/null; then
    return 0
  fi
  return 1
}

micolauncher_saw_ok_for_guard_mode() {
  guard_mode="$1"
  saw_mode="$(normalize_appop_mode "$2")"
  if [ "${guard_mode}" = "suppressed" ]; then
    [ "${saw_mode}" = "ignore" ]
    return $?
  fi
  [ "${saw_mode}" != "ignore" ]
}

micolauncher_play_ok_for_native_cloud() {
  play_mode="$(normalize_appop_mode "$1")"
  [ "${play_mode}" != "ignore" ]
}

target_aivs_for_guard_mode() {
  guard_mode="$1"
  if [ "${guard_mode}" = "suppressed" ]; then
    echo "${LOOPBACK}"
  else
    echo ""
  fi
}

reconcile_guard_targets() {
  # Apply persist.mi.aivs.ip + native wake UI ops for the current hysteresis mode.
  # PLAY_AUDIO is only touched in native_cloud (backend offline) so host wake_bridge
  # can dynamically ignore/allow micolauncher PLAY_AUDIO while backend is online.
  guard_mode="$1"
  target_aivs="$(target_aivs_for_guard_mode "${guard_mode}")"
  prev_aivs="$(read_aivs_ip)"

  if [ "${prev_aivs}" != "${target_aivs}" ]; then
    set_aivs_ip "${target_aivs}"
    after_aivs="$(read_aivs_ip)"
    if [ "${prev_aivs}" != "${after_aivs}" ]; then
      log_line "reconcile mode=${guard_mode} aivs ${prev_aivs:-<empty>} -> ${after_aivs:-<empty>}; restart MicoLauncher"
      restart_micolauncher
    elif [ "${target_aivs}" != "${after_aivs}" ]; then
      log_line "reconcile mode=${guard_mode} setprop verify mismatch want=[${target_aivs}] got=[${after_aivs}]"
    fi
  fi

  cur_saw="$(read_mico_appop SYSTEM_ALERT_WINDOW)"
  if ! micolauncher_saw_ok_for_guard_mode "${guard_mode}" "${cur_saw}"; then
    if [ "${guard_mode}" = "suppressed" ]; then
      target_saw="ignore"
    else
      target_saw="default"
    fi
    if set_mico_appop SYSTEM_ALERT_WINDOW "${target_saw}"; then
      log_line "reconcile mode=${guard_mode} micolauncher SYSTEM_ALERT_WINDOW ${cur_saw} -> ${target_saw}"
    else
      log_line "reconcile mode=${guard_mode} micolauncher SYSTEM_ALERT_WINDOW set ${target_saw} failed (was ${cur_saw})"
    fi
  fi

  if [ "${guard_mode}" = "native_cloud" ]; then
    cur_play="$(read_mico_appop PLAY_AUDIO)"
    if ! micolauncher_play_ok_for_native_cloud "${cur_play}"; then
      if set_mico_appop PLAY_AUDIO "default"; then
        log_line "reconcile mode=${guard_mode} micolauncher PLAY_AUDIO ${cur_play} -> default"
      else
        log_line "reconcile mode=${guard_mode} micolauncher PLAY_AUDIO set default failed (was ${cur_play})"
      fi
    fi
  fi
}

parse_host_origin() {
  # Sets HOST_ORIGIN, PROBE_HOST, PROBE_PORT from config.
  origin="$(echo "${HOST_ORIGIN}" | tr -d '\r')"
  origin="${origin%/}"
  case "${origin}" in
    http://*) scheme=http ;;
    https://*) scheme=https ;;
    *) PROBE_HOST=""; PROBE_PORT=""; return 1 ;;
  esac
  rest="${origin#*://}"
  hostport="${rest%%/*}"
  case "${hostport}" in
    *:*) PROBE_HOST="${hostport%%:*}"; PROBE_PORT="${hostport##*:}" ;;
    *)
      PROBE_HOST="${hostport}"
      if [ "${scheme}" = "https" ]; then PROBE_PORT=443; else PROBE_PORT=80; fi
      ;;
  esac
  HOST_ORIGIN="${scheme}://${hostport}"
  if [ "${PROBE_PORT}" = "443" ] || [ "${PROBE_PORT}" = "80" ]; then
    PROBE_HDR="${PROBE_HOST}"
  else
    PROBE_HDR="${PROBE_HOST}:${PROBE_PORT}"
  fi
}