"""Run three local nodes: sync, payments, restart, and rejection of bad data."""
import time
import urllib.error
import urllib.request

import pytest

from kozane.chain import COIN, mine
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
        a.set_mining(False)
        b.set_mining(False)
        time.sleep(3)                                            # let the last mined blocks propagate
        # Two tips with equal work stay apart until the next block (as in Bitcoin), so mine one more.
        with a.lock:
            last = a.chain.blocks[a.chain.tip].header.time
            block = mine(a.chain, a.key.address, when=max(int(time.time()), last + 1))
        a.submit_block(block)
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


def _mine_on(node, n, parent="tip", tag=b""):
    """Mine n blocks on node (regtest), each 60 s after its parent. Returns their ids."""
    ids = []
    for i in range(n):
        with node.lock:
            p = node.chain.tip if parent == "tip" else parent
            when = node.chain.meta[p].header.time + 60
            block = mine(node.chain, node.key.address, when=when, parent=p, message=tag + bytes([i]))
        assert node.submit_block(block, relay=False)
        parent = block.header.id if parent != "tip" else "tip"
        ids.append(block.header.id)
    return ids


def test_blocks_live_on_disk_not_in_memory(tmp_path, monkeypatch):
    import kozane.node as node_mod
    monkeypatch.setattr(node_mod.FileBlocks, "CACHE", 8)
    a = Node("regtest", tmp_path / "a", host="127.0.0.1")
    try:
        ids = _mine_on(a, 30)
        store = a.chain.blocks
        assert isinstance(store, node_mod.FileBlocks) and len(store) == 31
        assert len(store._cache) <= 8                    # only a few full blocks are held
        old = store[ids[0]]                              # read back from the file
        assert old.header.id == ids[0] and old.serialize() == store.get(ids[0]).serialize()
        assert store.get(b"\x00" * 64) is None and b"\x00" * 64 not in store
        hist = a.history()
        assert len(hist) == 30 and all(e["kind"] == "mined" for e in hist)
        recent = a.recent_blocks(5)
        assert [r["height"] for r in recent] == [26, 27, 28, 29, 30] and all(r["mine"] for r in recent)
        tip, utxo = a.chain.tip, dict(a.chain.utxo)
    finally:
        a.server.server_close()
    again = Node("regtest", tmp_path / "a", host="127.0.0.1")    # restart: same state from the file alone
    try:
        assert again.chain.tip == tip and again.chain.utxo == utxo and len(again.chain.blocks) == 31
        assert again.chain.blocks[ids[3]].header.id == ids[3]
        assert (tmp_path / "a" / "blocks.dat").stat().st_size == again.chain.blocks._end
        assert again.history() == hist
    finally:
        again.server.server_close()


def test_fork_switch_with_blocks_on_disk(tmp_path):
    """A longer side branch wins (its UTXO is rebuilt from blocks on disk) and survives a restart."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1")
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    try:
        _mine_on(a, 3, tag=b"a")
        side = _mine_on(b, 5, tag=b"b")
        for block_id in side:
            a.submit_block(b.chain.blocks[block_id], relay=False)
        assert a.chain.tip == b.chain.tip == side[-1]
        assert a.chain.utxo == b.chain.utxo
        assert a.balance(a.key.address) == 0              # a's own 3 blocks are off the main chain now
        tip = a.chain.tip
    finally:
        a.server.server_close()
        b.server.server_close()
    again = Node("regtest", tmp_path / "a", host="127.0.0.1")
    try:
        assert again.chain.tip == tip and len(again.chain.blocks) == 9      # genesis + 3 + 5
    finally:
        again.server.server_close()


@pytest.mark.parametrize("own", [30, 100])
def test_sync_crosses_a_fork_between_two_steps_back(tmp_path, monkeypatch, own):
    """The peer's branch leaves ours deeper than one step of the walk back, but above the page the next
    step fetches: that page holds only blocks we have. Sync must go on to the next page, not give up.
    (Pages of 5 instead of 500, so 30 and 100 blocks stand for the real 257-524 and deeper ranges.)"""
    import kozane.node as node_mod
    monkeypatch.setattr(node_mod, "IDS_PER_REQUEST", 5)
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    try:
        for block_id in _mine_on(a, 70, tag=b"c"):                 # 70 blocks both have
            b.submit_block(a.chain.blocks[block_id], relay=False)
        _mine_on(b, own, tag=b"b")                                 # b's own branch
        _mine_on(a, own + 5, tag=b"a")                             # a's branch is longer
        assert b.chain.tip != a.chain.tip
        b.sync(f"127.0.0.1:{a.port}")
        assert b.chain.tip == a.chain.tip
        assert b.chain.utxo == a.chain.utxo
    finally:
        a.stop()
        b.server.server_close()


def test_node_nobody_can_reach_fetches_waiting_transactions(tmp_path):
    """A node on a home connection does not announce itself, so no one pushes transactions to it.
    It asks for them while syncing, and the blocks it mines carry them."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"], announce=False).start()
    try:
        _mine_on(a, 4)
        assert wait(lambda: b.chain.tip == a.chain.tip)
        tx = a.send(b.key.address, 7 * COIN)
        assert not a.peers                                         # a cannot push: it does not know b
        assert wait(lambda: tx.txid in b.mempool)
        b.set_mining(True)                                         # only b mines, so b's block confirms it
        assert wait(lambda: tx.txid not in a.mempool and a.balance(b.key.address) >= 7 * COIN)
        b.set_mining(False)
        holder = next(x for x in a.chain.blocks if any(t.txid == tx.txid for t in a.chain.blocks[x].txs))
        assert a.chain.blocks[holder].txs[0].outputs[0][0] == b.key.address
    finally:
        a.stop()
        b.stop()


