#!/usr/bin/env bash
# Build the signed Sayl Helper APK for a release.
#
#   scripts/build-apk.sh <version> <output folder>
#
# Reads SAYL_KEYSTORE (a file) and SAYL_KEYSTORE_PASSWORD. Without them it uses
# sayl-helper.jks and the text in the file `password`, both in ~/.config/sayl-release.
set -euo pipefail

version=$1
mkdir -p "$2"
out=$(cd "$2" && pwd)
repo=$(cd "$(dirname "$0")/.." && pwd)
home="${XDG_CONFIG_HOME:-$HOME/.config}/sayl-release"
export ANDROID_HOME=${ANDROID_HOME:-$HOME/Android/Sdk}
# Many desktops have only the Java runtime. Gradle may have fetched a whole JDK 17 before.
if ! command -v javac >/dev/null && [[ -z ${JAVA_HOME:-} ]]; then
  compiler=$(find "$HOME/.gradle/jdks" -path '*17*/bin/javac' -type f 2>/dev/null | head -1)
  if [[ -z $compiler ]]; then
    echo "JDK 17 is needed: install openjdk-17-jdk or set JAVA_HOME" >&2
    exit 1
  fi
  export JAVA_HOME=${compiler%/bin/javac}
fi
export SAYL_KEYSTORE=${SAYL_KEYSTORE:-$home/sayl-helper.jks}
if [[ -z ${SAYL_KEYSTORE_PASSWORD:-} ]]; then
  SAYL_KEYSTORE_PASSWORD=$(<"$home/password")
fi
export SAYL_KEYSTORE_PASSWORD SAYL_VERSION_NAME=$version

# 1.2.3 becomes 10203: Android only installs an update with a higher number.
IFS=. read -r major minor patch <<<"${version%%-*}"
export SAYL_VERSION_CODE=$((major * 10000 + minor * 100 + patch))

cd "$repo/android"
# No configuration cache: it would write the password to disk.
./gradlew --console=plain --no-configuration-cache :app:assembleRelease
apk="$out/Sayl-Helper_$version.apk"
cp app/build/outputs/apk/release/app-release.apk "$apk"
signer=$(find "$ANDROID_HOME/build-tools" -name apksigner -type f | sort -V | tail -1)
"$signer" verify --print-certs "$apk" | grep 'SHA-256'
