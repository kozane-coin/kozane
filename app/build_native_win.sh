#!/bin/bash
# Cross-compile the two native libraries for Windows x64 (oqs.dll, randomx.dll) on Linux/WSL.
# Needs an llvm-mingw toolchain: LLVM_MINGW=/path/to/llvm-mingw-...-x86_64 app/build_native_win.sh
# Output: dist/win-native/randomx.dll and dist/win-native/bin/oqs.dll (the layout liboqs-python expects)
set -euo pipefail
cd "$(dirname "$0")/.."
: "${LLVM_MINGW:?set LLVM_MINGW to the llvm-mingw directory}"
export PATH="$LLVM_MINGW/bin:$PATH"
OUT="$PWD/dist/win-native"; mkdir -p "$OUT"
BUILD=$(mktemp -d); trap 'rm -rf "$BUILD"' EXIT
JOBS=$(nproc)
TC=(-DCMAKE_SYSTEM_NAME=Windows -DCMAKE_SYSTEM_PROCESSOR=AMD64
    -DCMAKE_C_COMPILER=x86_64-w64-mingw32-clang -DCMAKE_CXX_COMPILER=x86_64-w64-mingw32-clang++
    -DCMAKE_RC_COMPILER=x86_64-w64-mingw32-windres -DCMAKE_ASM_COMPILER=x86_64-w64-mingw32-clang
    "-DCMAKE_SHARED_LINKER_FLAGS=-static" -DCMAKE_BUILD_TYPE=Release)

echo "[1/2] liboqs 0.16.0 (SLH-DSA-SHA2-192s only)"
git -c advice.detachedHead=false clone -q --depth 1 --branch 0.16.0 https://github.com/open-quantum-safe/liboqs "$BUILD/liboqs"
cmake -S "$BUILD/liboqs" -B "$BUILD/liboqs/build" "${TC[@]}" -DOQS_USE_OPENSSL=OFF -DBUILD_SHARED_LIBS=ON \
    -DOQS_BUILD_ONLY_LIB=ON -DOQS_MINIMAL_BUILD="SIG_slh_dsa_pure_sha2_192s" -DOQS_DIST_BUILD=ON >/dev/null
cmake --build "$BUILD/liboqs/build" -j "$JOBS" >/dev/null
mkdir -p "$OUT/bin"; find "$BUILD/liboqs/build" -name "*oqs*.dll" -exec cp {} "$OUT/bin/oqs.dll" \;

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
find "$BUILD/RandomX/build" -name "*randomx*.dll" -exec cp {} "$OUT/randomx.dll" \;
ls -la "$OUT"
for f in "$OUT"/*.dll "$OUT"/bin/*.dll; do echo "$f needs:"; x86_64-w64-mingw32-objdump -p "$f" | grep "DLL Name" | sed 's/^/   /'; done
