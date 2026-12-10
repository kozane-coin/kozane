"""Test-network bot: now and then sends a small random payment, and turns mining on and off.

Run with `python kozane.py node --net test --bot`. Never use it on main.
"""
from __future__ import annotations

import logging
import random
import threading
import time

from .chain import COIN, ValidationError

log = logging.getLogger("kozane")


def _recipients(node, blocks: int = 50) -> list[bytes]:
    """Addresses seen in the outputs of recent blocks, other than our own."""
    with node.lock:
        seen, block_id = set(), node.chain.tip
        for _ in range(blocks):
            if block_id is None:
                break
            for tx in node.chain.meta[block_id].txs:
                seen.update(a for a, _ in tx.outputs)
            block_id = node.chain.meta[block_id].parent
    seen.discard(node.key.address)
    return sorted(seen)


def step(node, rng: random.Random) -> str:
    """One random action. Returns what it did (for the log and the tests)."""
    if rng.random() < 0.3:                       # mining is on about a third of the time
        on = rng.random() < 0.35 if not node.mining else rng.random() < 0.5
        node.set_mining(on)
        return f"mining {'on' if on else 'off'}"
    with node.lock:
        balance = node.chain.balance(node.key.address)
    if balance < COIN:
        return "skip: balance below 1 coin"
    to = rng.choice(_recipients(node) or [node.key.address])
    amount = rng.randint(1, max(1, balance // 20))         # at most 5% of the balance
    try:
        tx = node.send(to, amount)
    except (ValueError, ValidationError) as e:   # e.g. coins still immature or already in the mempool
        return f"skip: {e}"
    return f"sent {amount / COIN:.8f} coins, tx {tx.txid.hex()[:16]}"


def start(node, min_wait: float = 20, max_wait: float = 120) -> threading.Thread:
    if node.net == "main":
        raise SystemExit("the bot is for test networks only")

    def loop():
        rng = random.Random()
        while node.running:
            time.sleep(rng.uniform(min_wait, max_wait))
            try:
                log.info("bot: %s", step(node, rng))
            except Exception:
                log.exception("bot step failed")
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
