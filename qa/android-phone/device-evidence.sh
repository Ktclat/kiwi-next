#!/usr/bin/env bash
# Source only from the disposable Kiwi emulator QA job.
set -euo pipefail
: "${ANDROID_HOME:?}" "${RUNNER_TEMP:?}" "${EVIDENCE_DIRECTORY:?}"
export ANDROID_AVD_HOME="$RUNNER_TEMP/kiwi-qa-avd"
export KIWI_QA_SERIAL=emulator-5554
export KIWI_PACKAGE=io.github.ktclat.kiwinext.dev
mkdir -p "$EVIDENCE_DIRECTORY/ui" "$ANDROID_AVD_HOME"
adb() { timeout 30 "$ANDROID_HOME/platform-tools/adb" -s "$KIWI_QA_SERIAL" "$@"; }
foreground() {
  adb shell dumpsys activity activities | tr -d '\r' |
    sed -nE 's/^.*(topResumedActivity|mResumedActivity)[^}]* u[0-9]+ ([A-Za-z0-9_.]+)\/[^ ]+.*$/\2/p' | sort -u
}
capture() {
  local name="$1" expected_pkg="${2:-}" active post
  [[ "$name" =~ ^[0-9a-z-]+$ ]]
  active="$(foreground)"
  printf '%s\n' "$active" > "$EVIDENCE_DIRECTORY/ui/$name.foreground.txt"
  adb exec-out screencap -p > "$EVIDENCE_DIRECTORY/ui/$name.png"
  adb shell uiautomator dump /sdcard/kiwi-qa-window.xml >/dev/null
  adb exec-out cat /sdcard/kiwi-qa-window.xml > "$EVIDENCE_DIRECTORY/ui/$name.xml"
  post="$(foreground)"
  if [[ -n "$expected_pkg" && ( "$active" != "$expected_pkg" || "$post" != "$expected_pkg" ) ]]; then
    printf 'Foreground mismatch for %s: expected %s, observed %s then %s\n' "$name" "$expected_pkg" "$active" "$post" >&2
    return 1
  fi
}
wait_for_boot() {
  local deadline=$((SECONDS + 300)) state
  while (( SECONDS < deadline )); do
    kill -0 "$emulator_pid"
    if state="$(adb shell getprop sys.boot_completed 2>/dev/null)" &&
       [[ "${state//$'\r'/}" == "1" ]] &&
       adb shell pm path android >/dev/null 2>&1; then
      return 0
    fi
    sleep 3
  done
  return 1
}
setup_device() {
  test -c /dev/kvm
  if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
    sudo -n setfacl -m "u:$(id -u):rw" /dev/kvm
  fi
  test -r /dev/kvm && test -w /dev/kvm
  local tools="$ANDROID_HOME/cmdline-tools/kiwi-16111833" archive="$RUNNER_TEMP/kiwi-android-cli.zip"
  curl --fail --location --retry 3 https://dl.google.com/android/repository/commandlinetools-linux-16111833_latest.zip -o "$archive"
  printf '%s  %s\n' 0877a1d048fe4a24efe2eff536ca4223f7adeb58648bb81909d33c446918cfa8 "$archive" | sha256sum -c -
  mkdir -p "$tools"
  unzip -q "$archive" -d "$RUNNER_TEMP/kiwi-cmdline-tools"
  cp -a "$RUNNER_TEMP/kiwi-cmdline-tools/cmdline-tools/." "$tools/"
  local image='system-images;android-35;default;x86_64'
  python3 - "$tools/bin/sdkmanager" "$ANDROID_HOME" "$image" <<'PY'
import subprocess
import sys
subprocess.run([sys.argv[1], f"--sdk_root={sys.argv[2]}", "platform-tools",
                "emulator", "build-tools;37.0.0", sys.argv[3]],
               input="y\n" * 30, text=True, check=True)
PY
  test -f "$ANDROID_HOME/system-images/android-35/default/x86_64/system.img"
  "$ANDROID_HOME/emulator/emulator" -accel-check | tee "$EVIDENCE_DIRECTORY/kvm.txt"
  printf 'no\n' | "$tools/bin/avdmanager" create avd --name kiwi_qa --package "$image" --device pixel_2
  timeout 30 "$ANDROID_HOME/platform-tools/adb" start-server
  "$ANDROID_HOME/emulator/emulator" -avd kiwi_qa -port 5554 -accel on -gpu swiftshader -no-window -no-snapshot \
    -no-audio -no-boot-anim -no-metrics -camera-back none -camera-front none > "$EVIDENCE_DIRECTORY/emulator.txt" 2>&1 &
  emulator_pid=$!
  wait_for_boot
  adb shell wm size 720x1280
  adb shell wm density 320
  adb shell settings put system font_scale 1.0
  adb shell input keyevent 82
  {
    adb shell wm size
    adb shell wm density
    for prop in ro.build.version.release ro.build.version.sdk ro.build.fingerprint ro.product.cpu.abi; do
      printf '%s: ' "$prop"
      adb shell getprop "$prop"
    done
  } > "$EVIDENCE_DIRECTORY/device.txt"
}
collect_and_stop() {
  local status=$?
  trap - EXIT
  set +e
  if [[ -n "${emulator_pid:-}" ]] && kill -0 "$emulator_pid"; then
    adb logcat -b crash -d > "$EVIDENCE_DIRECTORY/crash.txt" 2>&1
    adb exec-out screencap -p > "$EVIDENCE_DIRECTORY/ui/final.png"
    adb reverse --remove tcp:8000
    adb emu kill || kill "$emulator_pid"
  fi
  if [[ -n "${server_pid:-}" ]]; then kill "$server_pid"; fi
  printf 'Test step exit: %s\n' "$status" > "$EVIDENCE_DIRECTORY/test-exit.txt"
  return "$status"
}
