"""Run three local nodes: sync, payments, restart, and rejection of bad data."""
import json
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from kozane import node as node_mod
from kozane.chain import COIN, Block, mine
from kozane.node import Node


ROOT = Path(__file__).resolve().parent.parent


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


def test_a_branch_from_a_home_node_reaches_a_peer_that_knows_none_of_it(tmp_path):
    """FIXES 25: a node nobody can reach pushes the parents a peer is missing, so its branch travels."""
    home = Node("regtest", tmp_path / "home", host="127.0.0.1", announce=False).start(mining=True)
    assert wait(lambda: home.chain.height >= 5)
    home.set_mining(False)
    server = Node("regtest", tmp_path / "server", host="127.0.0.1").start()
    try:
        assert server.chain.height == 0                        # it knows nothing but the genesis
        peer = f"127.0.0.1:{server.port}"
        with home._peer_lock:
            home.peers.add(peer)
        with home.lock:
            tip = home.chain.blocks[home.chain.tip]
        home._push_block(peer, tip)                            # only the tip is offered
        assert server.chain.tip == home.chain.tip              # yet the whole branch arrived
        assert server.chain.height == home.chain.height
    finally:
        for n in (home, server):
            n.stop()


def test_a_peer_cannot_steer_the_backfill_off_our_own_chain(tmp_path, monkeypatch):
    """A "need" that is not the parent of what we just sent is not followed, however often it is sent."""
    home = Node("regtest", tmp_path / "home", host="127.0.0.1", announce=False).start(mining=True)
    try:
        assert wait(lambda: home.chain.height >= 3)
        home.set_mining(False)
        sent = []

        def fake_get(peer, path, my_port=None, body=None):
            sent.append(body)
            return json.dumps({"new": False, "need": "ff" * 64}).encode()   # a parent we never sent

        monkeypatch.setattr(node_mod, "_get", fake_get)
        with home.lock:
            tip = home.chain.blocks[home.chain.tip]
        home._push_block("10.0.0.1:1", tip)
        assert len(sent) == 1                                  # one try, then we stop
    finally:
        home.stop()


def test_the_backfill_does_not_walk_further_back_than_the_limit(tmp_path, monkeypatch):
    """A peer that is behind by more than BACKFILL_BLOCKS is not sent a long run it cannot use."""
    monkeypatch.setattr(node_mod, "BACKFILL_BLOCKS", 3)
    home = Node("regtest", tmp_path / "home", host="127.0.0.1", announce=False).start(mining=True)
    try:
        assert wait(lambda: home.chain.height >= 8)
        home.set_mining(False)
        sent = []

        def fake_get(peer, path, my_port=None, body=None):
            sent.append(body)
            parent = Block.parse(body).header.prev.hex()
            return json.dumps({"new": False, "need": parent}).encode()      # never satisfied

        monkeypatch.setattr(node_mod, "_get", fake_get)
        with home.lock:
            tip = home.chain.blocks[home.chain.tip]
        home._push_block("10.0.0.1:1", tip)
        assert len(sent) == 3                                  # the limit, and nothing is pushed forward after it
    finally:
        home.stop()


def test_an_older_peer_that_does_not_report_the_missing_parent_is_asked_once(tmp_path, monkeypatch):
    """1.0.3 and earlier answer {"new": false}: we must not keep walking back against them."""
    home = Node("regtest", tmp_path / "home", host="127.0.0.1", announce=False).start(mining=True)
    try:
        assert wait(lambda: home.chain.height >= 3)
        home.set_mining(False)
        sent = []

        def fake_get(peer, path, my_port=None, body=None):
            sent.append(body)
            return json.dumps({"new": False}).encode()

        monkeypatch.setattr(node_mod, "_get", fake_get)
        with home.lock:
            tip = home.chain.blocks[home.chain.tip]
        home._push_block("10.0.0.1:1", tip)
        assert len(sent) == 1
    finally:
        home.stop()


def test_a_longer_branch_pushed_from_a_home_node_takes_over(tmp_path):
    """The case of 2026-12-16: the home node's branch is the heavier one. Once it can be delivered,
    the peer walks back to the fork and switches to it."""
    server = Node("regtest", tmp_path / "server", host="127.0.0.1").start()
    home = Node("regtest", tmp_path / "home", host="127.0.0.1", announce=False)
    try:
        for block_id in _mine_on(server, 5, tag=b"s"):
            assert home.submit_block(server.chain.blocks[block_id], relay=False)
        assert home.chain.tip == server.chain.tip                  # a common start
        _mine_on(server, 3, tag=b"x")                              # the server goes its own way
        _mine_on(home, 6, tag=b"h")                                # the home node mines a longer branch, alone
        assert home.chain.tip != server.chain.tip
        assert home.chain.height > server.chain.height
        peer = f"127.0.0.1:{server.port}"
        with home._peer_lock:
            home.peers.add(peer)
        with home.lock:
            tip = home.chain.blocks[home.chain.tip]
        home._push_block(peer, tip)
        assert server.chain.tip == home.chain.tip                  # it switched to the heavier branch
        assert server.chain.utxo == home.chain.utxo
    finally:
        server.stop()
        home.server.server_close()


