"""Thin ctypes wrapper around RandomX v2 (custom salt "KOZANE-RandomX\\x01").

Uses the library built into .venv/randomx (SPEC.md section 7). Runs in light mode (no dataset, ~256 MB).
"""
from __future__ import annotations

import ctypes as ct
import os
import threading
from pathlib import Path

_LIB_DIR = Path(__file__).resolve().parent.parent / ".venv" / "randomx" / "lib"
_LIB_PATH = os.environ.get("KOZANE_RANDOMX_LIB") or next(
    (str(p) for p in (_LIB_DIR / "librandomx.so", _LIB_DIR / "librandomx.dylib", _LIB_DIR / "randomx.dll") if p.exists()),
    str(_LIB_DIR / "librandomx.so"))
_lib = ct.CDLL(_LIB_PATH)
_lib.randomx_get_flags.restype = ct.c_int
_lib.randomx_alloc_cache.restype = ct.c_void_p
_lib.randomx_alloc_cache.argtypes = [ct.c_int]
_lib.randomx_init_cache.argtypes = [ct.c_void_p, ct.c_char_p, ct.c_size_t]
_lib.randomx_create_vm.restype = ct.c_void_p
_lib.randomx_create_vm.argtypes = [ct.c_int, ct.c_void_p, ct.c_void_p]
_lib.randomx_destroy_vm.argtypes = [ct.c_void_p]
_lib.randomx_release_cache.argtypes = [ct.c_void_p]
_lib.randomx_calculate_hash.argtypes = [ct.c_void_p, ct.c_char_p, ct.c_size_t, ct.c_char_p]

FLAG_V2 = 128
_FLAGS = _lib.randomx_get_flags() | FLAG_V2
_lock = threading.Lock()          # a VM cannot be shared between threads, so use one at a time
_vms: dict[bytes, tuple[int, int]] = {}         # key -> VM. The key changes only every 2048 blocks, so a few are enough.


def _vm(key: bytes) -> int:
    if key not in _vms:
        if len(_vms) >= 2:                       # free the oldest one (~256 MB each)
            old_cache, old_vm = _vms.pop(next(iter(_vms)))
            _lib.randomx_destroy_vm(old_vm)
            _lib.randomx_release_cache(old_cache)
        cache = _lib.randomx_alloc_cache(_FLAGS)
        if not cache:
            raise RuntimeError("cannot allocate RandomX cache")
        _lib.randomx_init_cache(cache, key, len(key))
        vm = _lib.randomx_create_vm(_FLAGS, cache, None)
        if not vm:
            raise RuntimeError("cannot create RandomX VM")
        _vms[key] = (cache, vm)
    return _vms[key][1]


def hash(key: bytes, data: bytes) -> bytes:  # noqa: A001
    out = ct.create_string_buffer(32)
    with _lock:
        _lib.randomx_calculate_hash(_vm(key), data, len(data), out)
    return out.raw
