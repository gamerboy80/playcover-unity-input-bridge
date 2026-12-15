#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p build
python3 profiles.py zzz build/ZZZTestProfile.h --playcover-plugin
sdk=$(xcrun --sdk macosx --show-sdk-path)
xcrun clang++ -target arm64-apple-ios15.0-macabi -isysroot "$sdk" -std=c++20 -O2 \
    -fobjc-arc -Wall -Wextra -Werror -Ibuild -c src/ZZZResolver.mm -o build/test-zzz-resolver.o
xcrun clang -target arm64-apple-ios15.0-macabi -isysroot "$sdk" \
    -fobjc-arc -Wall -Wextra -Werror -framework Foundation -lc++ \
    tests/zzz-resolver.m build/test-zzz-resolver.o -o build/test-zzz-resolver
build/test-zzz-resolver
ZZZ_NATIVE_RESOLVER="$PWD/build/test-zzz-resolver" python3 -m unittest discover -s tests -v
xcrun clang -fobjc-arc -Wall -Wextra -Werror -framework Foundation tests/pointer-lock.m -o build/test-pointer-lock
build/test-pointer-lock
xcrun clang -target arm64-apple-ios15.0-macabi -isysroot "$sdk" \
    -iframework "$sdk/System/iOSSupport/System/Library/Frameworks" \
    -F"$sdk/System/iOSSupport/System/Library/Frameworks" \
    -L"$sdk/System/iOSSupport/usr/lib" -fobjc-arc -Wall -Wextra -Werror \
    -framework Foundation -framework UIKit tests/text-input.m -o build/test-text-input
build/test-text-input
xcrun clang -Wall -Wextra -Werror tests/scroll.c -o build/test-scroll
build/test-scroll
xcrun clang -Wall -Wextra -Werror tests/mouse-presence.c -o build/test-mouse-presence
build/test-mouse-presence
for typed in 0 1; do
    xcrun clang -Wall -Wextra -Werror -DGameTypeStatics=$typed \
        tests/input-statics.c -o build/test-input-statics-$typed
    build/test-input-statics-$typed
done
for buttons in 0 1; do
    xcrun clang -fobjc-arc -Wall -Wextra -Werror -framework Foundation \
        -DGameLegacyButtons=$buttons tests/legacy-backend.m -o build/test-legacy-$buttons
    build/test-legacy-$buttons
done
xcrun clang -fobjc-arc -Wall -Wextra -Werror -framework AppKit tests/native-wheel.m -o build/test-native-wheel
build/test-native-wheel
for backend in 0 1; do
    xcrun clang -fobjc-arc -Wall -Wextra -Werror -framework AppKit \
        -DGameLegacyBackend=$backend tests/event-handler.m -o build/test-event-handler-$backend
    build/test-event-handler-$backend
done
xcrun clang -fobjc-arc -Wall -Wextra -Werror -framework AppKit \
    -DGameNativeMenuButtons=1 tests/event-handler.m -o build/test-event-handler-native-menu
build/test-event-handler-native-menu
xcrun clang -fobjc-arc -Wall -Wextra -Werror -framework AppKit \
    -DGameLegacySupplement=1 -DGameNativeMenuButtons=1 tests/event-handler.m -o build/test-event-handler-supplement
build/test-event-handler-supplement
