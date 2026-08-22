#!/usr/bin/env bash
# Build and sign tools/deviceid-reader.apk.
#
# The APK is committed prebuilt, so users never need the Android SDK. Rebuild
# only if the source changes -- and always with tools/sf2mod.keystore, because
# ANDROID_ID is derived from the signing certificate: a different key means a
# different device value.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}"

build_tools="$(ls -d "$sdk"/build-tools/* | sort -V | tail -1)"
android_jar="$(ls -d "$sdk"/platforms/android-*/android.jar | sort -V | tail -1)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

javac --release 11 -classpath "$android_jar" -d "$work/classes" \
  "$here/src/dev/sf2mod/deviceid/ReaderActivity.java"
"$build_tools/d8" --release --lib "$android_jar" --output "$work" \
  "$work/classes/dev/sf2mod/deviceid/"*.class
"$build_tools/aapt2" link -o "$work/unsigned.apk" -I "$android_jar" \
  --manifest "$here/AndroidManifest.xml" --min-sdk-version 21 --target-sdk-version 34
(cd "$work" && zip -q -u unsigned.apk classes.dex)
"$build_tools/zipalign" -f 4 "$work/unsigned.apk" "$work/aligned.apk"
"$build_tools/apksigner" sign \
  --ks "$repo/tools/sf2mod.keystore" --ks-pass pass:sf2mod --key-pass pass:sf2mod \
  --min-sdk-version 21 --v4-signing-enabled false --out "$repo/tools/deviceid-reader.apk" "$work/aligned.apk"
"$build_tools/apksigner" verify --print-certs "$repo/tools/deviceid-reader.apk"
echo "Wrote $repo/tools/deviceid-reader.apk"