def test_fast_mode_gives_the_same_hashes_as_light_mode():
    """Fast mode only changes how a hash is computed, never its value: the chain cannot tell the two apart."""
    from kozane import randomx
    key, data = b"\x07" * 32, b"the same hash in both modes"
    try:
        vms = randomx.fast_vms(key, 2)
    except MemoryError:
        pytest.skip("not enough memory for the 2 GB dataset")
    assert randomx.fast_hash(vms[0], data) == randomx.hash(key, data)
    assert randomx.fast_hash(vms[1], data) == randomx.hash(key, data)


def test_fast_mode_mines_blocks_another_node_accepts(tmp_path):
    """A block found in fast mode passes every check on a node running in light mode."""
    from kozane import randomx
    try:
        randomx.fast_vms(b"\x07" * 32, 1)
    except MemoryError:
        pytest.skip("not enough memory for the 2 GB dataset")
    a = Node("regtest", tmp_path / "a", host="127.0.0.1")
    b = Node("regtest", tmp_path / "b", host="127.0.0.1", peers=[f"127.0.0.1:{a.port}"]).start()
    a.start()
    try:
        a.set_mining(True, 1, fast=2)                      # one process, two threads, one shared dataset
        assert wait(lambda: a.chain.height >= 2, timeout=300)
        assert a.fast == 2 and not a.fast_error
        assert wait(lambda: b.chain.tip == a.chain.tip, timeout=120)    # the light-mode node took them
        a.set_mining(False)
        assert a.fast == 0
    finally:
        for n in (a, b):
            n.stop()


@pytest.mark.skipif(not hasattr(__import__("os"), "fork"), reason="needs POSIX address-space limits")
def test_fast_mode_falls_back_to_light_when_the_table_does_not_fit(tmp_path):
    """Too little memory must not stop mining: it carries on in light mode and says why.
    Run in a child with the address space capped below the 2 GB table, so the mining process
    (which is spawned and would not see a patched function) really fails to allocate it."""
    import subprocess
    import sys
    script = f"""
import resource, sys, time
resource.setrlimit(resource.RLIMIT_AS, (1_500_000_000, 1_500_000_000))   # less than the 2 GB table
sys.path.insert(0, {str(ROOT)!r})
from kozane.node import Node
a = Node("regtest", {str(tmp_path / "a")!r}, host="127.0.0.1").start()
a.set_mining(True, 1, fast=2)
for _ in range(600):
    if a.fast_error and a.chain.height >= 1:
        break
    time.sleep(0.2)
print("ERROR:", a.fast_error, "| FAST:", a.fast, "| HEIGHT:", a.chain.height, "| MINING:", a.mining)
a.stop()
"""
    r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300)
    out = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-400:]
    assert "ERROR:" in out, out
    assert "| FAST: 0 " in out, out                     # it stopped asking for fast mode
    assert "| MINING: True" in out, out                 # but it is still mining
    assert "HEIGHT: 0" not in out, out                  # in light mode, and finding blocks


