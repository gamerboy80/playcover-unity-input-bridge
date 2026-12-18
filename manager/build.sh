#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
app="build/Patch Manager.app"
icons=build/PatchManager.iconset
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$icons"
sips -s format png manager/Icon.svg --out build/Icon.png >/dev/null
for size in 16 32 128 256 512; do
    sips -Z "$size" build/Icon.png --out "$icons/icon_${size}x${size}.png" >/dev/null
    sips -Z "$((size * 2))" build/Icon.png --out "$icons/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$icons" -o "$app/Contents/Resources/PatchManager.icns"
cp manager/Info.plist "$app/Contents/"
xcrun swiftc -parse-as-library -warnings-as-errors -target arm64-apple-macos14.0 \
    -module-cache-path build/SwiftModuleCache manager/*.swift -o "$app/Contents/MacOS/PatchManager"
codesign --force --sign - "$app"
codesign --verify --strict "$app"
# Notify Launch Services when rebuilding an existing bundle in place.
touch "$app"
echo "Built $app"
