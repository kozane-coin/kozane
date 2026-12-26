"""Node: storage, mempool, simple P2P over HTTP, mining, wallet.

Deliberately simple (early-Linux style):
- HTTP. New blocks and transactions are POSTed to every known peer; every few seconds we check peers' tips and catch up,
  and fetch the waiting transactions we do not have (a node nobody can reach is never POSTed anything).
- Storage just appends blocks in arrival order to blocks.dat. Only an index (block id -> file position), headers and
  small transaction summaries stay in memory; full blocks are read back from the file when needed.
  On startup the file is re-read one block at a time and re-validated (signatures skipped).
- One lock per process. Mining uses one thread (or worker processes).
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import logging.handlers
import multiprocessing
import os
import queue
import random
import secrets
import socket
import struct
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, composite, wallet
from .chain import (NETWORKS, Block, Chain, Tx, ValidationError, block_template, build_tx,
                    mine, pow_hash)

# Seed nodes set this (environment KOZANE_APP_LATEST) so the desktop app can say "a new version is out".
APP_LATEST = os.environ.get("KOZANE_APP_LATEST", "")[:20]
MAX_BODY = 10_000_000
MIN_FEE_PER_BYTE = 1          # minimum mempool fee (node policy, not a consensus rule)
MAX_PEERS = 32
MAX_PEERS_PER_IP = 2          # stops one host from filling the peer list
IDS_PER_REQUEST = 500
BLOCKS_PER_REQUEST = 500       # blocks one /blocks answer carries ...
BLOCKS_BYTES_PER_REQUEST = 4_000_000   # ... or this many bytes, whichever comes first
MAX_CONNECTIONS = 128         # concurrent HTTP requests served
MAX_CONNECTIONS_PER_IP = 8    # so one host cannot hold every slot
HTTP_TIMEOUT = 10             # seconds without any data, for both serving and fetching
HTTP_DEADLINE = 30            # seconds for one whole request, however slowly the other side talks
SYNC_BUDGET = 120             # seconds one peer may keep the sync loop busy per round
PEERS_PER_RESPONSE = 4        # peers learned from one /info answer
MAX_PEER_FAILURES = 3         # consecutive failed syncs before a learned peer is dropped
PEER_BAN = 3600               # seconds a dropped peer is not re-learned from other nodes' lists
RELAY_WORKERS = 8             # threads sending blocks and transactions out
RELAY_QUEUE = 256             # pending sends; more are dropped
POOL_IDS_PER_REQUEST = 1000   # waiting transactions one /mempool answer lists
TXS_PER_SYNC = 50             # waiting transactions fetched from one peer per round
NO_POOL_RETRY = 600           # seconds before a peer without /mempool (an older version) is asked again
BACKFILL_BLOCKS = 50          # how far back we walk when a peer does not know the parent of a block we send
FAST_START_WAIT = 300         # seconds to wait for the first fast-mode answer (building the table is slow) before giving up on it

log = logging.getLogger("kozane")
# Expected trouble caused by other nodes (bad data, timeouts) is a warning; anything else is an error.
EXPECTED = (ValidationError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError)


class _Counter(logging.Handler):
    """Counts warnings and errors so that /info (and the monitor) can see them."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.warnings = self.errors = 0

    def emit(self, record):
        if record.levelno >= logging.ERROR:
            self.errors += 1
        else:
            self.warnings += 1


class FileBlocks:
    """Full blocks on disk (blocks.dat: 4-byte length + block, appended). Acts like the dict Chain expects.

    Memory holds only block id -> (offset, length) and a few recently used blocks.
    """
    CACHE = 64

    def __init__(self, path: Path):
        self.path = path
        self.index: dict[bytes, tuple[int, int]] = {}
        self._cache: OrderedDict[bytes, Block] = OrderedDict()
        self._lock = threading.Lock()
        self._loading: tuple[int, int] | None = None      # set while replaying the file: do not append again
        self.path.touch(exist_ok=True)
        self._end = self.path.stat().st_size

    def records(self):
        """(offset, length, raw) for each complete record. Cuts off a torn last record so appends stay readable."""
        pos = 0
        with open(self.path, "rb") as f:
            while True:
                head = f.read(4)
                if len(head) < 4:
                    break
                (n,) = struct.unpack(">I", head)
                raw = f.read(n)
                if len(raw) < n:
                    break                       # half-written last record
                yield pos + 4, n, raw
                pos += 4 + n
        if pos != self._end:
            with open(self.path, "r+b") as f:
                f.truncate(pos)
            self._end = pos

    def count(self) -> int:
        """How many complete records the file holds (reads only the lengths)."""
        n, pos, size = 0, 0, self.path.stat().st_size
        with open(self.path, "rb") as f:
            while pos + 4 <= size:
                f.seek(pos)
                (length,) = struct.unpack(">I", f.read(4))
                if pos + 4 + length > size:
                    break
                n, pos = n + 1, pos + 4 + length
        return n

    def __setitem__(self, block_id: bytes, block: Block) -> None:
        with self._lock:
            if self._loading:
                self.index[block_id], self._loading = self._loading, None
            else:
                raw = block.serialize()
                with open(self.path, "ab") as f:
                    f.write(struct.pack(">I", len(raw)) + raw)
                self.index[block_id] = (self._end + 4, len(raw))
                self._end += 4 + len(raw)
            self._remember(block_id, block)

    def _remember(self, block_id: bytes, block: Block) -> None:
        self._cache[block_id] = block
        self._cache.move_to_end(block_id)
        while len(self._cache) > self.CACHE:
            self._cache.popitem(last=False)

    def __getitem__(self, block_id: bytes) -> Block:
        with self._lock:
            block = self._cache.get(block_id)
            if block is not None:
                self._cache.move_to_end(block_id)
                return block
            offset, n = self.index[block_id]            # KeyError for unknown ids, as a dict would
            with open(self.path, "rb") as f:
                f.seek(offset)
                block = Block.parse(f.read(n))
            self._remember(block_id, block)
            return block

    def get(self, block_id: bytes, default=None):
        try:
            return self[block_id]
        except KeyError:
            return default

    def __contains__(self, block_id) -> bool:
        return block_id in self.index

    def __iter__(self):
        return iter(list(self.index))

    def __len__(self) -> int:
        return len(self.index)


