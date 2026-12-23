#!/bin/bash
# Build Rokie (native iOS Roku remote) as an unsigned IPA.
# Runs the core test harness against a mock Roku ECP server first;
# a test failure fails the build before any IPA is produced.
set -euo pipefail
cd "$(dirname "$0")/../.."


# Capture the whole build log; on failure surface its tail as a workflow
# annotation so the error is readable without authenticated log access.
BUILD_LOG="$(mktemp /tmp/rokie-build.XXXXXX)"
exec > >(tee "$BUILD_LOG") 2>&1
annotate_on_exit() {
  local code=$?
  sleep 1
  if [ "$code" -ne 0 ]; then
    python3 - "$BUILD_LOG" <<'PYEOF'
import sys
msg = open(sys.argv[1], errors="replace").read()[-3500:]
msg = msg.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
print(f"::error title=Rokie build failed::{msg}")
PYEOF
  fi
}
trap annotate_on_exit EXIT
set -x

IPA="Rokie-unsigned.ipa"
APP="Payload/Rokie.app"
MOCK_PORT=18060
MOCK_LOG="$(mktemp /tmp/rokie-mock.XXXXXX)"
TEST_BIN="$(mktemp /tmp/rokie-tests.XXXXXX)"


# Surface failures as workflow annotations (readable without log access).
run_or_annotate() {
  local label="$1"; shift
  local log; log="$(mktemp /tmp/rokie-step.XXXXXX)"
  echo "+ $label: $*"
  if "$@" >"$log" 2>&1; then
    cat "$log"
  else
    cat "$log"
    python3 - "$label" "$log" <<'PYEOF'
import sys
label, path = sys.argv[1], sys.argv[2]
msg = open(path, errors="replace").read()[-3000:]
msg = msg.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
print(f"::error title=Rokie {label} failed::{msg}")
PYEOF
    exit 1
  fi
}

echo "== Rokie core tests (mock Roku ECP server) =="
xcrun swiftc --version || true
python3 shells/rokie/Tests/mock_roku.py "$MOCK_PORT" "$MOCK_LOG" &
MOCK_PID=$!
for i in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${MOCK_PORT}/query/device-info" >/dev/null 2>&1; then
    break
  fi
  sleep 0.3
done
run_or_annotate "core-test-compile" xcrun swiftc -Onone -parse-as-library \
  -module-name RokieCoreTests \
  shells/rokie/Sources/RokuCore.swift \
  shells/rokie/Tests/CoreTests.swift \
  -o "$TEST_BIN"
run_or_annotate "core-tests" python3 -c 'import subprocess,sys; sys.exit(subprocess.run(sys.argv[2:],timeout=120).returncode)' x env ROKIE_MOCK_PORT="$MOCK_PORT" "$TEST_BIN"
echo "-- mock server received:"
cat "$MOCK_LOG"
grep -q "POST /keypress/Home" "$MOCK_LOG"
grep -q "POST /keypress/VolumeUp" "$MOCK_LOG"
grep -q "POST /keypress/Lit_h" "$MOCK_LOG"
grep -q "POST /keypress/Lit_%20" "$MOCK_LOG"
grep -q "POST /launch/12" "$MOCK_LOG"
grep -q "POST /keypress/Info" "$MOCK_LOG"
grep -q "POST /keypress/Home host=127.0.0.1:${MOCK_PORT} content-length=0" "$MOCK_LOG"
kill "$MOCK_PID" 2>/dev/null || true
echo "== Rokie core tests passed =="

echo "== Building Rokie.app =="
rm -rf Payload "$IPA"
mkdir -p "$APP"
SDK="$(xcrun --sdk iphoneos --show-sdk-path)"
echo "SDK: $SDK"
run_or_annotate "app-compile" python3 -c 'import subprocess,sys; sys.exit(subprocess.run(sys.argv[2:],timeout=420).returncode)' x xcrun swiftc -O -no-whole-module-optimization -parse-as-library \
  -module-name Rokie \
  -sdk "$SDK" \
  -target arm64-apple-ios15.0 \
  -framework UIKit -framework SwiftUI -framework Foundation -framework Network \
  shells/rokie/Sources/RokuCore.swift \
  shells/rokie/Sources/RokieApp.swift \
  -o "$APP/Rokie"

cp shells/rokie/Resources/Info.plist "$APP/Info.plist"
plutil -lint "$APP/Info.plist"
plutil -p "$APP/Info.plist"

base64 -D -i shells/icons/rokie.png.b64 -o "$APP/icon-512.png"
sips -z 120 120 "$APP/icon-512.png" --out "$APP/AppIcon60x60@2x.png" >/dev/null
sips -z 180 180 "$APP/icon-512.png" --out "$APP/AppIcon60x60@3x.png" >/dev/null
sips -z 152 152 "$APP/icon-512.png" --out "$APP/AppIcon76x76@2x.png" >/dev/null
sips -z 167 167 "$APP/icon-512.png" --out "$APP/AppIcon83.5x83.5@2x.png" >/dev/null
ibtool --compile "$APP/LaunchScreen.storyboardc" shells/Resources/LaunchScreen.storyboard

# Ad-hoc sign so the bundle is well-formed; the SERFIX installer re-signs
# it on-device with the user's own Apple ID certificate.
codesign --force --sign - --timestamp=none "$APP"
codesign --verify --verbose "$APP"
file "$APP/Rokie"
zip -r "$IPA" Payload >/dev/null
unzip -l "$IPA"
ls -l "$IPA"
shasum -a 256 "$IPA"
