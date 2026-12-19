#!/bin/sh
set -eu
cd "$(dirname "$0")"
sdk=${1:-"$HOME/Desktop/SG100_SDK"}
lib="$sdk/lib/macos-arm64"
mkdir -p build
clang++ -std=c++17 -dynamiclib -I"$sdk/include" skydive_interface/sg100_control.cpp \
  "$lib/libsg100_sdk.dylib" -Wl,-rpath,"$lib" -o build/libsg100_control.new.dylib
mv build/libsg100_control.new.dylib build/libsg100_control.dylib
