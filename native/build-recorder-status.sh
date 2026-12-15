#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
output="${1:-$HOME/Applications/Work Archive Open Status.app}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
app="$tmp/Work Archive Open Status.app"
mkdir -p "$app/Contents/MacOS"
swiftc -swift-version 5 -O RecorderStatusMenu.swift -o "$app/Contents/MacOS/WorkArchiveStatus"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.workarchive.open.status-menu</string>
<key>CFBundleExecutable</key><string>WorkArchiveStatus</string>
<key>CFBundleName</key><string>Work Archive Open Status</string>
<key>CFBundleDisplayName</key><string>Work Archive Open Status</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>LSUIElement</key><true/>
</dict></plist>
PLIST
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify "$app"
"$app/Contents/MacOS/WorkArchiveStatus" --self-test
mkdir -p "$(dirname "$output")"
ditto "$app" "$output"
echo "$output"
