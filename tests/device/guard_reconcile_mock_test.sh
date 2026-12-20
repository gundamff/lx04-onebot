#!/bin/sh
# Exercise reconcile_guard_targets with mocked setprop/appops (no device).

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

printf '' >"${AIVS_FILE}"
printf 'allow\n' >"${SAW_FILE}"
printf 'default\n' >"${PLAY_FILE}"
printf '' >"${RESTART_FILE}"
printf '' >"${LOG_FILE}"

# shellcheck source=/dev/null
. "${ROOT}/scripts/device/aivs-backend-guard/lib/common.sh"
GUARD_ROOT="${MOCK_DIR}"
GUARD_LOG="${LOG_FILE}"

read_aivs_ip() {
  tr -d '\r\n' <"${AIVS_FILE}"
}

set_aivs_ip() {
  printf '%s' "$1" >"${AIVS_FILE}"
}

restart_micolauncher() {
  echo 1 >>"${RESTART_FILE}"
}

read_mico_appop() {
  op="$1"
  case "${op}" in
    SYSTEM_ALERT_WINDOW) tr -d '\r\n' <"${SAW_FILE}" ;;
    PLAY_AUDIO) tr -d '\r\n' <"${PLAY_FILE}" ;;
    *) echo "default" ;;
  esac
}

set_mico_appop() {
  op="$1"
  mode="$2"
  case "${op}" in
    SYSTEM_ALERT_WINDOW) printf '%s\n' "${mode}" >"${SAW_FILE}" ;;
    PLAY_AUDIO) printf '%s\n' "${mode}" >"${PLAY_FILE}" ;;
    *) return 1 ;;
  esac
  return 0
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

restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "0" "initial restarts"

printf '127.0.0.1' >"${AIVS_FILE}"
printf 'allow\n' >"${SAW_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "ignore" "suppressed SAW"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "0" "suppressed SAW fix does not restart MicoLauncher"

printf '' >"${AIVS_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_aivs_ip)" "127.0.0.1" "suppressed aivs"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "1" "aivs change restarts once"

printf 'allow\n' >"${SAW_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "ignore" "re-converge SAW"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "1" "SAW re-converge still no extra restart"

printf 'ignore\n' >"${PLAY_FILE}"
reconcile_guard_targets suppressed
assert_eq "$(read_mico_appop PLAY_AUDIO)" "ignore" "suppressed leaves PLAY_AUDIO to wake_bridge"

printf '127.0.0.1' >"${AIVS_FILE}"
printf 'ignore\n' >"${SAW_FILE}"
printf 'ignore\n' >"${PLAY_FILE}"
reconcile_guard_targets native_cloud
assert_eq "$(read_aivs_ip)" "" "native aivs cleared"
assert_eq "$(read_mico_appop SYSTEM_ALERT_WINDOW)" "default" "native SAW default"
assert_eq "$(read_mico_appop PLAY_AUDIO)" "default" "native PLAY default"
restarts="$(wc -l <"${RESTART_FILE}" | tr -d ' ')"
assert_eq "${restarts}" "2" "native aivs clear restarts"

echo "OK: guard_reconcile_mock_test"