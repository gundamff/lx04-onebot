#!/bin/sh
# Exercise reconcile_guard_targets with mocked appops get/set (real LX04 line format).

set -eu

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MOCK_BASE="${ROOT}/.pytest-guard-mock"
mkdir -p "${MOCK_BASE}"
MOCK_DIR="${MOCK_BASE}/run$$"
mkdir -p "${MOCK_DIR}"
trap 'rm -rf "${MOCK_DIR}"' EXIT

AIVS_FILE="${MOCK_DIR}/aivs.txt"
SAW_FILE="${MOCK_DIR}/saw.txt"
PLAY_FILE="${MOCK_DIR}/play.txt"
RESTART_FILE="${MOCK_DIR}/restarts.txt"
LOG_FILE="${MOCK_DIR}/guard.log"
MOCK_GET="${MOCK_DIR}/mock_appops_get.sh"
MOCK_SET="${MOCK_DIR}/mock_appops_set.sh"

printf '' >"${AIVS_FILE}"
printf 'SYSTEM_ALERT_WINDOW: allow; time=+2m52s559ms ago; duration=+8s765ms\n' >"${SAW_FILE}"
printf 'No operations.\n' >"${PLAY_FILE}"
printf '' >"${RESTART_FILE}"
printf '' >"${LOG_FILE}"

cat >"${MOCK_GET}" <<'EOF'
#!/bin/sh
_op="$2"
case "${_op}" in
  SYSTEM_ALERT_WINDOW) tr -d '\r' <"$SAW_FILE" ;;
  PLAY_AUDIO) tr -d '\r' <"$PLAY_FILE" ;;
  *) echo "No operations." ;;
esac
EOF
chmod +x "${MOCK_GET}"

cat >"${MOCK_SET}" <<'EOF'
#!/bin/sh
_op="$2"
_mode="$3"
case "${_op}" in
  SYSTEM_ALERT_WINDOW) printf '%s: %s\n' "${_op}" "${_mode}" >"$SAW_FILE" ;;
  PLAY_AUDIO)
    if [ "${_mode}" = "default" ]; then
      printf 'No operations.\n' >"$PLAY_FILE"
    else
      printf '%s: %s\n' "${_op}" "${_mode}" >"$PLAY_FILE"
    fi
    ;;
  *) return 1 ;;
esac
EOF
chmod +x "${MOCK_SET}"

export SAW_FILE PLAY_FILE
# shellcheck source=/dev/null
. "${ROOT}/scripts/device/aivs-backend-guard/lib/common.sh"
GUARD_ROOT="${MOCK_DIR}"
GUARD_LOG="${LOG_FILE}"
APPOPS_GET_CMD="${MOCK_GET}"
APPOPS_SET_CMD="${MOCK_SET}"

read_aivs_ip() {
  tr -d '\r\n' <"${AIVS_FILE}"
}

set_aivs_ip() {
  printf '%s' "$1" >"${AIVS_FILE}"
}

restart_micolauncher() {
  echo 1 >>"${RESTART_FILE}"
}

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

assert_eq() {
  got="$1"
  want="$2"
  msg="$3"
  if [ "${got}" != "${want}" ]; then
    fail "${msg}: want [${want}] got [${got}]"
  fi
}

log_lines() {
  if [ -f "${LOG_FILE}" ]; then
    wc -l <"${LOG_FILE}" | tr -d ' \n'
  else
    printf '0'
  fi
}

restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "0" "initial restarts"

printf '127.0.0.1' >"${AIVS_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "ignore" "suppressed SAW from allow line"
logs_after="$(log_lines)"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "0" "suppressed SAW fix does not restart MicoLauncher"

reconcile_guard_targets suppressed
assert_eq "$(log_lines)" "${logs_after}" "suppressed already ignore: no extra log lines"
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "ignore" "suppressed SAW still ignore"

printf '' >"${AIVS_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_aivs_ip)" "127.0.0.1" "suppressed aivs"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "1" "aivs change restarts once"

printf 'SYSTEM_ALERT_WINDOW: allow; time=+1m ago\n' >"${SAW_FILE}"
logs_before="$(log_lines)"
reconcile_guard_targets suppressed
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "ignore" "re-converge SAW from full line"
logs_after="$(log_lines)"
if [ "${logs_after}" -le "${logs_before}" ]; then
  fail "re-converge SAW should log one set line"
fi
reconcile_guard_targets suppressed
assert_eq "$(log_lines)" "${logs_after}" "re-converge idempotent: no more log lines"

printf 'PLAY_AUDIO: ignore; time=+0s\n' >"${PLAY_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_mico_appop PLAY_AUDIO)" "ignore" "suppressed leaves PLAY_AUDIO to wake_bridge"

printf '127.0.0.1' >"${AIVS_FILE}"
printf 'SYSTEM_ALERT_WINDOW: ignore; time=+0s\n' >"${SAW_FILE}"
printf 'PLAY_AUDIO: ignore; time=+0s\n' >"${PLAY_FILE}"
reconcile_guard_targets native_cloud
assert_eq "$(read_aivs_ip)" "" "native aivs cleared"
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "default" "native SAW default"
assert_eq "$(read_mico_appop PLAY_AUDIO)" "default" "native PLAY default"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "2" "native aivs clear restarts"

logs_after="$(log_lines)"
reconcile_guard_targets native_cloud
assert_eq "$(log_lines)" "${logs_after}" "native at target: no extra reconcile logs"

echo "OK: guard_reconcile_mock_test"