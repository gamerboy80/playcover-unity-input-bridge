#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
out=build/tests
mkdir -p "$out"
sdk=$(xcrun --sdk macosx --show-sdk-path)
warnings='-Wall -Wextra -Werror'
catalyst="-target arm64-apple-ios15.0-macabi -isysroot $sdk"
appkit="-fobjc-arc $warnings -framework AppKit"

python3 -m patcher.profiles zzz "$out/ZZZTestProfile.h" --playcover-plugin
xcrun clang++ $catalyst -std=c++20 -O2 -fobjc-arc $warnings -I"$out" \
    -c plugins/zzz/ZZZResolver.mm -o "$out/test-zzz-resolver.o"
xcrun clang $catalyst -fobjc-arc $warnings -Isrc/host -framework Foundation -lc++ \
    tests/native/zzz-resolver.m "$out/test-zzz-resolver.o" -o "$out/test-zzz-resolver"
"$out/test-zzz-resolver"
ZZZ_NATIVE_RESOLVER="$PWD/$out/test-zzz-resolver" python3 -m unittest discover -s tests/python -v

xcrun clang -fobjc-arc $warnings -framework Foundation tests/native/pointer-lock.m -o "$out/test-pointer-lock"
"$out/test-pointer-lock"
xcrun clang $catalyst -iframework "$sdk/System/iOSSupport/System/Library/Frameworks" \
    -F"$sdk/System/iOSSupport/System/Library/Frameworks" -L"$sdk/System/iOSSupport/usr/lib" \
    -fobjc-arc $warnings -framework Foundation -framework UIKit tests/native/text-input.m -o "$out/test-text-input"
"$out/test-text-input"

for name in scroll mouse-presence unreal-input; do
    xcrun clang $warnings "tests/native/$name.c" -o "$out/test-$name"
    "$out/test-$name"
done
for typed in 0 1; do
    xcrun clang $warnings -DGameTypeStatics=$typed tests/native/input-statics.c -o "$out/test-input-statics-$typed"
    "$out/test-input-statics-$typed"
done
for buttons in 0 1; do
    xcrun clang -fobjc-arc $warnings -framework Foundation \
        -DGameLegacyButtons=$buttons tests/native/legacy-backend.m -o "$out/test-legacy-$buttons"
    "$out/test-legacy-$buttons"
done
xcrun clang $appkit tests/native/native-wheel.m -o "$out/test-native-wheel"
"$out/test-native-wheel"

for native_menu in 0 1; do
    xcrun clang $appkit -DGameNativeMenuButtons=$native_menu tests/native/event-handler.m -o "$out/test-event-handler-$native_menu"
    "$out/test-event-handler-$native_menu"
done
