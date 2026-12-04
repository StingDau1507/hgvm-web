#!/bin/sh
# Build APK app TV (bản release, ký bằng khoá riêng) trong container JDK – không cài gì lên máy host.
# SDK/Gradle/khoá ký ở ~/.cache/hgvm-android (giữ nguyên khoá để cài đè + tự cập nhật được).
# Kết quả: ../data/tv-app/hgvm-tv.apk + app.json -> dịch vụ TV phát bản mới cho các TV (/tv/app, /tv/apk).
#   ./build.sh            build + phát hành
#   NOTES="Sửa lỗi..." ./build.sh
set -e
cd "$(dirname "$0")"
C="$HOME/.cache/hgvm-android"; mkdir -p "$C"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/c/home -e GRADLE_USER_HOME=/c/gradle-home \
  -v "$C":/c -v "$PWD":/src -w /src eclipse-temurin:17-jdk-jammy sh -ec '
  SDK=/c/sdk; GV=8.11.1
  [ -d $SDK/platforms/android-35 ] || { echo "Chưa có SDK – chạy proto/tv-hls/build-apk.sh một lần trước"; exit 1; }
  if [ ! -f /c/hgvm-tv-release.jks ]; then
    PW=$(head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 24)
    keytool -genkeypair -keystore /c/hgvm-tv-release.jks -alias hgvm-tv -keyalg RSA -keysize 3072 -validity 18250 \
      -storepass "$PW" -keypass "$PW" -dname "CN=HGVM TV" >/dev/null 2>&1
    printf "storeFile=/c/hgvm-tv-release.jks\nstorePassword=%s\nkeyAlias=hgvm-tv\nkeyPassword=%s\n" "$PW" "$PW" > /c/hgvm-tv-keystore.properties
    chmod 600 /c/hgvm-tv-keystore.properties /c/hgvm-tv-release.jks
    echo "Đã tạo khoá ký mới ~/.cache/hgvm-android/hgvm-tv-release.jks (SAO LƯU file này)"
  fi
  echo "sdk.dir=$SDK" > local.properties
  /c/gradle-$GV/bin/gradle --no-daemon -q assembleRelease
'
APK=app/build/outputs/apk/release/app-release.apk
VC=$(sed -n 's/.*versionCode = \([0-9]*\).*/\1/p' app/build.gradle.kts)
VN=$(sed -n 's/.*versionName = "\(.*\)".*/\1/p' app/build.gradle.kts)
OUT=../data/tv-app; mkdir -p "$OUT"
cp "$APK" "$OUT/hgvm-tv.apk.tmp" && mv "$OUT/hgvm-tv.apk.tmp" "$OUT/hgvm-tv.apk"
python3 -c "import json,sys; json.dump({'version_code': int(sys.argv[1]), 'version_name': sys.argv[2], 'notes': sys.argv[3]}, open(sys.argv[4], 'w'), ensure_ascii=False)" \
  "$VC" "$VN" "${NOTES:-}" "$OUT/app.json"
ls -la "$OUT"
echo "Đã phát hành bản $VN ($VC)"
