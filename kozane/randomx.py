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


# ----- fast mode (mining only): one 2 GB dataset per process, shared by its threads. Same hash values as light mode. -----
FLAG_FULL_MEM = 4
_lib.randomx_alloc_dataset.restype = ct.c_void_p
_lib.randomx_alloc_dataset.argtypes = [ct.c_int]
_lib.randomx_dataset_item_count.restype = ct.c_ulong
_lib.randomx_init_dataset.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_ulong, ct.c_ulong]
_lib.randomx_release_dataset.argtypes = [ct.c_void_p]
_fast: dict = {}                  # at most one entry: key -> (dataset, [one VM per thread])


def fast_vms(key: bytes, threads: int) -> list[int]:
    """The VMs of this process for the key, building the dataset first (takes a while, uses all the threads)."""
    if key not in _fast:
        for old_dataset, old_vms in _fast.values():            # the key changed: free the old dataset
            for vm in old_vms:
                _lib.randomx_destroy_vm(vm)
            _lib.randomx_release_dataset(old_dataset)
        _fast.clear()
        cache = _lib.randomx_alloc_cache(_FLAGS)
        dataset = _lib.randomx_alloc_dataset(_FLAGS | FLAG_FULL_MEM)
        if not cache or not dataset:                           # too little memory: the caller falls back to light mode
            if cache:
                _lib.randomx_release_cache(cache)
            if dataset:
                _lib.randomx_release_dataset(dataset)
            raise MemoryError("cannot allocate the RandomX dataset (needs about 2.3 GB)")
        _lib.randomx_init_cache(cache, key, len(key))
        items = _lib.randomx_dataset_item_count()
        step = -(-items // threads)
        ts = [threading.Thread(target=_lib.randomx_init_dataset, args=(dataset, cache, a, min(step, items - a)))
              for a in range(0, items, step)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        _lib.randomx_release_cache(cache)
        vms = [_lib.randomx_create_vm(_FLAGS | FLAG_FULL_MEM, None, dataset) for _ in range(threads)]
        if not all(vms):
            for vm in vms:
                if vm:
                    _lib.randomx_destroy_vm(vm)
            _lib.randomx_release_dataset(dataset)
            raise MemoryError("cannot create a RandomX VM for the dataset")
        _fast[key] = (dataset, vms)
    return _fast[key][1]


def fast_hash(vm: int, data: bytes) -> bytes:
    out = ct.create_string_buffer(32)
    _lib.randomx_calculate_hash(vm, data, len(data), out)
    return out.raw
