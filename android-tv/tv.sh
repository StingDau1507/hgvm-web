#!/bin/sh
# adb tới TV (trong container, không cài adb lên Ubuntu). Khoá adb lưu ở ~/.cache/hgvm-android/home/.android.
#   TV_ADDR=192.168.40.80:5555 ./tv.sh install | start | shot <file.png> | key <KEYCODE...> | shell <lệnh...>
TV="${TV_ADDR:-192.168.40.80:5555}"
C="$HOME/.cache/hgvm-android"
cd "$(dirname "$0")"
cmd="$1"; shift
case "$cmd" in
  install) a="install -r /apk/hgvm-tv.apk" ;;
  start) a="shell am start -S -n vn.hgvm.tv/.MainActivity" ;;
  shot) a="exec-out screencap -p" ;;
  key) a="shell input keyevent $*" ;;
  text) a="shell input text '$*'" ;;
  shell) a="shell $*" ;;
  *) echo "dùng: $0 install|start|shot|key|text|shell"; exit 2 ;;
esac
exec docker run --rm -i --network host -u "$(id -u):$(id -g)" -e HOME=/c/home -v "$C":/c -v "$PWD/../data/tv-app":/apk:ro \
  eclipse-temurin:17-jdk-jammy sh -c "A=/c/sdk/platform-tools/adb; \$A connect $TV >/dev/null; \$A -s $TV wait-for-device; \$A -s $TV $a"
