#!/bin/sh
# Build app điện thoại HGVM (chạy trên Ubuntu host, cần Docker). Kết quả: ../data/tv-app/hgvm-phone.apk
# -> tải trong mạng nhà: http://192.168.88.243:8092/phone.apk
# Thư viện đường hầm: ../tunnel (gomobile bind) -> app/libs/hgvmtun.aar
set -e
cd "$(dirname "$0")"
cp ../tunnel/out/hgvmtun.aar app/libs/hgvmtun.aar
C="$HOME/.cache/hgvm-android"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/c/home -e GRADLE_USER_HOME=/c/gradle-home \
  -v "$C":/c -v "$PWD":/src -w /src eclipse-temurin:17-jdk-jammy sh -ec '
  echo "sdk.dir=/c/sdk" > local.properties
  /c/gradle-8.11.1/bin/gradle --no-daemon -q assembleRelease'
OUT=../data/tv-app; mkdir -p "$OUT"
cp app/build/outputs/apk/release/app-release.apk "$OUT/hgvm-phone.apk.tmp" && mv "$OUT/hgvm-phone.apk.tmp" "$OUT/hgvm-phone.apk"
VN=$(sed -n 's/.*versionName = "\(.*\)".*/\1/p' app/build.gradle.kts)
VC=$(sed -n 's/.*versionCode = \([0-9]*\).*/\1/p' app/build.gradle.kts)
# phone.json: app tự kiểm tra (/phone/app) để cập nhật; sha256 do máy chủ tự tính
python3 -c 'import json,sys; json.dump({"version_code": int(sys.argv[1]), "version_name": sys.argv[2], "notes": sys.argv[3]}, open(sys.argv[4], "w"), ensure_ascii=False)' \
  "$VC" "$VN" "${NOTES:-}" "$OUT/phone.json"
ls -la "$OUT/hgvm-phone.apk"; echo "Đã phát hành app điện thoại $VN ($VC) tại http://192.168.88.243:8092/phone.apk"