def test_light_mode_is_not_touched_by_the_fast_option(tmp_path):
    """Without fast, mining takes exactly the arrangement it took before: the way back is the known-good one."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    try:
        a.set_mining(True, 1)
        assert a.fast == 0 and not a.fast_error
        assert a._miner.name and a._miner.is_alive()
        assert wait(lambda: a.chain.height >= 1)
        a.set_mining(False)
    finally:
        a.stop()


def _watch_requests(monkeypatch):
    """Record every path a node asks a peer for, and keep the real request."""
    asked, real = [], node_mod._get
    monkeypatch.setattr(node_mod, "_get", lambda peer, path, *rest: (asked.append(path), real(peer, path, *rest))[1])
    return asked


def test_catching_up_fetches_blocks_a_page_at_a_time(tmp_path, monkeypatch):
    """Catching up used to cost one HTTP request per block, which is what made a fresh install slow:
    the chain is only a couple of megabytes, but the round trips took minutes. A page of blocks now
    comes in a single request, so the whole catch-up takes fewer requests than it has blocks."""
    monkeypatch.setattr(node_mod, "IDS_PER_REQUEST", 10)           # pages of 10 stand for the real 500
    monkeypatch.setattr(node_mod, "BLOCKS_PER_REQUEST", 10)
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    asked = _watch_requests(monkeypatch)
    try:
        _mine_on(a, 40)
        b.sync(f"127.0.0.1:{a.port}")
        assert b.chain.tip == a.chain.tip
        assert b.chain.utxo == a.chain.utxo
        assert [p for p in asked if p.startswith("/blocks?")]      # it used the page request
        assert len(asked) < b.chain.height                         # fewer requests than blocks
    finally:
        a.stop()
        b.server.server_close()


def test_a_page_of_blocks_is_not_trusted(tmp_path, monkeypatch):
    """What a peer puts in a page is checked exactly like a singly fetched block. A changed block has a
    different id, so it is not the block that was asked for and is dropped; a block that was not asked
    for at all is dropped too. The node still ends up with the right chain, from the real blocks."""
    monkeypatch.setattr(node_mod, "IDS_PER_REQUEST", 10)
    monkeypatch.setattr(node_mod, "BLOCKS_PER_REQUEST", 10)
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    c = Node("regtest", tmp_path / "c", host="127.0.0.1")          # a chain of its own, to smuggle a block from
    try:
        _mine_on(a, 40)
        intruder = _mine_on(c, 1)[0]                               # valid, but b never asked for it
        smuggled = struct.pack(">I", len(c.chain.blocks[intruder].serialize())) \
            + c.chain.blocks[intruder].serialize()
        real = node_mod._get

        def meddle(peer, path, *rest):
            data = real(peer, path, *rest)
            if not path.startswith("/blocks?"):
                return data
            (n,) = struct.unpack(">I", data[:4])                   # change one byte of the first block
            first = bytearray(data[4:4 + n])
            first[-1] ^= 1
            return smuggled + data[:4] + bytes(first) + data[4 + n:]
        monkeypatch.setattr(node_mod, "_get", meddle)
        b.sync(f"127.0.0.1:{a.port}")
        assert intruder not in b.chain.blocks                      # the extra block never got in
        assert b.chain.tip == a.chain.tip                          # and the real chain still arrived whole
        assert b.chain.utxo == a.chain.utxo
    finally:
        a.stop()
        b.server.server_close()
        c.server.server_close()


def test_peer_without_pages_of_blocks_still_syncs(tmp_path, monkeypatch):
    """An older node answers 404 to /blocks. Catching up from it must fall back to one block at a time."""
    monkeypatch.setattr(node_mod, "IDS_PER_REQUEST", 10)
    a = Node("regtest", tmp_path / "a", host="127.0.0.1").start()
    b = Node("regtest", tmp_path / "b", host="127.0.0.1")
    real = node_mod._get

    def old_version(peer, path, *rest):
        if path.startswith("/blocks?"):
            raise ValueError("unexpected HTTP status")
        return real(peer, path, *rest)
    monkeypatch.setattr(node_mod, "_get", old_version)
    try:
        _mine_on(a, 25)
        peer = f"127.0.0.1:{a.port}"
        b.sync(peer)
        assert b.chain.tip == a.chain.tip
        assert b._fails.get(peer, 0) == 0                          # not treated as a failed sync
    finally:
        a.stop()
        b.server.server_close()


def test_a_checkpoint_added_later_drops_a_stored_branch_instead_of_stopping_the_node(tmp_path, monkeypatch):
    """blocks.dat keeps side branches too. A checkpoint added in a later release refuses the ones at its own
    height, which is what it is for - but the node must still start: it drops that branch, keeps the pinned
    chain, and goes on refusing the branch afterwards."""
    from dataclasses import replace

    a = Node("regtest", tmp_path / "a", host="127.0.0.1")
    try:
        main_ids = _mine_on(a, 6)
        fork_parent = main_ids[2]                                  # a branch that reaches the pinned height
        side_ids = _mine_on(a, 2, parent=fork_parent, tag=b"side")
        tip, utxo = a.chain.tip, dict(a.chain.utxo)
        pinned_height = a.chain.meta[main_ids[4]].height            # the side branch also has a block here
        assert a.chain.meta[side_ids[1]].height == pinned_height
        assert side_ids[1] in a.chain.blocks                        # stored before the checkpoint existed
    finally:
        a.server.server_close()

    monkeypatch.setitem(node_mod.NETWORKS, "regtest",
                        replace(node_mod.NETWORKS["regtest"], checkpoints=((pinned_height, main_ids[4]),)))
    again = Node("regtest", tmp_path / "a", host="127.0.0.1")
    try:
        assert again.chain.tip == tip and again.chain.utxo == utxo  # the pinned chain came back whole
        assert side_ids[1] not in again.chain.blocks                # the refused block is gone
        assert again.counter.warnings >= 1                          # and it said so rather than dying quietly
        with pytest.raises(Exception, match="checkpoint"):          # still refused when offered again
            again.chain.add_block(a.chain.blocks[side_ids[1]])
    finally:
        again.server.server_close()


def test_restart_reports_how_far_reading_the_blocks_is(tmp_path):
    """The app's starting screen shows a percentage: the node says how far it is while it reads blocks.dat."""
    a = Node("regtest", tmp_path / "a", host="127.0.0.1")
    _mine_on(a, 40)
    tip, utxo = a.chain.tip, dict(a.chain.utxo)
    a.server.server_close()
    seen = []
    again = Node("regtest", tmp_path / "a", host="127.0.0.1", on_load=seen.append)
    try:
        assert again.chain.tip == tip and again.chain.utxo == utxo
        assert seen and seen == sorted(seen)                       # it only ever goes forward
        assert seen[0] == 0 and 0.5 < seen[-1] <= 1
    finally:
        again.server.server_close()

