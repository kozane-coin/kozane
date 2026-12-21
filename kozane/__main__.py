"""Command line.

  python -m kozane node [--net test] [--port 9333] [--peer HOST:PORT ...] [--datadir DIR] [--mine [--threads N] [--fast T]] [--bot]
  python -m kozane info    [--rpc 127.0.0.1:9333]
  python -m kozane balance [kz1...] [--rpc ...]
  python -m kozane send kz1... AMOUNT [--rpc ...]
  python -m kozane genesis    [--threads N]       search for the genesis nonce (launch day)
  python -m kozane checkpoint [--depth 100]       print a line to add to the checkpoints
  python -m kozane selftest                       check the native libraries (run after setup)
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from .chain import COIN

DEFAULT_PORT = {"main": 9333, "test": 19333, "regtest": 29333}
# Peers used when --peer is omitted (always-on seed nodes). Fill in before launch.
SEEDS = {"main": ['54.68.89.32:9333', '15.168.199.186:9333', '47.131.77.66:9333'], "test": ["54.68.89.32:19333", "15.168.199.186:19333", "47.131.77.66:19333"], "regtest": []}


def _call(rpc: str, path: str, body: dict | None = None, token: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"X-Kozane-Token": token} if token else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(f"http://{rpc}{path}", data=data, headers=headers),
                                    timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SystemExit("error: " + json.loads(e.read()).get("error", str(e)))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="kozane")
    ap.add_argument("command", choices=["node", "info", "balance", "send", "genesis", "checkpoint", "selftest"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--net", default="test", choices=list(DEFAULT_PORT))
    ap.add_argument("--port", type=int)
    ap.add_argument("--peer", action="append", default=[])
    ap.add_argument("--datadir")
    ap.add_argument("--mine", action="store_true")
    ap.add_argument("--threads", type=int, default=1, help="number of mining processes (~256 MB each)")
    ap.add_argument("--fast", type=int, default=int(os.environ.get("KOZANE_FAST_THREADS", "0")),
                    help="mine in fast mode with this many threads per process (~2.3 GB each, same hashes, several times faster)")
    ap.add_argument("--depth", type=int, default=100)
    ap.add_argument("--bot", action="store_true", help="test networks: random payments and mining")
    ap.add_argument("--encrypt", action="store_true", help="encrypt the wallet with a passphrase (always on main)")
    ap.add_argument("--rpc", help="node HOST:PORT (default: local node on the default port)")
    a = ap.parse_args(argv)
    rpc = a.rpc or f"127.0.0.1:{DEFAULT_PORT[a.net]}"

    if a.command == "node":
        from .node import Node
        from .wallet import WalletError
        datadir = a.datadir or f".kozane-{a.net}"
        try:
            node = Node(a.net, datadir, a.port or DEFAULT_PORT[a.net], a.peer or SEEDS[a.net],
                        passphrase=_passphrase(a, Path(datadir) / "node.wallet.json"))
        except WalletError as e:
            raise SystemExit(f"error: {e}")
        node.start(mining=a.mine, procs=a.threads, fast=a.fast)
        if a.bot:
            from .bot import start as start_bot
            start_bot(node)
        print(f"KOZANE {a.net} node started: port {node.port}, address {node.info()['address']}", flush=True)
        try:
            while True:
                time.sleep(30)
                i = node.info()
                print(f"height {i['height']}  mempool {i['mempool']}  peers {len(i['peers'])}  "
                      f"balance {node.balance(node.key.address) / COIN} coins", flush=True)
        except KeyboardInterrupt:
            node.stop()
    elif a.command == "info":
        print(json.dumps(_call(rpc, "/info"), indent=2, ensure_ascii=False))
    elif a.command == "balance":
        address = a.args[0] if a.args else _call(rpc, "/info")["address"]
        print(_call(rpc, f"/balance/{address}")["balance"] / COIN, "coins")
    elif a.command == "send":
        to, amount = a.args
        token_file = Path(a.datadir or f".kozane-{a.net}") / "rpc.token"   # written by the node at startup
        if not token_file.exists():
            raise SystemExit(f"error: {token_file} not found (start the node first, or pass --datadir)")
        r = _call(rpc, "/send", {"to": to, "amount": round(float(amount) * COIN)}, token_file.read_text().strip())
        print("sent. txid:", r["txid"])
    elif a.command == "selftest":
        _selftest()
    elif a.command == "genesis":
        _genesis(a.net, max(1, a.threads))
    elif a.command == "checkpoint":
        height = _call(rpc, "/info")["height"] - a.depth
        if height <= 0:
            raise SystemExit("the chain is still too short")
        block_id = _call(rpc, f"/ids?from={height}")[0]
        print(f'    ({height}, bytes.fromhex("{block_id}")),')


def _passphrase(a, path: Path) -> str | None:
    """From the KOZANE_PASSPHRASE environment variable or a prompt. None when not needed."""
    import getpass

    from .wallet import is_encrypted
    if os.environ.get("KOZANE_PASSPHRASE"):
        return os.environ["KOZANE_PASSPHRASE"]
    exists = path.exists()
    if not (a.net == "main" or a.encrypt or (exists and is_encrypted(path))):
        return None
    if exists and is_encrypted(path):
        return getpass.getpass("wallet passphrase: ")
    print("The wallet will be encrypted. If you forget the passphrase, your coins are lost.")
    while True:
        p = getpass.getpass("new passphrase (8+ characters): ")
        if len(p) >= 8 and p == getpass.getpass("repeat: "):
            return p
        print("Use 8+ characters and type the same passphrase twice.")


def _selftest() -> None:
    """RandomX must be built with the KOZANE salt, or this node would follow a different chain."""
    from . import randomx
    from .composite import CompositePrivateKey, verify
    got = randomx.hash(b"test key 000", b"This is a test").hex()
    if got != "26fafcfc7203a99253504756ee44bef7fc2c113d89440de4e9e14886de68f9c7":
        raise SystemExit(f"FAILED: RandomX is not built with the KOZANE salt (got {got[:16]}...)")
    k = CompositePrivateKey.generate()
    if not verify(k.address, k.public, k.sign(b"selftest"), b"selftest"):
        raise SystemExit("FAILED: composite signature")
    print("selftest OK: RandomX (KOZANE salt), Ed25519, RSA-3072, ML-DSA-65, SLH-DSA-192s")


def _genesis(net: str, procs: int) -> None:
    import multiprocessing

    from .chain import NETWORKS, Chain, block_template
    from .node import _search
    chain = Chain(NETWORKS[net])
    header, _, key = block_template(chain, None, when=chain.params.genesis_time, parent=None)
    prefix, start = header.serialize()[:-8], 0
    with multiprocessing.get_context("spawn").Pool(procs) as pool:
        while True:
            jobs = [(prefix, header.target, key, start + i * 100, 100) for i in range(procs)]
            hits = [n for n, _ in pool.starmap(_search, jobs) if n is not None]
            if hits:
                print(f"genesis_nonce={min(hits)}  (put it in NETWORKS[{net!r}] in kozane/chain.py)")
                return
            start += 100 * procs


if __name__ == "__main__":
    main()
