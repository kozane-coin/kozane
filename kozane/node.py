"""Node: storage, mempool, simple P2P over HTTP, mining, wallet.

Deliberately simple (early-Linux style):
- HTTP. New blocks and transactions are POSTed to every known peer; every few seconds we check peers' tips and catch up.
- Storage just appends blocks in arrival order. On startup they are re-read and re-validated (signatures skipped).
- One lock per process. Mining uses one thread (or worker processes).
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import multiprocessing
import os
import random
import secrets
import socket
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import composite, wallet
from .chain import (NETWORKS, Block, Chain, Tx, ValidationError, block_template, build_tx,
                    mine, pow_hash)

MAX_BODY = 10_000_000
MIN_FEE_PER_BYTE = 1          # minimum mempool fee (node policy, not a consensus rule)
MAX_PEERS = 32
MAX_PEERS_PER_IP = 2          # stops one host from filling the peer list
IDS_PER_REQUEST = 500
MAX_CONNECTIONS = 128         # concurrent HTTP requests served
MAX_CONNECTIONS_PER_IP = 8    # so one host cannot hold every slot
HTTP_TIMEOUT = 10             # seconds without any data, for both serving and fetching
HTTP_DEADLINE = 30            # seconds for one whole request, however slowly the other side talks
SYNC_BUDGET = 120             # seconds one peer may keep the sync loop busy per round
PEERS_PER_RESPONSE = 4        # peers learned from one /info answer
MAX_PEER_FAILURES = 3         # consecutive failed syncs before a learned peer is dropped
RELAY_WORKERS = 8             # threads sending blocks and transactions out
RELAY_QUEUE = 256             # pending sends; more are dropped
MAX_MEMPOOL_BYTES = 32_000_000
BLOCK_FILL = 100_000          # bytes kept free in mined blocks (header, coinbase)


def _search(prefix: bytes, target: int, key: bytes, start: int, count: int):
    """Runs in a mining worker process. The nonce is the last 8 bytes of the header."""
    from . import randomx
    for nonce in range(start, start + count):
        if int.from_bytes(randomx.hash(key, prefix + struct.pack(">Q", nonce)), "big") <= target:
            return nonce
    return None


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
                 peers=(), host: str = "0.0.0.0", passphrase: str | None = None):
        self.net, self.params = net, NETWORKS[net]
        self.chain = Chain(self.params)
        self.lock = threading.RLock()
        self.mempool: dict[bytes, Tx] = {}
        self.peers: set[str] = set(peers)        # peers given by the operator are trusted as is
        self._fixed = frozenset(self.peers)          # never dropped
        self._peer_lock = threading.Lock()           # guards peers and _fails
        self._fails: dict[str, int] = {}
        self._syncing: set[str] = set()
        self._relay_pool = ThreadPoolExecutor(RELAY_WORKERS)
        self._relay_slots = threading.BoundedSemaphore(RELAY_QUEUE)
        self.dir = Path(datadir)
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.key = self._load_wallet(passphrase)
        # Secret required by /send, so a web page in a local browser cannot spend.
        self.token = secrets.token_hex(16)
        wallet.write_private(self.dir / "rpc.token", self.token)
        self._load_blocks()
        self.running = True
        self.mining = False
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
        path = self.dir / "blocks.dat"
        if path.exists():
            data = path.read_bytes()
            pos = 0
            while pos + 4 <= len(data):
                (n,) = struct.unpack(">I", data[pos:pos + 4])
                if pos + 4 + n > len(data):
                    break                       # drop a half-written last record
                self.chain.add_block(Block.parse(data[pos + 4:pos + 4 + n]), verify=False)
                pos += 4 + n
            if pos != len(data):                  # cut off a torn last record so later appends stay readable
                with open(path, "r+b") as f:
                    f.truncate(pos)
        if self.chain.tip is None:              # genesis is deterministic, so every node builds it
            p = self.params
            self._accept(mine(self.chain, None, when=p.genesis_time, parent=None, nonce=p.genesis_nonce))

    def _accept(self, block: Block) -> bool:
        """Call with the lock held. Stores the block and returns True if it is new."""
        if block.header.id in self.chain.blocks:
            return False
        self.chain.add_block(block)
        raw = block.serialize()
        with open(self.dir / "blocks.dat", "ab") as f:
            f.write(struct.pack(">I", len(raw)) + raw)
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
        with self.lock:
            prev = block.header.prev
            if prev != bytes(len(prev)) and prev not in self.chain.blocks:
                unknown_parent = True
            else:
                unknown_parent = False
                if not self._accept(block):
                    return False
        if unknown_parent:                      # we are missing blocks: catch up from the sender
            if origin in self.peers and origin not in self._syncing:     # no thread per unknown block
                threading.Thread(target=self.sync, args=(origin,), daemon=True).start()
            return False
        if relay:
            self._relay("/block", block.serialize())
        return True

    # ----- networking -----
    def _relay(self, path: str, body: bytes) -> None:
        """Send to every peer through a fixed pool of threads. If too much is waiting, drop it:
        peers that miss something catch up through sync."""
        def send(peer):
            try:
                _get(peer, path, self.port, body)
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

    def info(self) -> dict:
        with self.lock:
            return {"net": self.net, "height": self.chain.height, "tip": self.chain.tip.hex(),
                    "mempool": len(self.mempool), "peers": sorted(self.peers),
                    "address": composite.format_address(self.key.address)}

    def main_ids(self, start: int) -> list[str]:
        with self.lock:
            ids, block_id = [], self.chain.tip
            while block_id is not None and self.chain.meta[block_id].height >= start:
                ids.append(block_id)
                block_id = self.chain.meta[block_id].parent
            return [b.hex() for b in reversed(ids)][:IDS_PER_REQUEST]

    def sync(self, peer: str) -> None:
        """Fetch the blocks of the peer's best chain that we do not have."""
        with self.lock:
            if peer in self._syncing:              # at most one sync per peer at a time
                return
            self._syncing.add(peer)
        try:
            self._sync(peer)
            failed = False
        except Exception:                          # a hostile peer must never kill the sync loop
            failed = True
        finally:
            self._syncing.discard(peer)
        with self._peer_lock:                      # drop learned peers that keep failing
            self._fails[peer] = self._fails.get(peer, 0) + 1 if failed else 0
            if self._fails[peer] >= MAX_PEER_FAILURES and peer not in self._fixed:
                self.peers.discard(peer)
            if peer not in self.peers:
                self._fails.pop(peer, None)

    def _sync(self, peer: str) -> None:
        deadline = time.monotonic() + SYNC_BUDGET
        info = json.loads(_get(peer, "/info", self.port))
        if info["net"] != self.net:
            if peer not in self._fixed:
                with self._peer_lock:
                    self.peers.discard(peer)
            return
        learned = [p for p in info["peers"] if isinstance(p, str)]
        for p in random.sample(learned, min(len(learned), PEERS_PER_RESPONSE)):
            self.add_peer(p)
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
            added = 0
            for block_id in ids:
                if block_id not in self.chain.blocks:
                    block = Block.parse(_get(peer, f"/block/{block_id.hex()}"))
                    if block.header.id != block_id:
                        return
                    added += self.submit_block(block, relay=False)
            if not added:                      # no progress: stop instead of looping forever
                return
            if len(ids) < IDS_PER_REQUEST:
                info = json.loads(_get(peer, "/info"))
                with self.lock:
                    if bytes.fromhex(info["tip"]) in self.chain.blocks:
                        return
                if info["height"] <= ours:
                    return

    def add_peer(self, peer) -> None:
        """Remember a peer learned from the network. Only public IPv4 HOST:PORT,
        at most MAX_PEERS_PER_IP per address. regtest allows local addresses."""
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

    def _template(self, address: bytes, last: int):
        """Call with the lock held. Block template from the mempool. Should the selection ever be
        invalid, drop only the invalid transactions and mine an empty block this round."""
        when = max(int(time.time()), last + 1)
        try:
            return block_template(self.chain, address, self._select_txs(), when=when)
        except ValidationError:
            self._refresh_mempool()
            return block_template(self.chain, address, [], when=when)

    def _mined(self, block: Block) -> None:
        """Submit our own block. If it is somehow invalid, keep mining."""
        try:
            self.submit_block(block)
        except ValidationError:
            with self.lock:
                self._refresh_mempool()

    # ----- mining -----
    def _mine_loop(self) -> None:
        address = self.key.address
        while self.running and self.mining:
            with self.lock:
                tip = self.chain.tip
                last = self.chain.blocks[tip].header.time
                header, all_txs, key = self._template(address, last)
            header = replace(header, nonce=random.getrandbits(48))
            for _ in range(50):                 # check now and then whether the tip changed
                if pow_hash(header.serialize(), key) <= header.target:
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
                    last = self.chain.blocks[tip].header.time
                    header, all_txs, key = self._template(address, last)
                prefix = header.serialize()[:-8]
                base = random.getrandbits(48)
                jobs = [(prefix, header.target, key, base + i * 60, 60) for i in range(n)]   # about one second of work each
                for nonce in pool.starmap(_search, jobs):
                    if nonce is not None and self.chain.tip == tip:
                        self._mined(Block(replace(header, nonce=nonce), all_txs))
                        break

    def start(self, mining: bool = False, procs: int = 1) -> "Node":
        self._serving = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self._sync_loop, daemon=True).start()
        if mining:
            self.mining = True
            target, args = (self._mine_loop, ()) if procs <= 1 else (self._mine_loop_procs, (procs,))
            threading.Thread(target=target, args=args, daemon=True).start()
        return self

    def stop(self) -> None:
        self.running = False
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
                node.add_peer(peer)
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
                    return self._reply(200, {"new": node.submit_block(Block.parse(body), origin)})
                if self.path == "/tx":
                    return self._reply(200, {"new": node.submit_tx(Tx.parse(body))})
                if self.path == "/send":            # wallet: this machine only, and only with the token
                    if self.client_address[0] != "127.0.0.1" or not secrets.compare_digest(
                            self.headers.get("X-Kozane-Token", ""), node.token):
                        return self._reply(403, {"error": "forbidden"})
                    req = json.loads(body)
                    tx = node.send(composite.parse_address(req["to"]), int(req["amount"]))
                    return self._reply(200, {"txid": tx.txid.hex()})
            except Exception as e:                  # bad input must never crash a request
                return self._reply(400, {"error": str(e)})
            self._reply(404, {"error": "not found"})

    return Handler