def _rss_mb() -> int:
    try:
        with open("/proc/self/statm") as f:                 # Linux: current resident memory
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 2 ** 20
    except (OSError, ValueError):
        pass
    if os.name == "nt":                                      # Windows: working set of this process
        import ctypes
        import ctypes.wintypes as wt

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD)] + [(n, ctypes.c_size_t) for n in (
                "peak_ws", "ws", "qpp", "qp", "qpnp", "qnp", "pagefile", "peak_pagefile")]
        c = Counters(cb=ctypes.sizeof(Counters))
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wt.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(Counters), wt.DWORD]
        ok = k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return c.ws // 2 ** 20 if ok else 0
    else:
        import resource                                      # elsewhere: peak resident memory
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak // 2 ** 20 if peak > 2 ** 24 else peak // 1024
MAX_MEMPOOL_BYTES = 32_000_000
BLOCK_FILL = 100_000          # bytes kept free in mined blocks (header, coinbase)


def _search(prefix: bytes, target: int, key: bytes, start: int, count: int):
    """Runs in a mining worker process. The nonce is the last 8 bytes of the header."""
    from . import randomx
    h = b""
    for nonce in range(start, start + count):
        h = randomx.hash(key, prefix + struct.pack(">Q", nonce))
        if int.from_bytes(h, "big") <= target:
            return nonce, h.hex()
    return None, h.hex()