def test_fetched_transactions_are_checked(tmp_path):
    """What a peer lists in /mempool is not trusted: a transaction with a broken signature, one below the
    minimum fee and one that is not the transaction asked for are all refused. A good one is taken."""
    from dataclasses import replace

    from kozane.chain import build_tx
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    peer = f"127.0.0.1:{a.port}"
    try:
        for block_id in _mine_on(a, 8):
            b.submit_block(a.chain.blocks[block_id], relay=False)
        good = a.send(b.key.address, COIN)
        coins = [o for o, v in a.chain.utxo.items() if o not in good.inputs and v[0] == a.key.address]
        one = lambda i, fee: build_tx(a.chain, [a.key], b.key.address, COIN, fee,
                                      utxo={coins[i]: a.chain.utxo[coins[i]]})
        signed = one(0, 100_000)
        pub, sig = signed.witnesses[0]
        forged = replace(signed, witnesses=((pub, sig[:-1] + bytes([sig[-1] ^ 1])),))
        cheap = one(1, 0)
        other = one(2, 100_000)
        with a.lock:                                               # past a's own checks, straight into its list
            a.mempool[forged.txid] = forged
            a.mempool[cheap.txid] = cheap
            a.mempool[b"\x07" * 64] = other                        # listed under an id that is not its own
        b.sync(peer)
        assert set(b.mempool) == {good.txid}
        assert b._fails.get(peer, 0) == 0                          # the peer is not dropped for it
        assert {t for p, t in b._bad_txs} == {forged.txid, cheap.txid, b"\x07" * 64}
        b._bad_txs.clear()
        with a.lock:                                               # the same payment with its real signature
            a.mempool[signed.txid] = signed
        b.sync(peer)
        assert signed.txid in b.mempool                            # the earlier forgery did not block it
    finally:
        a.stop()
        b.server.server_close()


def test_peer_without_mempool_is_left_alone(tmp_path, monkeypatch):
    """An older node answers 404 to /mempool. That is not a failed sync, and it is not asked every round."""
    import kozane.node as node_mod
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    peer = f"127.0.0.1:{a.port}"
    asked, real = [], node_mod._get

    def old_version(p, path, *rest):
        asked.append(path)
        if path == "/mempool":
            raise ValueError("unexpected HTTP status")
        return real(p, path, *rest)
    try:
        for block_id in _mine_on(a, 4):
            b.submit_block(a.chain.blocks[block_id], relay=False)
        a.send(b.key.address, COIN)
        monkeypatch.setattr(node_mod, "_get", old_version)
        b.sync(peer)
        b.sync(peer)
        assert asked.count("/mempool") == 1 and not b.mempool
        assert b._fails.get(peer, 0) == 0
    finally:
        a.stop()
        b.server.server_close()
