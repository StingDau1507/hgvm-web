#!/bin/sh
# adb tới TV thử nghiệm, chạy trong container (không cài adb lên Ubuntu). Khoá adb lưu ở ~/.cache/hgvm-android/home/.android.
#   ./tv.sh install                 cài .cache/hgvm-tvproto.apk
#   ./tv.sh auto robocop [mode]     mở Tự kiểm tra cho 1 phim
#   ./tv.sh shell <lệnh...>         lệnh adb shell bất kỳ (vd. logcat -d -s ExoPlayerImpl)
TV="${TV_ADDR:-192.168.88.80:5555}"
C="$HOME/.cache/hgvm-android"
cd "$(dirname "$0")"
cmd="$1"; shift
case "$cmd" in
  install) a="install -r /apk/hgvm-tvproto.apk" ;;
  auto) a="shell am start -S -n vn.hgvm.tvproto/.MainActivity --es sample $1 --es mode ${2:-auto} --ez auto true" ;;
  shell) a="shell $*" ;;
  *) echo "dùng: $0 install|auto <sample> [mode]|shell ..."; exit 2 ;;
esac
exec docker run --rm --network host -u "$(id -u):$(id -g)" -e HOME=/c/home -v "$C":/c -v "$PWD/.cache":/apk:ro \
  eclipse-temurin:17-jdk-jammy sh -c "A=/c/sdk/platform-tools/adb; \$A connect $TV >/dev/null; \$A -s $TV wait-for-device; \$A -s $TV $a"
