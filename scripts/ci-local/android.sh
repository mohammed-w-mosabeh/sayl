#!/usr/bin/env bash
# The Android jobs of ci.yml, run here: lint, unit tests, a debug APK, and the app's client
# against a real sayld. Needs JDK 17 and the Android SDK (ANDROID_HOME). The screen tests need an
# emulator with KVM and run only on GitHub. Log: build/ci-local/android.log
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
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
mkdir -p "$repo/build/ci-local"
exec > >(tee "$repo/build/ci-local/android.log") 2>&1

cd "$repo/android"
./gradlew --console=plain :app:lintDebug :app:testDebugUnitTest :app:assembleDebug :app:compileDebugAndroidTestKotlin
cd "$repo"
uv run python -m tests.android_interop
