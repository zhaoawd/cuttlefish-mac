#!/bin/bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
mkdir -m 700 "$1"
cd "$1"
sdk=${ANDROID_HOME:-"$HOME/Library/Android/sdk"}
tools="$sdk/build-tools/${CF_BUILD_TOOLS:-36.1.0}"
android="$sdk/platforms/${CF_PLATFORM:-android-36.1}/android.jar"
export JAVA_HOME=${JAVA_HOME:-"/Applications/Android Studio.app/Contents/jbr/Contents/Home"}
export PATH="$JAVA_HOME/bin:$PATH"
mkdir -p res/raw classes dex
ffmpeg -v error -f lavfi -i testsrc2=size=720x480:rate=30 -t 5 -an -c:v libx264 -pix_fmt yuv420p res/raw/pattern.mp4
"$tools/aapt2" compile --dir res -o resources.zip
"$tools/aapt2" link --manifest "$src/AndroidManifest.xml" -I "$android" -0 mp4 -o unsigned.apk resources.zip
javac --release 8 -cp "$android" -d classes "$src/Player.java"
"$tools/d8" --min-api 28 --lib "$android" --output dex classes/dev/cuttlefish/benchmark/*.class
(cd dex && zip -q ../unsigned.apk classes.dex)
"$tools/zipalign" -f 4 unsigned.apk aligned.apk
keytool -genkeypair -alias test -keystore key.p12 -storepass testonly -keypass testonly -keyalg RSA -dname CN=PerformanceTest -validity 10 >/dev/null
"$tools/apksigner" sign --ks key.p12 --ks-pass pass:testonly --out workload.apk aligned.apk
