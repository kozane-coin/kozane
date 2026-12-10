#!/bin/sh
# KOZANE testnet: one-time setup. Builds liboqs (SLH-DSA) and RandomX (KOZANE salt) into ./.venv
# and installs the Python packages there. Takes 5-10 minutes. Nothing is installed system-wide.
set -e
cd "$(dirname "$0")"

missing=""
for tool in python3 git cmake make cc c++; do
    command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
done
if [ -n "$missing" ]; then
    echo "Missing tools:$missing"
    echo "  Ubuntu / Debian / WSL:  sudo apt install -y python3 python3-venv git cmake build-essential"
    echo "  macOS:                  xcode-select --install && brew install cmake"
    exit 1
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || {
    echo "Python 3.11 or newer is required (found $(python3 --version))."; exit 1; }

echo "[1/4] Python packages"
python3 -m venv .venv || { echo "Ubuntu / Debian: sudo apt install -y python3-venv"; exit 1; }
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q cryptography==51.0.1 liboqs-python==0.16.0.2

JOBS=$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 2)
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT

echo "[2/4] liboqs 0.16.0 (SLH-DSA-SHA2-192s only)"
git -c advice.detachedHead=false clone -q --depth 1 --branch 0.16.0 https://github.com/open-quantum-safe/liboqs "$BUILD/liboqs"
cmake -S "$BUILD/liboqs" -B "$BUILD/liboqs/build" -DOQS_USE_OPENSSL=OFF -DBUILD_SHARED_LIBS=ON \
    -DOQS_BUILD_ONLY_LIB=ON -DOQS_MINIMAL_BUILD="SIG_slh_dsa_pure_sha2_192s" \
    -DCMAKE_INSTALL_PREFIX="$PWD/.venv/oqs" -DCMAKE_INSTALL_LIBDIR=lib >/dev/null
cmake --build "$BUILD/liboqs/build" -j "$JOBS" >/dev/null
cmake --install "$BUILD/liboqs/build" >/dev/null

echo "[3/4] RandomX v2.0.1 with the KOZANE salt"
git -c advice.detachedHead=false clone -q --depth 1 --branch v2.0.1 https://github.com/tevador/RandomX "$BUILD/RandomX"
.venv/bin/python - "$BUILD/RandomX/src/configuration.h" <<'PY'
import sys
path = sys.argv[1]
text = open(path).read()
old = '"RandomX\\x03"'
if text.count(old) != 1:
    sys.exit("unexpected RandomX source: salt not found")
open(path, "w").write(text.replace(old, '"KOZANE-RandomX\\x01"'))
PY
cmake -S "$BUILD/RandomX" -B "$BUILD/RandomX/build" -DBUILD_SHARED_LIBS=ON -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PWD/.venv/randomx" -DCMAKE_INSTALL_LIBDIR=lib >/dev/null
cmake --build "$BUILD/RandomX/build" -j "$JOBS" >/dev/null
cmake --install "$BUILD/RandomX/build" >/dev/null

echo "[4/4] Self-test"
.venv/bin/python kozane.py selftest
echo
echo "Done. Start a testnet node that mines:"
echo "  .venv/bin/python kozane.py node --net test --mine"
