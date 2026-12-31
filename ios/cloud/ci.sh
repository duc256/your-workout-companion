#!/usr/bin/env bash
# macOS only. Unsigned device compile and package, simulator tests against a local mock backend, screenshots.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$PWD/out"
mkdir -p "$OUT"
PROJECT=ios/WorkoutCompanion/WorkoutCompanion.xcodeproj
xcodebuild -version

echo "== unsigned device compile"
xcodebuild -project "$PROJECT" -scheme WorkoutCompanion -configuration Release -sdk iphoneos \
  -destination 'generic/platform=iOS' -derivedDataPath "$OUT/dd-device" \
  CURRENT_PROJECT_VERSION="${GITHUB_RUN_NUMBER:-0}" \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" build > "$OUT/device.log" 2>&1 \
  || { grep -E "error:" "$OUT/device.log" | head -40; exit 1; }

echo "== unsigned package from that compile"
bash scripts/package.sh "$OUT/dd-device/Build/Products/Release-iphoneos/WorkoutCompanion.app" "$OUT/ipa"

echo "== backend with the mock voice"
python3 -m venv "$OUT/venv"
"$OUT/venv/bin/pip" install -q -r backend/requirements.txt
PY="$OUT/venv/bin/python"
DATA="$OUT/data"
FINGERPRINT=$(cd backend && "$PY" -m ywc --data-dir "$DATA" certs --host 127.0.0.1 | sed -n 's/^SHA-256 fingerprint for pinning: //p')
(cd backend && exec "$PY" -m ywc --data-dir "$DATA" serve --port 8765 \
  --tls-cert "$DATA/tls/server.crt" --tls-key "$DATA/tls/server.key") > "$OUT/server.log" 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true; rm -rf "$DATA"' EXIT

echo "== simulator tests"
DEVICE=$(xcrun simctl list devices available -j | python3 -c '
import json, sys
devices = json.load(sys.stdin)["devices"]
phones = [d["udid"] for runtime, items in sorted(devices.items(), reverse=True) if "iOS" in runtime for d in items if d["name"].startswith("iPhone")]
print(phones[0])')
# Compile first: the one-time code below lasts only 10 minutes.
xcodebuild -project "$PROJECT" -scheme WorkoutCompanion -destination "id=$DEVICE" -derivedDataPath "$OUT/dd-sim" build-for-testing \
  > "$OUT/build-tests.log" 2>&1 || { grep -E "error:" "$OUT/build-tests.log" | head -60; exit 1; }
CODE=$(cd backend && "$PY" -m ywc --data-dir "$DATA" pair --fixture | sed -n 's/.*one use): //p')
TEST_RUNNER_YWC_URL=https://127.0.0.1:8765 TEST_RUNNER_YWC_FINGERPRINT="$FINGERPRINT" TEST_RUNNER_YWC_CODE="$CODE" \
xcodebuild -project "$PROJECT" -scheme WorkoutCompanion -destination "id=$DEVICE" -derivedDataPath "$OUT/dd-sim" test-without-building \
  > "$OUT/test.log" 2>&1 || { grep -E "error:|failed" "$OUT/test.log" | head -60; exit 1; }
grep -E "Executed [0-9]+ tests|skipped|GYM WORDS" "$OUT/test.log" | tail -5

echo "== touch tests on sample screens"
TOUCH=0
xcodebuild -project "$PROJECT" -scheme WorkoutCompanionUITests -destination "id=$DEVICE" -derivedDataPath "$OUT/dd-sim" test \
  > "$OUT/touch.log" 2>&1 || TOUCH=1
grep -E "error:|Executed [0-9]+ tests|AUDIT|Test Case.*(failed|skipped)" "$OUT/touch.log" | sort -u > "$OUT/touch-summary.log" || true
head -80 "$OUT/touch-summary.log"

echo "== screenshots with sample data"
APP=$(find "$OUT/dd-sim/Build/Products/Debug-iphonesimulator" -maxdepth 1 -name WorkoutCompanion.app)
xcrun simctl boot "$DEVICE" 2>/dev/null || true
xcrun simctl bootstatus "$DEVICE" -b >/dev/null
xcrun simctl install "$DEVICE" "$APP"
sleep 30 # a fresh simulator shows its own notices; let them pass before taking pictures
capture() { # screen, file name
  xcrun simctl launch --terminate-running-process "$DEVICE" dev.ywc.companion -previewScreen "$1" >/dev/null
  sleep 3
  xcrun simctl io "$DEVICE" screenshot "$OUT/$2.png" >/dev/null
}
for screen in setup preferences home menu call call-idle call-speaking call-muted call-reconnect call-memory call-recognized memory memory-off; do
  capture "$screen" "$screen"
done
xcrun simctl ui "$DEVICE" content_size accessibility-large
capture home home-large-text
capture call call-large-text
capture memory memory-large-text
echo "done"
# Last, so that a failed touch test still leaves pictures and logs behind.
[ "$TOUCH" = 0 ] || { echo "TOUCH TESTS FAILED"; exit 1; }
