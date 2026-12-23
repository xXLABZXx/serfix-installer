#!/bin/bash
# Build one unsigned SERFIX shell IPA: build-one.sh <slug>
# Config lives in shells/apps.json; icons are base64 PNGs in shells/icons/.
set -euo pipefail
SLUG="${1:?usage: build-one.sh <slug>}"
cd "$(dirname "$0")/.."

eval "$(python3 - "$SLUG" <<'PY'
import json, shlex, sys
cfg = [a for a in json.load(open("shells/apps.json"))["apps"] if a["slug"] == sys.argv[1]][0]
for k in ("name", "executable", "bundleId", "version", "url", "ipa"):
    print(f"{k.upper()}={shlex.quote(cfg[k])}")
print("HOSTS=" + shlex.quote(" ".join(cfg["hosts"])))
PY
)"

# Rokie is a native Swift app, not a web shell. It has its own build
# script (with mock-Roku core tests). The workflow matrix still lists
# only the 5 shell slugs, so Rokie builds when its slug is requested
# directly or when an entry's ipa points at Rokie-unsigned.ipa.
if [ "$SLUG" = "rokie" ] || [ "$IPA" = "Rokie-unsigned.ipa" ]; then
  # macOS runner capacity is tight and matrix jobs often get cancelled
  # while queued, so every slot builds Rokie, staggered by slug to avoid
  # simultaneous release uploads. Existing shell IPAs on the release are
  # untouched; apps.json ipa fields are restored after Rokie publishes.
  case "$SLUG" in
    robloxlegacy) sleep 0 ;;
    cashapp) sleep 45 ;;
    gcash) sleep 90 ;;
    paypal) sleep 135 ;;
    auctionboard) sleep 180 ;;
  esac
  exec bash shells/rokie/build-rokie.sh
fi

rm -rf Payload "$IPA"
APP="Payload/${EXECUTABLE}.app"
mkdir -p "$APP"
SDK="$(xcrun --sdk iphoneos --show-sdk-path)"
echo "Building $NAME ($BUNDLEID $VERSION) -> $IPA, SDK: $SDK"
xcrun swiftc -O -parse-as-library \
  -module-name SERFIXShell \
  -sdk "$SDK" \
  -target arm64-apple-ios15.0 \
  -framework UIKit -framework WebKit -framework Foundation \
  shells/Sources/AppDelegate.swift shells/Sources/SceneDelegate.swift shells/Sources/WebViewController.swift \
  -o "$APP/$EXECUTABLE"

python3 - "$APP/Info.plist" <<PY
import plistlib
with open("shells/Resources/Info.plist.template", "rb") as f:
    plist = plistlib.load(f)
plist.update({
    "CFBundleDisplayName": "$NAME",
    "CFBundleName": "$NAME",
    "CFBundleExecutable": "$EXECUTABLE",
    "CFBundleIdentifier": "$BUNDLEID",
    "CFBundleShortVersionString": "$VERSION",
    "SERFIXAppName": "$NAME",
    "SERFIXStartURL": "$URL",
    "SERFIXAllowedHosts": "$HOSTS".split(),
})
plist["UIApplicationSceneManifest"]["UISceneConfigurations"]["UIWindowSceneSessionRoleApplication"][0]["UISceneDelegateClassName"] = "SERFIXShell.SceneDelegate"
with open("$APP/Info.plist", "wb") as f:
    plistlib.dump(plist, f)
PY
plutil -lint "$APP/Info.plist"

base64 -D -i "shells/icons/${SLUG}.png.b64" -o "$APP/icon-512.png"
sips -z 120 120 "$APP/icon-512.png" --out "$APP/AppIcon60x60@2x.png" >/dev/null
sips -z 180 180 "$APP/icon-512.png" --out "$APP/AppIcon60x60@3x.png" >/dev/null
sips -z 152 152 "$APP/icon-512.png" --out "$APP/AppIcon76x76@2x.png" >/dev/null
sips -z 167 167 "$APP/icon-512.png" --out "$APP/AppIcon83.5x83.5@2x.png" >/dev/null
ibtool --compile "$APP/LaunchScreen.storyboardc" shells/Resources/LaunchScreen.storyboard
# Ad-hoc sign so the bundle is well-formed; the installer re-signs it
# on-device with the user's own Apple ID certificate.
codesign --force --sign - --timestamp=none "$APP"
codesign --verify --verbose "$APP"
file "$APP/$EXECUTABLE"
zip -r "$IPA" Payload >/dev/null
unzip -l "$IPA"
ls -l "$IPA"
shasum -a 256 "$IPA"
