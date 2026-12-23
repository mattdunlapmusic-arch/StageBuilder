#!/bin/bash
# Builds StageBuilder.app: its own Python inside, native window, then installs it to Applications.
# Double-click to run. Takes a few minutes the first time. Log: build/build.log
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
BUILD="$ROOT/build"
APP="$BUILD/StageBuilder.app"
LOG="$BUILD/build.log"
PYVER="3.12"
mkdir -p "$BUILD"
exec > >(tee "$LOG") 2>&1
step() { echo; echo "== $*"; }
fail() { echo; echo "BUILD FAILED: $*"; echo "STATUS: FAILED" >> "$LOG"; read -n 1 -s -r -p "Press any key to close"; exit 1; }
trap 'fail "line $LINENO: $BASH_COMMAND"' ERR

step "Checking tools"
[ "$(uname -m)" = "arm64" ] || fail "this build is for Apple Silicon"
for t in curl tar iconutil sips plutil ditto; do command -v "$t" >/dev/null || fail "missing $t"; done
HOSTPY=""
for c in /opt/homebrew/bin/python3 /usr/bin/python3; do [ -x "$c" ] && HOSTPY="$c" && break; done
[ -n "$HOSTPY" ] || fail "no python3 to read the release list"

step "Finding a standalone Python $PYVER (python-build-standalone)"
URL="$(curl -fsSL https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest | "$HOSTPY" -c '
import json, re, sys
rel = json.load(sys.stdin)
pat = re.compile(r"^cpython-'"$PYVER"'\.\d+\+\d+-aarch64-apple-darwin-install_only\.tar\.gz$")
urls = [a["browser_download_url"] for a in rel["assets"] if pat.match(a["name"])]
print(urls[0] if urls else "")')"
[ -n "$URL" ] || fail "no Python $PYVER build found in the latest release"
echo "$URL"

step "Assembling the app bundle"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"
curl -fL --retry 3 -o "$BUILD/python.tar.gz" "$URL"
tar -xzf "$BUILD/python.tar.gz" -C "$APP/Contents/Resources"
PY="$APP/Contents/Resources/python/bin/python$PYVER"
[ -x "$PY" ] || fail "Python did not unpack"
"$PY" -c 'import sys; print(sys.version)'

step "Installing libraries into the app (this is the slow part)"
"$PY" -m pip install --upgrade --quiet pip
"$PY" -m pip install --quiet -r "$ROOT/requirements.txt" pywebview httpx

step "Copying StageBuilder"
rsync -a --exclude __pycache__ "$ROOT/stagebuilder" "$APP/Contents/Resources/app/"
cat > "$APP/Contents/MacOS/StageBuilder" <<EOF
#!/bin/bash
DIR="\$(cd "\$(dirname "\$0")/.." && pwd)"
export PYTHONPATH="\$DIR/Resources/app"
exec "\$DIR/Resources/python/bin/python$PYVER" -m stagebuilder.app
EOF
chmod +x "$APP/Contents/MacOS/StageBuilder"

step "Icon and Info.plist"
ICONSET="$BUILD/StageBuilder.iconset"
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$ROOT/packaging/icon_1024.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); sips -z $d $d "$ROOT/packaging/icon_1024.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/StageBuilder.icns"
VERSION="$(date +%Y.%m.%d)"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>StageBuilder</string>
  <key>CFBundleDisplayName</key><string>StageBuilder</string>
  <key>CFBundleIdentifier</key><string>com.mattdunlapmusic.stagebuilder</string>
  <key>CFBundleExecutable</key><string>StageBuilder</string>
  <key>CFBundleIconFile</key><string>StageBuilder</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSApplicationCategoryType</key><string>public.app-category.music</string>
  <key>NSLocalNetworkUsageDescription</key><string>StageBuilder serves the chord charts to iPads on your network.</string>
  <key>NSBonjourServices</key><array><string>_http._tcp</string></array>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
plutil -lint "$APP/Contents/Info.plist"

step "Checking the bundled Python can load everything"
"$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import librosa, fastapi, uvicorn, webview, mido, rtmidi, zeroconf, reportlab; import stagebuilder.server, stagebuilder.app; print("imports ok")' "$APP/Contents/Resources/app"

step "Running the test suite with the app's own Python"
( cd "$ROOT" && PY="$PY" tests/run_all.sh ) || fail "tests failed"

step "Installing"
DEST="/Applications"
[ -w "$DEST" ] || DEST="$HOME/Applications"
mkdir -p "$DEST"
rm -rf "$DEST/StageBuilder.app"
ditto "$APP" "$DEST/StageBuilder.app"
xattr -cr "$DEST/StageBuilder.app" 2>/dev/null || true
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DEST/StageBuilder.app" || true
du -sh "$DEST/StageBuilder.app"
echo
echo "Installed: $DEST/StageBuilder.app"
echo "STATUS: OK"
trap - ERR
read -n 1 -s -r -t 30 -p "Done. This window closes in 30 seconds." || true