def _search_fast(prefix: bytes, target: int, key: bytes, start: int, threads: int, seconds: float = 1.0):
    """Runs in a mining worker process, fast mode: its threads share one 2 GB dataset and hash for about
    `seconds`. The hash values are the same as in light mode; only the way they are computed differs.
    Returns (nonce or None, last hash, hashes done)."""
    from . import randomx
    vms = randomx.fast_vms(key, threads)                  # the first call builds the dataset
    found, done, last = [], [0] * threads, [b""] * threads
    end = time.time() + seconds

    def run(i: int) -> None:
        nonce, h = start + (i << 32), b""
        while not found and (done[i] & 15 or time.time() < end):
            h = randomx.fast_hash(vms[i], prefix + struct.pack(">Q", nonce))
            done[i] += 1
            if int.from_bytes(h, "big") <= target:
                found.append(nonce)
            nonce += 1
        last[i] = h

    ts = [threading.Thread(target=run, args=(i,)) for i in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return (found[0] if found else None), last[0].hex(), sum(done)


def _kill_later(get_sock) -> threading.Timer:
    """Shut the socket down after HTTP_DEADLINE seconds. The socket timeout only limits each single
    read, so a peer sending one byte every few seconds would otherwise hold us forever."""
    def kill():
        timer.fired = True
        try:
            get_sock().shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
    timer = threading.Timer(HTTP_DEADLINE, kill)
    timer.daemon, timer.fired = True, False
    timer.start()
    return timer


def _get(peer: str, path: str, my_port: int | None = None, body: bytes | None = None) -> bytes:
    """One HTTP request to a peer (POST if body is given). Redirects are not followed,
    the answer is at most MAX_BODY bytes and the whole exchange at most HTTP_DEADLINE seconds."""
    conn = http.client.HTTPConnection(peer, timeout=HTTP_TIMEOUT)
    conn.connect()
    sock = conn.sock            # keep it: http.client forgets the socket once the answer starts
    timer = _kill_later(lambda: sock)
    try:
        conn.request("GET" if body is None else "POST", path, body=body,
                     headers={"X-Kozane-Port": str(my_port)} if my_port else {})
        r = conn.getresponse()
        if r.status != 200:
            raise ValueError("unexpected HTTP status")
        data = r.read(MAX_BODY + 1)
    finally:
        timer.cancel()
        conn.close()
    if timer.fired:
        raise TimeoutError("peer too slow")          # never use a half-received answer
    if len(data) > MAX_BODY:
        raise ValueError("response too large")
    return data


class _Server(ThreadingHTTPServer):
    """ThreadingHTTPServer with a cap on concurrent requests."""
    daemon_threads = True

    def __init__(self, *args):
        super().__init__(*args)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._per_ip: dict[str, int] = {}
        self._ip_lock = threading.Lock()

    def process_request(self, request, client_address):
        ip = client_address[0]
        with self._ip_lock:
            ok = self._per_ip.get(ip, 0) < MAX_CONNECTIONS_PER_IP and self._slots.acquire(blocking=False)
            if ok:
                self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
        if not ok:
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        timer = _kill_later(lambda: request)           # absolute time limit for serving one request
        try:
            super().process_request_thread(request, client_address)
        finally:
            timer.cancel()
            ip = client_address[0]
            with self._ip_lock:
                self._per_ip[ip] -= 1
                if not self._per_ip[ip]:
                    del self._per_ip[ip]
            self._slots.release()


class Node:
    def __init__(self, net: str = "regtest", datadir: str | Path = ".kozane", port: int = 0,
                 peers=(), host: str = "0.0.0.0", passphrase: str | None = None, announce: bool = True,
                 on_load=None):
        self.net, self.params = net, NETWORKS[net]
        self._on_load = on_load                      # called with 0.0-1.0 while blocks.dat is read (for a progress bar)
        # announce=False (home connection): never tell peers our port, so our address is not passed around
        self.announce = announce
        self.hashes = 0                              # hashes tried by our miner (for the hashrate display)
        self.fast = 0                                # fast mode: threads per mining process (0 = light mode)
        self.fast_error = ""                         # why fast mode could not start, if it could not
        self.last_hash = ""                          # the latest one (shown by the desktop app)
        self.before_launch = False                   # mining is on but the network has not started yet
        self.dir = Path(datadir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.chain = Chain(self.params, store=FileBlocks(self.dir / "blocks.dat"))
        self.lock = threading.RLock()
        self.mempool: dict[bytes, Tx] = {}
        self.peers: set[str] = set(peers)        # peers given by the operator are trusted as is
        self._fixed = frozenset(self.peers)          # never dropped
        self._peer_lock = threading.Lock()           # guards peers and _fails
        self._fails: dict[str, int] = {}
        self._good: set[str] = set()                 # peers whose last sync worked: the only ones we tell others
        self._dropped: dict[str, float] = {}         # peer -> time it may be learned again
        self._syncing: set[str] = set()
        self.best_height = 0                         # the highest chain a peer has told us about (for a progress bar)
        self._no_pool: dict[str, float] = {}         # peer without /mempool -> time to ask it again
        self._bad_txs: dict[tuple[str, bytes], bytes] = {}   # (peer, txid) we refused -> our tip at that time
        self._relay_pool = ThreadPoolExecutor(RELAY_WORKERS)
        self._relay_slots = threading.BoundedSemaphore(RELAY_QUEUE)
        os.chmod(self.dir, 0o700)
        self.key = self._load_wallet(passphrase)
        # Secret required by /send, so a web page in a local browser cannot spend.
        self.token = secrets.token_hex(16)
        self.counter = _Counter()
        self._logfile = logging.handlers.RotatingFileHandler(self.dir / "node.log", maxBytes=5_000_000,
                                                             backupCount=3)
        self._logfile.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(self._logfile)
        log.addHandler(self.counter)
        log.setLevel(logging.INFO)
        log.info("KOZANE %s starting (%s)", __version__, net)
        wallet.write_private(self.dir / "rpc.token", self.token)
        self._load_blocks()
        self.running = True
        self.mining = False
        self._miner: threading.Thread | None = None
        self.server = _Server((host, port), _handler(self))
        self.port = self.server.server_address[1]

    # ----- storage -----
    def _load_wallet(self, passphrase: str | None) -> composite.CompositePrivateKey:
        path = self.dir / "node.wallet.json"
        if path.exists():
            return wallet.load(path, passphrase)
        key = composite.CompositePrivateKey.generate()
        wallet.save(path, key, passphrase)
        return key

    def _load_blocks(self) -> None:
        store = self.chain.blocks
        # For the progress bar: blocks at or below the newest checkpoint cost almost nothing (no RandomX hash),
        # the ones above it cost a hash each, so they are weighed 1 to 100.
        total = store.count() if self._on_load else 0
        cheap = max((c[0] for c in self.params.checkpoints), default=-1) + 1
        work = lambda i: min(i, cheap) + 100 * max(0, i - cheap)   # noqa: E731
        for i, (offset, n, raw) in enumerate(store.records()):      # one block at a time: the file is never all in memory
            if self._on_load and i % 16 == 0:
                self._on_load(work(i) / max(1, work(total)))
            block = Block.parse(raw)
            if block.header.id in store:
                continue
            store._loading = (offset, n)
            try:
                self.chain.add_block(block, verify=False)
            except ValidationError as e:
                # A checkpoint added in a later release can refuse a block this file already holds: a side
                # branch at the checkpoint's height was fine when it arrived and is not part of the chain the
                # checkpoint pins. Dropping it (and, with it, anything built on it) is the point of the
                # checkpoint, so skip the record and read on instead of failing to start.
                log.warning("blocks.dat: block at offset %d was not accepted (%s)", offset, e)
            finally:
                store._loading = None
        if self.chain.tip is None:              # genesis is deterministic, so every node builds it
            p = self.params
            self._accept(mine(self.chain, None, when=p.genesis_time, parent=None, nonce=p.genesis_nonce))

    def _accept(self, block: Block) -> bool:
        """Call with the lock held. Stores the block and returns True if it is new."""
        if block.header.id in self.chain.blocks:
            return False
        self.chain.add_block(block)             # Chain stores it, which appends it to blocks.dat
        self._refresh_mempool()
        return True

    # ----- mempool -----
    def _pool_utxo(self, skip: bytes | None = None) -> dict:
        utxo, height = dict(self.chain.utxo), self.chain.height + 1
        for txid, tx in self.mempool.items():
            if txid != skip:
                self.chain._check_tx(tx, utxo, height, verify=False)
        return utxo

    def _refresh_mempool(self) -> None:
        """Drop transactions that were mined or became invalid."""
        old, self.mempool = self.mempool, {}
        utxo, height = dict(self.chain.utxo), self.chain.height + 1
        for txid, tx in old.items():
            try:
                self.chain._check_tx(tx, utxo, height, verify=False)
                self.mempool[txid] = tx
            except ValidationError:
                pass

    def submit_tx(self, tx: Tx) -> bool:
        with self.lock:
            if tx.txid in self.mempool:
                return False
            if sum(len(t.full()) for t in self.mempool.values()) + len(tx.full()) > MAX_MEMPOOL_BYTES:
                raise ValidationError("mempool full")
            fee = self.chain._check_tx(tx, self._pool_utxo(), self.chain.height + 1)
            if fee < MIN_FEE_PER_BYTE * len(tx.full()):
                raise ValidationError("fee too low")
            self.mempool[tx.txid] = tx
        self._relay("/tx", tx.full())
        return True

    def submit_block(self, block: Block, origin: str | None = None, relay: bool = True) -> bool:
        return self.take_block(block, origin, relay)["new"]

    def take_block(self, block: Block, origin: str | None = None, relay: bool = True) -> dict:
        """submit_block, but the answer also names the parent we are missing, if any. A sender that
        cannot be reached from here (a home machine) pushes that parent itself, so its branch travels."""
        with self.lock:
            prev = block.header.prev
            if prev != bytes(len(prev)) and prev not in self.chain.blocks:
                unknown_parent = True
            else:
                unknown_parent = False
                if not self._accept(block):
                    return {"new": False}
                log.info("block %d %s from %s", self.chain.meta[block.header.id].height,
                         block.header.id.hex()[:16], origin or "self/sync")
        if unknown_parent:                      # we are missing blocks: catch up from the sender
            if origin in self.peers and origin not in self._syncing:     # no thread per unknown block
                threading.Thread(target=self.sync, args=(origin,), daemon=True).start()
            return {"new": False, "need": prev.hex()}
        if relay:
            self._relay_block(block)
        return {"new": True}

    # ----- networking -----
    def _relay(self, path: str, body: bytes) -> None:
        """Send to every peer through a fixed pool of threads. If too much is waiting, drop it:
        peers that miss something catch up through sync."""
        def send(peer):
            try:
                _get(peer, path, self.port if self.announce else None, body)
            except Exception:
                pass
            finally:
                self._relay_slots.release()
        for peer in list(self.peers):
            if self._relay_slots.acquire(blocking=False):
                try:
                    self._relay_pool.submit(send, peer)
                except RuntimeError:               # pool already shut down
                    self._relay_slots.release()

    def _relay_block(self, block: Block) -> None:
        """Push a block to every peer, each in its own task (see _relay)."""
        def send(peer):
            try:
                self._push_block(peer, block)
            except Exception:
                pass
            finally:
                self._relay_slots.release()
        for peer in list(self.peers):
            if self._relay_slots.acquire(blocking=False):
                try:
                    self._relay_pool.submit(send, peer)
                except RuntimeError:               # pool already shut down
                    self._relay_slots.release()

    def _push_block(self, peer: str, block: Block) -> None:
        """Send one block. While the peer answers that it does not know the parent, walk back through
        our own chain and send that parent instead; once one lands, push the children forward again.
        We follow "need" only when it names the parent of what we just sent, so a peer cannot steer
        us anywhere but back along our own chain, at most BACKFILL_BLOCKS steps."""
        port = self.port if self.announce else None
        later: list[Block] = []                    # sent too early, newest first
        for _ in range(BACKFILL_BLOCKS):
            answer = json.loads(_get(peer, "/block", port, block.serialize()))
            if answer.get("need") != block.header.prev.hex():    # taken, already known, or an older version
                break
            parent = self.chain.blocks.get(block.header.prev)       # FileBlocks guards itself: no node lock
            if parent is None:                     # we are missing it too: nothing more we can do
                return
            later.append(block)
            block = parent
        else:
            return                                 # the gap is deeper than we walk: do not send a run it cannot use
        for b in reversed(later):
            _get(peer, "/block", port, b.serialize())

    def info(self) -> dict:
        with self._peer_lock:
            told = sorted(self._good & self.peers)
        with self.lock:
            return {"net": self.net, "version": __version__, "height": self.chain.height,
                    "tip": self.chain.tip.hex(), "tip_time": self.chain.meta[self.chain.tip].header.time,
                    "mempool": len(self.mempool), "peers": told,
                    "address": composite.format_address(self.key.address), "mining": self.mining,
                    "rss_mb": _rss_mb(), "warnings": self.counter.warnings, "errors": self.counter.errors,
                    **({"app_latest": APP_LATEST} if APP_LATEST else {})}

    def pool_ids(self) -> list[str]:
        """Ids of the waiting transactions, oldest first (what /mempool answers)."""
        with self.lock:
            return [txid.hex() for txid in list(self.mempool)[:POOL_IDS_PER_REQUEST]]

    def main_ids(self, start: int) -> list[str]:
        with self.lock:
            ids, block_id = [], self.chain.tip
            while block_id is not None and self.chain.meta[block_id].height >= start:
                ids.append(block_id)
                block_id = self.chain.meta[block_id].parent
            return [b.hex() for b in reversed(ids)][:IDS_PER_REQUEST]

    def main_blocks(self, start: int) -> bytes:
        """The blocks of our best chain from height `start`, as length-prefixed records (as in blocks.dat).
        A whole chain is only a couple of megabytes, so a node catching up spends its time on round trips,
        not on bandwidth: one answer here replaces hundreds of /block requests."""
        with self.lock:
            ids, block_id = [], self.chain.tip
            while block_id is not None and self.chain.meta[block_id].height >= start:
                ids.append(block_id)
                block_id = self.chain.meta[block_id].parent
            out, size = [], 0
            for block_id in list(reversed(ids))[:BLOCKS_PER_REQUEST]:
                raw = self.chain.blocks[block_id].serialize()
                if out and size + len(raw) + 4 > BLOCKS_BYTES_PER_REQUEST:
                    break
                out.append(struct.pack(">I", len(raw)) + raw)
                size += len(raw) + 4
            return b"".join(out)

    def sync(self, peer: str) -> None:
        """Fetch the blocks of the peer's best chain that we do not have."""
        with self.lock:
            if peer in self._syncing:              # at most one sync per peer at a time
                return
            self._syncing.add(peer)
        try:
            self._sync(peer)
            failed = False
        except EXPECTED as e:                      # a hostile peer must never kill the sync loop
            log.warning("sync with %s failed: %r", peer, e)
            failed = True
        except Exception:
            log.exception("sync with %s failed unexpectedly", peer)
            failed = True
        finally:
            self._syncing.discard(peer)
        with self._peer_lock:                      # drop learned peers that keep failing
            self._fails[peer] = self._fails.get(peer, 0) + 1 if failed else 0
            (self._good.discard if failed else self._good.add)(peer)
            if self._fails[peer] >= MAX_PEER_FAILURES and peer not in self._fixed:
                self.peers.discard(peer)
                self._dropped[peer] = time.monotonic() + PEER_BAN
            if peer not in self.peers:
                self._fails.pop(peer, None)
                self._good.discard(peer)

    def _sync(self, peer: str) -> None:
        deadline = time.monotonic() + SYNC_BUDGET
        info = json.loads(_get(peer, "/info", self.port if self.announce else None))
        if info["net"] != self.net:
            if peer not in self._fixed:
                with self._peer_lock:
                    self.peers.discard(peer)
            return
        with self._peer_lock:                      # it answered: reachable from now, not only after a long catch-up
            if peer in self.peers:
                self._good.add(peer)
        if isinstance(info.get("height"), int):
            self.best_height = max(self.best_height, info["height"])   # only for showing progress, never for any decision
        learned = [p for p in info["peers"] if isinstance(p, str)]
        for p in random.sample(learned, min(len(learned), PEERS_PER_RESPONSE)):
            self.add_peer(p)
        self._sync_blocks(peer, info, deadline)
        self._sync_txs(peer, info, deadline)

    def _sync_blocks(self, peer: str, info: dict, deadline: float) -> None:
        while True:
            if time.monotonic() > deadline:        # let the other peers have their turn; we continue next round
                return
            with self.lock:
                known = bytes.fromhex(info["tip"]) in self.chain.blocks
                ours = self.chain.height
            if known:
                return
            back = 16                       # walk back until a common ancestor is found
            while True:
                start = max(0, ours - back)
                ids = [bytes.fromhex(x) for x in json.loads(_get(peer, f"/ids?from={start}"))]
                if start == 0 or (ids and ids[0] in self.chain.blocks):
                    break
                back *= 4
            # Walk forward from there, page by page, to the end of the peer's chain. A whole page of blocks
            # we already have is not the end: the peer's branch may leave ours further up. (Stopping there
            # left a node stuck for good when the branches parted between two steps of the walk back.)
            added = 0
            while True:
                # Many to fetch (a node catching up): ask for them all at once, from the first one we miss.
                # One or two (the usual case, a new block): a single /block request is cheaper than a page.
                missing = [b for b in ids if b not in self.chain.blocks]
                have = self._fetch_blocks(peer, start + ids.index(missing[0]), missing) if len(missing) > 4 else {}
                for block_id in ids:
                    if block_id not in self.chain.blocks:
                        block = have.get(block_id) or Block.parse(_get(peer, f"/block/{block_id.hex()}"))
                        if block.header.id != block_id:
                            return
                        added += self.submit_block(block, relay=False)
                if len(ids) < IDS_PER_REQUEST or start > info["height"] or time.monotonic() > deadline:
                    break
                start += len(ids)
                ids = [bytes.fromhex(x) for x in json.loads(_get(peer, f"/ids?from={start}"))]
            if not added:                      # no progress: stop instead of looping forever
                return
            info = json.loads(_get(peer, "/info"))
            with self.lock:
                if bytes.fromhex(info["tip"]) in self.chain.blocks:
                    return
            if info["height"] <= ours:
                return

    def _fetch_blocks(self, peer: str, start: int, ids: list[bytes]) -> dict:
        """One request for a whole page of blocks instead of one request per block, which is what made
        catching up slow (the chain is small; the round trips were not). A peer that does not know the
        request (an older version) answers 404, and we fall back to fetching them one at a time.
        Nothing here is trusted: only blocks whose id the walk forward asked for are kept, and each one
        still goes through submit_block, exactly as a singly fetched one does."""
        wanted, out, pos = set(ids), {}, 0
        try:
            data = _get(peer, f"/blocks?from={start}")
        except EXPECTED:
            return {}
        while pos + 4 <= len(data):
            (n,) = struct.unpack(">I", data[pos:pos + 4])
            pos += 4
            if n > MAX_BODY or pos + n > len(data):
                break                                  # truncated or nonsense: use what we got
            try:
                block = Block.parse(data[pos:pos + n])
                if block.header.id in wanted:
                    out[block.header.id] = block
            except EXPECTED:
                pass
            pos += n
        return out

    def _sync_txs(self, peer: str, info: dict, deadline: float) -> None:
        """Fetch the waiting transactions the peer has and we do not. Transactions are pushed only to
        peers whose address is known, so a node on a home connection would never see one (and would mine
        empty blocks) unless it asks. Each one goes through submit_tx, exactly like a pushed one."""
        if not info.get("mempool") or self._no_pool.get(peer, 0) > time.monotonic():
            return
        with self.lock:
            if bytes.fromhex(info["tip"]) != self.chain.tip:     # another tip: its transactions may not fit ours
                return
        try:
            listed = json.loads(_get(peer, "/mempool"))
        except ValueError:                         # an older version: no /mempool (HTTP 404)
            self._no_pool[peer] = time.monotonic() + NO_POOL_RETRY
            return
        if not isinstance(listed, list):
            raise ValueError("bad /mempool answer")
        fetched = 0
        for item in listed[:POOL_IDS_PER_REQUEST]:
            if fetched >= TXS_PER_SYNC or time.monotonic() > deadline:
                return
            txid = bytes.fromhex(item)
            with self.lock:
                tip = self.chain.tip
                if txid in self.mempool or self._bad_txs.get((peer, txid)) == tip:
                    continue
            fetched += 1
            try:
                tx = Tx.parse(_get(peer, f"/tx/{txid.hex()}"))
                if tx.txid != txid:
                    raise ValidationError("not the transaction asked for")
                self.submit_tx(tx)
            except OSError:                        # the connection, not the transaction
                raise
            except Exception as e:                 # refused (or gone meanwhile): not again from this peer on this tip
                if len(self._bad_txs) >= 4096:
                    self._bad_txs.clear()
                self._bad_txs[(peer, txid)] = tip
                log.info("transaction %s from %s not taken: %r", txid.hex()[:16], peer, e)

    def add_peer(self, peer, announced: bool = False) -> None:
        """Remember a peer learned from the network. Only public IPv4 HOST:PORT,
        at most MAX_PEERS_PER_IP per address. regtest allows local addresses.
        A peer we dropped is not re-learned from other nodes' lists for PEER_BAN seconds, but one that
        contacts us itself (announced) is alive, so it may come back at once."""
        if not isinstance(peer, str):
            return
        host, _, port = peer.rpartition(":")
        try:
            ip, port = ipaddress.ip_address(host), int(port)
        except ValueError:
            return
        if ip.version != 4 or not 0 < port < 65536 or f"{ip}:{port}" == f"127.0.0.1:{self.port}":
            return
        if self.net != "regtest" and not ip.is_global:
            return
        with self._peer_lock:                      # check and add as one step
            key = f"{ip}:{port}"
            if not announced and self._dropped.get(key, 0) > time.monotonic():
                return
            self._dropped.pop(key, None)
            if len(self.peers) >= MAX_PEERS:
                return
            if self.net != "regtest" and \
                    sum(1 for p in self.peers if p.rpartition(":")[0] == str(ip)) >= MAX_PEERS_PER_IP:
                return
            self.peers.add(f"{ip}:{port}")

    def _sync_loop(self) -> None:
        interval = 1 if self.net == "regtest" else 5
        while self.running:
            for peer in list(self.peers):
                self.sync(peer)
            time.sleep(interval)

    def _select_txs(self) -> list:
        """Mempool transactions that fit in one block. Shared by both miners."""
        txs, size, skipped = [], 0, set()
        for txid, tx in self.mempool.items():
            n = len(tx.full())
            # Skip, do not stop, on one that does not fit. Everything that spends a skipped
            # transaction is skipped too, or the block would be invalid.
            if size + n > self.params.max_block_bytes - BLOCK_FILL or any(i[0] in skipped for i in tx.inputs):
                skipped.add(txid)
            else:
                txs.append(tx)
                size += n
        return txs

    def _template(self, address: bytes, last: int = 0):
        """Call with the lock held. Block template from the mempool. Should the selection ever be
        invalid, drop only the invalid transactions and mine an empty block this round.
        The time is now, but never at or below the median of the last 11 blocks (the consensus minimum).
        So right after a genesis set in the future, honest miners use the earliest valid time too."""
        past = sorted(h.time for h in self.chain._ancestors(self.chain.tip, 11))
        when = max(int(time.time()), last + 1, past[len(past) // 2] + 1)
        try:
            return block_template(self.chain, address, self._select_txs(), when=when)
        except ValidationError:
            log.exception("invalid transaction selection; mining an empty block")
            self._refresh_mempool()
            return block_template(self.chain, address, [], when=when)

    def _too_early(self, header) -> bool:
        """Before launch the earliest valid block time is still too far ahead: wait instead of hashing."""
        self.before_launch = header.time > time.time() + self.params.max_future_drift
        if not self.before_launch:
            return False
        time.sleep(1)
        return True

    def _mined(self, block: Block) -> None:
        """Submit our own block. If it is somehow invalid, keep mining."""
        try:
            self.submit_block(block)
        except ValidationError:
            log.exception("our own block was rejected")
            with self.lock:
                self._refresh_mempool()

    # ----- mining -----
    def _mine_loop(self) -> None:
        address = self.key.address
        while self.running and self.mining:
            with self.lock:
                tip = self.chain.tip
                last = self.chain.meta[tip].header.time
                header, all_txs, key = self._template(address, last)
            if self._too_early(header):
                continue
            header = replace(header, nonce=random.getrandbits(48))
            for _ in range(50):                 # check now and then whether the tip changed
                self.hashes += 1
                value = pow_hash(header.serialize(), key)
                self.last_hash = f"{value:064x}"
                if value <= header.target:
                    self._mined(Block(header, all_txs))
                    break
                header = replace(header, nonce=header.nonce + 1)
                if self.chain.tip != tip or not (self.running and self.mining):
                    break

    # ----- wallet -----
    def send(self, to_address: bytes, amount: int) -> Tx:
        with self.lock:
            spent = {o for t in self.mempool.values() for o in t.inputs}
            utxo = {o: v for o, v in self.chain.utxo.items() if o not in spent}
            draft = build_tx(self.chain, [self.key], to_address, amount, 0, utxo=utxo)
            fee = MIN_FEE_PER_BYTE * len(draft.full()) + 1000
            tx = build_tx(self.chain, [self.key], to_address, amount, fee, utxo=utxo)
        self.submit_tx(tx)
        return tx

    def wallet_summary(self) -> dict:
        """Our coins: spendable now, immature mining rewards, and coins still waiting in the mempool."""
        with self.lock:
            me, next_height = self.key.address, self.chain.height + 1
            spendable = immature = 0
            for address, amount, born, coinbase in self.chain.utxo.values():
                if address != me:
                    continue
                if coinbase and next_height - born < self.params.coinbase_maturity:
                    immature += amount
                else:
                    spendable += amount
            spent = {o for t in self.mempool.values() for o in t.inputs}
            pending_out = sum(self.chain.utxo[o][1] for o in spent if o in self.chain.utxo and self.chain.utxo[o][0] == me)
            pending_in = sum(a for t in self.mempool.values() for addr, a in t.outputs if addr == me)
            return {"spendable": spendable, "immature": immature, "pending_out": pending_out, "pending_in": pending_in}

    def history(self, limit: int = 100) -> list[dict]:
        """The newest `limit` events (see all_events)."""
        return self.all_events()[:limit]

    def all_events(self) -> list[dict]:
        """Our payments, receipts and mining rewards on the main chain (newest first), then the mempool.
        Walks the whole chain, but only the small in-memory summaries (no disk reads)."""
        me = self.key.address
        with self.lock:
            ids, block_id = [], self.chain.tip
            while block_id is not None:
                ids.append(block_id)
                block_id = self.chain.meta[block_id].parent
            height = self.chain.height
            blocks = [self.chain.meta[i] for i in reversed(ids)]
            pool = list(self.mempool.values())
        owner: dict = {}                       # (txid, index) -> (address, amount)
        events = []

        def event(tx, h, when):
            ins = [owner.get(o, (None, 0)) for o in tx.inputs]
            mine_in = sum(a for addr, a in ins if addr == me)
            mine_out = sum(a for addr, a in tx.outputs if addr == me)
            if tx.is_coinbase:
                if mine_out:
                    events.append({"kind": "mined", "amount": mine_out, "peer": "", "height": h, "time": when,
                                   "txid": tx.txid.hex()})
            elif mine_in:
                others = [addr for addr, a in tx.outputs if addr != me]
                fee = mine_in - sum(a for _, a in tx.outputs) if all(addr == me for addr, _ in ins) else 0
                events.append({"kind": "out", "amount": -(mine_in - mine_out), "fee": fee,
                               "peer": composite.format_address(others[0]) if others else "",
                               "height": h, "time": when, "txid": tx.txid.hex()})
            elif mine_out:
                sender = next((addr for addr, _ in ins if addr), None)
                events.append({"kind": "in", "amount": mine_out, "peer": composite.format_address(sender) if sender else "",
                               "height": h, "time": when, "txid": tx.txid.hex()})
            for i, out in enumerate(tx.outputs):
                owner[(tx.txid, i)] = out

        for m in blocks:
            for tx in m.txs:
                event(tx, m.height, m.header.time)
        for tx in pool:
            event(tx, None, None)
        for e in events:
            e["confirmations"] = 0 if e["height"] is None else height - e["height"] + 1
        return events[::-1]

    def wallet_events(self, limit: int = 100) -> dict:
        """The newest `limit` events, plus totals counted over the whole chain (not just those events)."""
        events = self.all_events()
        mined = [e for e in events if e["kind"] == "mined"]
        return {"events": events[:limit], "found": len(mined), "mined_total": sum(e["amount"] for e in mined)}

    def recent_blocks(self, n: int = 40) -> list[dict]:
        """The last n blocks of the main chain, oldest first."""
        with self.lock:
            out, block_id = [], self.chain.tip
            while block_id is not None and len(out) < n:
                m = self.chain.meta[block_id]
                cb = m.txs[0].outputs
                out.append({"height": m.height, "id": block_id.hex(), "time": m.header.time,
                            "txs": len(m.txs), "mine": bool(cb) and cb[0][0] == self.key.address})
                block_id = m.parent
            return out[::-1]

    def balance(self, address: bytes) -> int:
        with self.lock:
            return self.chain.balance(address)

    # ----- start and stop -----
    def _mine_loop_procs(self, n: int) -> None:
        """Mine with n processes. Each process has its own RandomX instance."""
        address = self.key.address
        with multiprocessing.get_context("spawn").Pool(n) as pool:
            while self.running and self.mining:
                with self.lock:
                    tip = self.chain.tip
                    last = self.chain.meta[tip].header.time
                    header, all_txs, key = self._template(address, last)
                if self._too_early(header):
                    continue
                prefix = header.serialize()[:-8]
                base = random.getrandbits(48)
                jobs = [(prefix, header.target, key, base + i * 60, 60) for i in range(n)]   # about one second of work each
                results = pool.starmap(_search, jobs)
                self.hashes += 60 * n
                self.last_hash = results[-1][1]
                for nonce, _ in results:
                    if nonce is not None and self.chain.tip == tip:
                        self._mined(Block(replace(header, nonce=nonce), all_txs))
                        break

    def _mine_loop_fast(self, n: int, threads: int) -> None:
        """Fast mode. n processes, each with `threads` threads sharing one 2 GB RandomX dataset, and no waiting:
        a process is given its next piece of work as soon as it hands the last one in. The hash values are the
        same as in light mode. If the dataset does not fit, fall back to light mode instead of stopping.
        Light mode (_mine_loop and _mine_loop_procs) is deliberately left untouched, so switching back to it
        is a return to exactly the arrangement that was running before."""
        address = self.key.address
        self.fast, self.fast_error = threads, ""
        noted = [time.time(), self.hashes]
        quiet = time.time()                             # when we last heard from a mining process
        done: queue.SimpleQueue = queue.SimpleQueue()
        with multiprocessing.get_context("spawn").Pool(n) as pool:
            job, made, base, out = None, 0.0, 0, 0          # job = (tip, header, txs, prefix, key); out = pieces handed out
            while self.running and self.mining:
                if job is None or self.chain.tip != job[0] or time.time() - made >= 1:   # new tip, or a fresh time once a second
                    with self.lock:
                        tip = self.chain.tip
                        last = self.chain.meta[tip].header.time
                        header, all_txs, key = self._template(address, last)
                    if self._too_early(header):
                        continue
                    job, made = (tip, header, all_txs, header.serialize()[:-8], key), time.time()
                    base = random.getrandbits(48)
                while out < n:
                    pool.apply_async(_search_fast, (job[3], job[1].target, job[4], base, threads),
                                     callback=lambda r, j=job: done.put((j, r)),
                                     error_callback=lambda e: done.put((None, e)))
                    base, out = base + (1 << 40), out + 1
                try:
                    j, r = done.get(timeout=1)
                except queue.Empty:
                    if time.time() - quiet < FAST_START_WAIT:
                        continue
                    j, r = None, TimeoutError(f"no answer from the mining process in {FAST_START_WAIT} seconds")
                out -= 1
                quiet = time.time()
                if j is None:
                    self.fast_error = str(r) or r.__class__.__name__
                    log.warning("fast mining could not start (%s); mining in light mode instead", self.fast_error)
                    self.fast = 0
                    pool.terminate()
                    break                                     # out of the pool, then on in light mode below
                self.hashes += r[2]
                self.last_hash = r[1]
                if time.time() - noted[0] >= 120:             # a speed line in the log every two minutes
                    log.info("mining at %.0f H/s", (self.hashes - noted[1]) / (time.time() - noted[0]))
                    noted = [time.time(), self.hashes]
                if r[0] is not None and self.chain.tip == j[0]:
                    self._mined(Block(replace(j[1], nonce=r[0]), j[2]))
                    job = None
        self.fast = 0
        if self.fast_error and self.running and self.mining:   # the table did not fit: carry on the old way
            return self._mine_loop() if n <= 1 else self._mine_loop_procs(n)

    def start(self, mining: bool = False, procs: int = 1, fast: int = 0) -> "Node":
        self._serving = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self._sync_loop, daemon=True).start()
        if mining:
            self.set_mining(True, procs, fast)
        return self

    def set_mining(self, on: bool, procs: int = 1, fast: int = 0) -> None:
        """Start or stop mining while the node runs. A stopping miner finishes its current round.
        fast > 0 asks for fast mode with that many threads per process (about 2.3 GB of memory);
        it is never remembered anywhere, so a restart always comes back in light mode."""
        self.mining = on
        if not on:
            self.fast = 0
        if on and not (self._miner and self._miner.is_alive()):
            if fast > 0:
                target, args = self._mine_loop_fast, (max(1, procs), fast)
            else:
                target, args = (self._mine_loop, ()) if procs <= 1 else (self._mine_loop_procs, (procs,))
            self._miner = threading.Thread(target=target, args=args, daemon=True)
            self._miner.start()

    def stop(self) -> None:
        self.running = False
        self.mining = False
        log.removeHandler(self.counter)
        log.removeHandler(self._logfile)
        self._logfile.close()
        self._relay_pool.shutdown(wait=False, cancel_futures=True)
        if getattr(self, "_serving", False):          # shutdown() would block forever if never started
            self.server.shutdown()
        self.server.server_close()


def _handler(node: Node):
    class Handler(BaseHTTPRequestHandler):
        timeout = HTTP_TIMEOUT                       # slow senders are cut off

        def log_message(self, *args):
            pass

        def _reply(self, code: int, body: bytes | dict | list, ctype: str = "application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _learn_peer(self) -> str | None:
            port = self.headers.get("X-Kozane-Port")
            if port and port.isdigit():
                peer = f"{self.client_address[0]}:{int(port)}"
                node.add_peer(peer, announced=True)
                return peer
            return None

        def do_GET(self):
            self._learn_peer()
            path, _, query = self.path.partition("?")
            try:
                if path == "/info":
                    return self._reply(200, node.info())
                if path == "/ids":
                    return self._reply(200, node.main_ids(int(query.removeprefix("from="))))
                if path == "/blocks":
                    return self._reply(200, node.main_blocks(int(query.removeprefix("from="))),
                                       "application/octet-stream")
                if path == "/mempool":
                    return self._reply(200, node.pool_ids())
                if path.startswith("/tx/"):
                    tx = node.mempool.get(bytes.fromhex(path[4:]))
                    if tx:
                        return self._reply(200, tx.full(), "application/octet-stream")
                if path.startswith("/block/"):
                    block = node.chain.blocks.get(bytes.fromhex(path[7:]))
                    if block:
                        return self._reply(200, block.serialize(), "application/octet-stream")
                if path.startswith("/balance/"):
                    address = composite.parse_address(path[9:])
                    return self._reply(200, {"balance": node.balance(address)})
            except ValueError as e:
                return self._reply(400, {"error": str(e)})
            self._reply(404, {"error": "not found"})

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:                # negative lengths used to read forever
                return self._reply(413, {"error": "bad length"})
            body = self.rfile.read(n)
            origin = self._learn_peer()
            try:
                if self.path == "/block":
                    return self._reply(200, node.take_block(Block.parse(body), origin))
                if self.path == "/tx":
                    return self._reply(200, {"new": node.submit_tx(Tx.parse(body))})
                if self.path == "/send":            # wallet: this machine only, and only with the token
                    if self.client_address[0] != "127.0.0.1" or not secrets.compare_digest(
                            self.headers.get("X-Kozane-Token", ""), node.token):
                        return self._reply(403, {"error": "forbidden"})
                    req = json.loads(body)
                    tx = node.send(composite.parse_address(req["to"]), int(req["amount"]))
                    return self._reply(200, {"txid": tx.txid.hex()})
            except EXPECTED as e:                   # bad input must never crash a request
                log.warning("rejected POST %s from %s: %r", self.path, self.client_address[0], e)
                return self._reply(400, {"error": str(e)})
            except Exception as e:
                log.exception("POST %s from %s failed", self.path, self.client_address[0])
                return self._reply(400, {"error": str(e)})
            self._reply(404, {"error": "not found"})

    return Handler
