"""Run three local nodes: sync, payments, restart, and rejection of bad data."""
import time
import urllib.error
import urllib.request

import pytest

from kozane.chain import COIN
from kozane.node import Node


def wait(cond, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_three_nodes(tmp_path):
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"]).start()
    c = Node("regtest", tmp_path / "c", host="127.0.0.1", peers=[f"127.0.0.1:{b.port}"]).start()
    nodes = (a, b, c)
    try:
        # wait until mined coins are spendable and all nodes share the same tip
        assert wait(lambda: a.balance(a.key.address) >= 100 * COIN)
        assert wait(lambda: len({n.chain.tip for n in nodes}) == 1)
        assert f"127.0.0.1:{c.port}" in b.peers              # c announced itself, so b remembers it

        # pay from a to c; it gets mined and reaches everyone
        a.send(c.key.address, 7 * COIN)
        assert wait(lambda: all(n.balance(c.key.address) == 7 * COIN for n in nodes))

        # bad blocks and transactions get HTTP 400
        for path, body in (("/block", b"garbage"), ("/tx", b"\x00" * 10)):
            req = urllib.request.Request(f"http://127.0.0.1:{b.port}{path}", data=body)
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=10)
            assert e.value.code == 400
    finally:
        for n in nodes:
            n.stop()

    # after a restart the saved blocks restore the same state
    again = Node("regtest", tmp_path / "c", host="127.0.0.1")
    try:
        assert again.chain.tip == c.chain.tip
        assert again.balance(c.key.address) == 7 * COIN
        assert again.key.address == c.key.address
    finally:
        again.server.server_close()


def test_competing_miners_converge(tmp_path):
    """Two miners fork the chain, but converge on one branch once mining stops."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start(mining=True)
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"]).start(mining=True)
    try:
        assert wait(lambda: min(a.chain.height, b.chain.height) >= 20)
        a.mining = b.mining = False
        assert wait(lambda: a.chain.tip == b.chain.tip, timeout=60)
        miners = {a.chain.blocks[x].txs[0].outputs[0][0] for x in a.chain.blocks if a.chain.meta[x].height}
        assert miners == {a.key.address, b.key.address}         # blocks from both miners are included
    finally:
        a.stop()
        b.stop()


def test_low_fee_rejected(tmp_path):
    from kozane.chain import ValidationError, build_tx, mine
    n = Node("regtest", tmp_path / "n", host="127.0.0.1")
    try:
        for _ in range(4):
            last = n.chain.blocks[n.chain.tip].header.time
            n._accept(mine(n.chain, n.key.address, when=last + 10))
        tx = build_tx(n.chain, [n.key], n.key.address, COIN, 0)
        with pytest.raises(ValidationError, match="fee"):
            n.submit_tx(tx)
    finally:
        n.server.server_close()
