#!/bin/sh
# Build APK thử nghiệm trong container JDK (không cài gì lên máy host).
# SDK Android + Gradle tải về ~/.cache/hgvm-android (dùng lại cho lần sau). APK chép vào .cache/hgvm-tvproto.apk
set -e
cd "$(dirname "$0")"
. ./.env.proto
C="$HOME/.cache/hgvm-android"; mkdir -p "$C"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/c/home -e GRADLE_USER_HOME=/c/gradle-home \
  -v "$C":/c -v "$PWD/android":/src -w /src eclipse-temurin:17-jdk-jammy sh -ec '
  mkdir -p /c/home
  SDK=/c/sdk; GV=8.11.1
  if [ ! -x $SDK/cmdline-tools/latest/bin/sdkmanager ]; then
    mkdir -p $SDK/cmdline-tools && cd /c
    curl -fsSL -o clt.zip https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip
    python3 -c "import zipfile;zipfile.ZipFile(\"clt.zip\").extractall(\"clt\")" 2>/dev/null || (cd /c && jar xf clt.zip && mv cmdline-tools clt)
    [ -d clt/cmdline-tools ] && mv clt/cmdline-tools $SDK/cmdline-tools/latest || mv clt $SDK/cmdline-tools/latest
    chmod +x $SDK/cmdline-tools/latest/bin/*; rm -f clt.zip
  fi
  yes | $SDK/cmdline-tools/latest/bin/sdkmanager --sdk_root=$SDK --licenses >/dev/null
  $SDK/cmdline-tools/latest/bin/sdkmanager --sdk_root=$SDK "platforms;android-35" "build-tools;35.0.0" "platform-tools" >/dev/null
  if [ ! -x /c/gradle-$GV/bin/gradle ]; then
    cd /c && curl -fsSL -o g.zip https://services.gradle.org/distributions/gradle-$GV-bin.zip && jar xf g.zip && rm g.zip && chmod +x gradle-$GV/bin/gradle
  fi
  cd /src && echo "sdk.dir=$SDK" > local.properties
  /c/gradle-$GV/bin/gradle --no-daemon -q assembleDebug -PprotoToken='"$PROTO_TOKEN"' -PprotoUrl=http://192.168.88.243:8091
'
cp android/app/build/outputs/apk/debug/app-debug.apk .cache/hgvm-tvproto.apk
ls -la .cache/hgvm-tvproto.apk
