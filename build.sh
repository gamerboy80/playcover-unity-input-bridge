#!/bin/sh
set -eu

step='starting the build'
on_error() {
  result=$?
  trap - EXIT
  if [ "$result" -ne 0 ]; then
    printf 'Build stopped while %s (exit status %s).\n' "$step" "$result" >&2
  fi
  exit "$result"
}
trap on_error EXIT

cd "$(dirname "$0")"
profile=${1:-zzz}
plugin=
if [ "$profile" = --playcover-plugin ]; then
  profile=zzz
  plugin=--playcover-plugin
fi
printf 'Preparing the input bridge for profile %s...\n' "$profile"

step='finding the macOS build tools'
sdk=$(xcrun --sdk macosx --show-sdk-path)

# Validate before using the ID as a path component.
step='checking the selected game profile'
profile=$(python3 -c 'import sys; from profiles import load_profile; print(load_profile(sys.argv[1])["id"])' "$profile")
printf 'Using profile %s.\n' "$profile"

build_dir="build/$profile"
library=NativeInputBridge
if [ -n "$plugin" ]; then
  build_dir=build/playcover
  library=ZZZDesktopInput
fi
mkdir -p "$build_dir"

step='generating the profile settings'
printf 'Preparing profile settings...\n'
python3 profiles.py "$profile" "$build_dir/Profile.h" ${plugin:+"$plugin"}

step='compiling the input bridge'
printf 'Compiling the input bridge...\n'
set -- -target arm64-apple-ios15.0-macabi -isysroot "$sdk" \
  -iframework "$sdk/System/iOSSupport/System/Library/Frameworks" \
  -I"$build_dir" -fobjc-arc -Wall -Wextra -Werror
if [ -n "$plugin" ]; then
  xcrun clang++ "$@" -std=c++20 -O2 -fvisibility=hidden -c src/ZZZResolver.mm -o "$build_dir/ZZZResolver.o"
  set -- "$@" -DZZZ_PLAYCOVER_PLUGIN -fvisibility=hidden src/ZZZPlugin.m "$build_dir/ZZZResolver.o" -lc++
  install_name="@rpath/$library.dylib"
else
  install_name="@executable_path/Frameworks/$library.dylib"
fi
xcrun clang "$@" -dynamiclib -install_name "$install_name" \
  -F"$sdk/System/iOSSupport/System/Library/Frameworks" -L"$sdk/System/iOSSupport/usr/lib" \
  -framework Foundation -framework UIKit -framework CoreGraphics \
  src/NativeInputBridge.m -o "$build_dir/$library.dylib"

step='signing and verifying the input bridge'
printf 'Signing and checking the build...\n'
codesign --force --sign - "$build_dir/$library.dylib"
codesign --verify --strict "$build_dir/$library.dylib"
printf 'Build complete: %s/%s.dylib\n' "$build_dir" "$library"
