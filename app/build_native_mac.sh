#!/bin/bash
# Build the two native libraries for macOS on Apple silicon (liboqs.dylib, librandomx.dylib).
# Run on the Mac with cmake on PATH (e.g. pip install cmake). Needs the Xcode command line tools.
# Output: dist/mac-native/librandomx.dylib and dist/mac-native/lib/liboqs.dylib (the layout liboqs-python expects)
set -euo pipefail
cd "$(dirname "$0")/.."
export MACOSX_DEPLOYMENT_TARGET=12.0
OUT="$PWD/dist/mac-native"; mkdir -p "$OUT/lib"
BUILD=$(mktemp -d); trap 'rm -rf "$BUILD"' EXIT
JOBS=$(sysctl -n hw.ncpu)
TC=(-DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES=arm64)

echo "[1/2] liboqs 0.16.0 (SLH-DSA-SHA2-192s only)"
git -c advice.detachedHead=false clone -q --depth 1 --branch 0.16.0 https://github.com/open-quantum-safe/liboqs "$BUILD/liboqs"
cmake -S "$BUILD/liboqs" -B "$BUILD/liboqs/build" "${TC[@]}" -DOQS_USE_OPENSSL=OFF -DBUILD_SHARED_LIBS=ON \
    -DOQS_BUILD_ONLY_LIB=ON -DOQS_MINIMAL_BUILD="SIG_slh_dsa_pure_sha2_192s" -DOQS_DIST_BUILD=ON >/dev/null
cmake --build "$BUILD/liboqs/build" -j "$JOBS" >/dev/null
cp "$(find "$BUILD/liboqs/build/lib" -name 'liboqs.*.dylib' -type f | head -1)" "$OUT/lib/liboqs.dylib"
install_name_tool -id @loader_path/liboqs.dylib "$OUT/lib/liboqs.dylib"

echo "[2/2] RandomX v2.0.1 with the KOZANE salt"
git -c advice.detachedHead=false clone -q --depth 1 --branch v2.0.1 https://github.com/tevador/RandomX "$BUILD/RandomX"
python3 - "$BUILD/RandomX/src/configuration.h" <<'PY'
import sys
path = sys.argv[1]
text = open(path).read()
old = '"RandomX\\x03"'
if text.count(old) != 1:
    sys.exit("unexpected RandomX source: salt not found")
open(path, "w").write(text.replace(old, '"KOZANE-RandomX\\x01"'))
PY
cmake -S "$BUILD/RandomX" -B "$BUILD/RandomX/build" "${TC[@]}" -DBUILD_SHARED_LIBS=ON >/dev/null
cmake --build "$BUILD/RandomX/build" -j "$JOBS" --target randomx >/dev/null
cp "$(find "$BUILD/RandomX/build" -name 'librandomx*.dylib' -type f | head -1)" "$OUT/librandomx.dylib"
install_name_tool -id @loader_path/librandomx.dylib "$OUT/librandomx.dylib"
for f in "$OUT"/librandomx.dylib "$OUT"/lib/liboqs.dylib; do echo "$f:"; otool -L "$f" | tail -n +2; done
