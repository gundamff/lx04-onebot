#!/usr/bin/env sh
# ==============================================================================
# lx04-onebot / flash/check-lx04-adb.sh
# POSIX shell safety check companion for Linux/macOS users.
#
# STATUS: NOT VERIFIED ON REAL HARDWARE (LX04 arrives 2026-12-04).
# - Step 1 MUST verify the physical bottom label reads "LX04".
# - Explicitly REFUSES Xiaomi X08E and any non-LX04 device (exits non-zero).
# - Does NOT bundle firmware images. Reference: https://xiaoai.qgmzmy.me/lx04/rom
# ==============================================================================

set -eu

DRY_RUN=0
SERIAL=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --serial) shift; SERIAL="${1:-}" ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

echo "=================================================================="
echo "  lx04-onebot / flash/check-lx04-adb.sh"
echo "=================================================================="
echo "[警告] 尚未实机验证，机器 2026-12-04 才到手！"
echo "[红线] 仅适用于小米小爱触屏音箱 LX04；严禁用于 X08E 或其他型号！"
echo "[声明] 本仓库不内置任何固件镜像，仅引用 https://xiaoai.qgmzmy.me/lx04/rom"
echo ""

if [ "$DRY_RUN" -eq 1 ]; then
  echo "[DryRun] 演练模式：将依次核对底标 LX04 -> 检查唯一 ADB 设备 -> 校验 getprop 命中 LX04 且拒绝 X08E。"
  exit 0
fi

printf "【第 1 步】请确认机身底标严格写明为 LX04，输入精确字符 LX04 继续："
read -r CONFIRM
case "$CONFIRM" in
  *[Xx]08*)
    echo "[安全中止] 检测到 X08/X08E，绝对禁止继续！" >&2
    exit 10
    ;;
  LX04)
    echo "[通过] 已人工确认底标为 LX04。"
    ;;
  *)
    echo "[安全中止] 未输入精确 LX04，已退出。" >&2
    exit 11
    ;;
esac

if ! command -v adb >/dev/null 2>&1; then
  echo "[环境缺失] 未找到 adb，请安装 Android Platform-Tools。" >&2
  exit 20
fi

ADB_ARGS=""
if [ -n "$SERIAL" ]; then
  ADB_ARGS="-s $SERIAL"
else
  COUNT=$(adb devices | awk 'NR>1 && $2=="device" {c++} END {print c+0}')
  if [ "$COUNT" -eq 0 ]; then
    echo "[未检测到设备] 未发现已授权的 ADB 设备。" >&2
    exit 22
  fi
  if [ "$COUNT" -gt 1 ]; then
    echo "[安全中止] 检测到多台 ADB 设备，请拔除无关设备或使用 --serial 指定 LX04。" >&2
    exit 23
  fi
fi

# shellcheck disable=SC2086
PROPS="$(
  for k in ro.product.model ro.product.device ro.product.name ro.build.product ro.build.fingerprint ro.mi.model; do
    v=$(adb $ADB_ARGS shell getprop "$k" 2>/dev/null | tr -d '\r')
    printf '%s=%s\n' "$k" "$v"
  done
)"

echo "$PROPS"

if printf '%s\n' "$PROPS" | grep -iEq '(x08e|x08a|x08c|x08|x10a|l09|l05|s12|oh2)'; then
  echo "[安全中止] 检测到非 LX04 设备（疑似 X08E 或其他型号），绝对禁止继续！" >&2
  exit 30
fi

if ! printf '%s\n' "$PROPS" | grep -iq 'lx04'; then
  echo "[安全中止] ADB 属性中未识别到 LX04 型号标识，拒绝继续！（SP5.5 实机字段待 2026-12-04 核对）" >&2
  exit 31
fi

echo "[通过] ADB 设备型号校验通过（LX04）。请继续按顺序完成备份后再参考 03-flash-sp55-guide.md。"
