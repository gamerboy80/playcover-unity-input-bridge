#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p build
sdk=$(xcrun --sdk macosx --show-sdk-path)
warnings='-Wall -Wextra -Werror'
catalyst="-target arm64-apple-ios15.0-macabi -isysroot $sdk"
appkit="-fobjc-arc $warnings -framework AppKit"

python3 profiles.py zzz build/ZZZTestProfile.h --playcover-plugin
xcrun clang++ $catalyst -std=c++20 -O2 -fobjc-arc $warnings -Ibuild \
    -c plugins/zzz/ZZZResolver.mm -o build/test-zzz-resolver.o
xcrun clang $catalyst -fobjc-arc $warnings -framework Foundation -lc++ \
    tests/zzz-resolver.m build/test-zzz-resolver.o -o build/test-zzz-resolver
build/test-zzz-resolver
ZZZ_NATIVE_RESOLVER="$PWD/build/test-zzz-resolver" python3 -m unittest discover -s tests -v

xcrun clang -fobjc-arc $warnings -framework Foundation tests/pointer-lock.m -o build/test-pointer-lock
build/test-pointer-lock
xcrun clang $catalyst -iframework "$sdk/System/iOSSupport/System/Library/Frameworks" \
    -F"$sdk/System/iOSSupport/System/Library/Frameworks" -L"$sdk/System/iOSSupport/usr/lib" \
    -fobjc-arc $warnings -framework Foundation -framework UIKit tests/text-input.m -o build/test-text-input
build/test-text-input

for name in scroll mouse-presence unreal-input; do
    xcrun clang $warnings tests/$name.c -o build/test-$name
    build/test-$name
done
for typed in 0 1; do
    xcrun clang $warnings -DGameTypeStatics=$typed tests/input-statics.c -o build/test-input-statics-$typed
    build/test-input-statics-$typed
done
for buttons in 0 1; do
    xcrun clang -fobjc-arc $warnings -framework Foundation \
        -DGameLegacyButtons=$buttons tests/legacy-backend.m -o build/test-legacy-$buttons
    build/test-legacy-$buttons
done
xcrun clang $appkit tests/native-wheel.m -o build/test-native-wheel
build/test-native-wheel

for native_menu in 0 1; do
    xcrun clang $appkit -DGameNativeMenuButtons=$native_menu tests/event-handler.m -o build/test-event-handler-$native_menu
    build/test-event-handler-$native_menu
done
