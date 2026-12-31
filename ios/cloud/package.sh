#!/usr/bin/env bash
# macOS only. Packs the unsigned Release app that ci.sh has just compiled, then checks what is really inside the package.
# usage: package.sh path/to/WorkoutCompanion.app output-folder
set -euo pipefail
APP=$1
mkdir -p "$2"
OUT=$(cd "$2" && pwd)
BUILD="${GITHUB_RUN_NUMBER:-0}"
REVISION="${GITHUB_SHA:-local00}"
IPA="$OUT/WorkoutCompanion-$BUILD-${REVISION:0:7}-unsigned.ipa"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
fail() { echo "PACKAGE CHECK FAILED: $*" >&2; exit 1; }

mkdir -p "$WORK/in/Payload" "$WORK/check"
cp -R "$APP" "$WORK/in/Payload/"
(cd "$WORK/in" && zip -qry "$IPA" Payload)
unzip -q "$IPA" -d "$WORK/check"
B="$WORK/check/Payload/WorkoutCompanion.app"
EXE="$B/WorkoutCompanion"
# plutil may print "no value" as normal output, so only a successful answer counts.
plist() { local value; if value=$(plutil -extract "$1" raw -o - "$B/Info.plist" 2>/dev/null); then printf '%s' "$value"; fi; }
is() { [ "$(plist "$1")" = "$2" ] || fail "$1 is '$(plist "$1")', expected '$2'"; }

[ -x "$EXE" ] || fail "executable missing"
[ "$(lipo -archs "$EXE")" = "arm64" ] || fail "not arm64 only"
vtool -show-build "$EXE" > "$WORK/build.txt"
grep -Eq 'platform +IOS *$' "$WORK/build.txt" || fail "not built for a real iPhone"
is CFBundleIdentifier dev.ywc.companion
is CFBundleExecutable WorkoutCompanion
is CFBundleVersion "$BUILD"
is DTPlatformName iphoneos
is MinimumOSVersion 17.4
is UIBackgroundModes.0 audio
is NSAppTransportSecurity.NSAllowsLocalNetworking true
[ -z "$(plist NSAppTransportSecurity.NSAllowsArbitraryLoads)" ] || fail "transport security is weakened"
for key in NSMicrophoneUsageDescription NSSpeechRecognitionUsageDescription NSLocalNetworkUsageDescription; do
  [ -n "$(plist $key)" ] || fail "$key is missing"
done
[ ! -e "$B/_CodeSignature" ] || fail "already signed"
find "$B" \( -name '*.mobileprovision' -o -name '*.json' -o -name '*.db' -o -name '*.sqlite*' -o -name '*.xctest' -o -name '*.log' \
  -o -name '*.pem' -o -name '*.key' -o -name '*.crt' -o -name '*.p12' -o -name '*.wav' -o -name '*.dylib' \) > "$WORK/unwanted.txt"
[ ! -s "$WORK/unwanted.txt" ] || { cat "$WORK/unwanted.txt"; fail "files that do not belong in the app"; }
strings -a "$EXE" > "$WORK/strings.txt"
if grep -q "Test line (debug build)" "$WORK/strings.txt"; then fail "debug input is in the release app"; fi

echo "All package checks passed."
unzip -l "$IPA"
shasum -a 256 "$IPA"
